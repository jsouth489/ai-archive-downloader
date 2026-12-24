"""Editions, offline license files and the plugin hook for paid features.

A license file is JSON:

    {"payload": {"license_id", "licensee", "email", "edition", "seats", "features", "issued", "expires"},
     "key_id": "...", "algorithm": "ed25519", "signature": "<base64 Ed25519 over the canonical payload>"}

It is checked offline against the publisher's public keys in app/vendor_keys/*.pub (or the folder
named by AI_ARCHIVE_VENDOR_KEYS_DIR). No license server is contacted.

GATED_FEATURES lists the features that a paid edition can gate. The registry names Pro and Team
features such as the compliance export pack, air-gap drill automation, and team catalog feeds.
The default local policy is open: unless license_policy_enforced is on, or
AI_ARCHIVE_ENFORCE_LICENSE=1, every feature stays available so a personal archive is never blocked.

Paid features can also ship as a separate package. It registers an entry point in the group
"offline_ai_archive.plugins" whose object has register(app, edition).
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
from datetime import UTC, datetime
from pathlib import Path

logger = logging.getLogger("archive.editions")

LICENSE_NAME = "license.json"
PLUGIN_GROUP = "offline_ai_archive.plugins"
EDITIONS = ("community", "free", "pro", "team")
LICENSE_EDITIONS = ("pro", "team")
EDITION_RANK = {"community": 0, "free": 0, "pro": 1, "team": 2}
FEATURE_REGISTRY: dict[str, dict[str, str]] = {
    "compliance_export": {
        "edition": "pro",
        "title": "Compliance export pack",
        "summary": "Write the signed compliance pack with the manifest, AI-BOM, attestations and license summary.",
    },
    "airgap_drill_automation": {
        "edition": "pro",
        "title": "Air-gap drill automation",
        "summary": "Run the repeatable air-gap drill and save drill-report.json.",
    },
    "team_catalog_feeds": {
        "edition": "team",
        "title": "Team catalog feeds",
        "summary": "Check and apply a signed catalog feed shared with a team.",
    },
}
GATED_FEATURES: frozenset[str] = frozenset(FEATURE_REGISTRY)
MAX_LICENSE_BYTES = 64 * 1024
VENDOR_KEYS_DIR = Path(__file__).resolve().parent / "vendor_keys"
TRUE_FLAGS = frozenset({"1", "true", "yes", "on"})
FALSE_FLAGS = frozenset({"0", "false", "no", "off"})


class LicenseError(Exception):
    pass


def canonical(payload: dict) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _serialization():
    from cryptography.hazmat.primitives import serialization  # noqa: PLC0415

    return serialization


def key_id_for(public_pem: bytes) -> str:
    serialization = _serialization()
    key = serialization.load_pem_public_key(public_pem)
    raw = key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return hashlib.sha256(raw).hexdigest()[:16]


def keys_dir() -> Path:
    override = os.environ.get("AI_ARCHIVE_VENDOR_KEYS_DIR")
    return Path(override) if override else VENDOR_KEYS_DIR


def vendor_keys(folder: Path | None = None) -> dict[str, bytes]:
    """Public keys by key_id. Files that are not valid Ed25519 public keys are skipped."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey  # noqa: PLC0415

    found: dict[str, bytes] = {}
    folder = folder or keys_dir()
    if not folder.is_dir():
        return found
    serialization = _serialization()
    for path in sorted(folder.glob("*.pub")):
        try:
            pem = path.read_bytes()
            key = serialization.load_pem_public_key(pem)
        except (OSError, ValueError):
            logger.warning("Skipped a vendor key that could not be read: %s", path.name)
            continue
        if isinstance(key, Ed25519PublicKey):
            found[key_id_for(pem)] = pem
    return found


def verify_detached(message: bytes, signature_b64: str, key_id: str, keys: dict[str, bytes]) -> None:
    """Raise LicenseError unless the signature over message is valid for the named trusted key."""
    serialization = _serialization()
    pem = keys.get(key_id or "")
    if pem is None:
        raise LicenseError("It was signed by a key this app does not trust.")
    try:
        signature = base64.b64decode(str(signature_b64 or ""), validate=True)
    except ValueError as exc:
        raise LicenseError("The signature is not valid base64.") from exc
    try:
        serialization.load_pem_public_key(pem).verify(signature, message)
    except Exception as exc:  # noqa: BLE001 - InvalidSignature or a malformed key
        raise LicenseError("The signature does not match, so the file was changed or is not genuine.") from exc


def sign_payload(payload: dict, private_key) -> dict:
    """Used by tools/license_tool.py and by tests. private_key is an Ed25519PrivateKey."""
    serialization = _serialization()
    public_pem = private_key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    return {
        "payload": payload,
        "key_id": key_id_for(public_pem),
        "algorithm": "ed25519",
        "signature": base64.b64encode(private_key.sign(canonical(payload))).decode("ascii"),
    }


def _parse_time(value) -> datetime | None:
    if not value:
        return None
    text = str(value).replace("Z", "+00:00")
    parsed = datetime.fromisoformat(text)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def check_license(body: dict, keys: dict[str, bytes], now: datetime | None = None) -> dict:
    """Return the verified payload, or raise LicenseError with a plain reason."""
    if not isinstance(body, dict) or not isinstance(body.get("payload"), dict):
        raise LicenseError("This is not a license file.")
    if (body.get("algorithm") or "ed25519") != "ed25519":
        raise LicenseError("The license uses an unknown signature type.")
    payload = body["payload"]
    verify_detached(canonical(payload), body.get("signature") or "", body.get("key_id") or "", keys)
    edition = payload.get("edition")
    if edition not in LICENSE_EDITIONS:
        raise LicenseError("The license names an unknown edition.")
    try:
        expires = _parse_time(payload.get("expires"))
    except ValueError as exc:
        raise LicenseError("The license expiry date could not be read.") from exc
    current = now or datetime.now(UTC)
    if expires is not None and expires < current:
        raise LicenseError(f"The license expired on {expires.date().isoformat()}.")
    return payload


class Edition:
    def __init__(self, data_dir: str | os.PathLike, keys_folder: Path | None = None, clock=None):
        self.data_dir = Path(data_dir)
        self.keys_folder = keys_folder
        self.clock = clock
        self.body: dict | None = None
        self.payload: dict | None = None
        self.problem = ""

    @classmethod
    def load(cls, data_dir: str | os.PathLike, keys_folder: Path | None = None, clock=None) -> Edition:
        edition = cls(data_dir, keys_folder, clock)
        edition.reload()
        return edition

    @property
    def path(self) -> Path:
        return self.data_dir / LICENSE_NAME

    def _now(self) -> datetime:
        return self.clock() if self.clock else datetime.now(UTC)

    def reload(self) -> None:
        self.body = None
        self.payload = None
        self.problem = ""
        if not self.path.is_file():
            return
        try:
            self.body = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.problem = "The saved license file could not be read."
            return
        self.verify()

    def verify(self) -> bool:
        self.payload = None
        if self.body is None:
            return False
        try:
            self.payload = check_license(self.body, vendor_keys(self.keys_folder), self._now())
            self.problem = ""
        except LicenseError as exc:
            self.problem = str(exc)
        return self.payload is not None

    @property
    def valid(self) -> bool:
        return self.payload is not None

    def name(self) -> str:
        return (self.payload or {}).get("edition") or "community"

    def features(self) -> list[str]:
        return sorted({str(f) for f in (self.payload or {}).get("features") or []})

    def has(self, feature: str) -> bool:
        if feature not in GATED_FEATURES:
            return True
        if not self.valid:
            return False
        if feature in self.features():
            return True
        spec = FEATURE_REGISTRY.get(feature)
        if not spec:
            return False
        return edition_covers(self.name(), spec["edition"])

    def allows(self, feature: str, *, enforced: bool | None = None, settings: dict | None = None) -> bool:
        if enforced is None:
            enforced = policy_enforced(settings)
        if not enforced:
            return True
        return self.has(feature)

    def status(self, settings: dict | None = None) -> dict:
        payload = self.payload or {}
        enforced = policy_enforced(settings)
        allowed = sorted(name for name in GATED_FEATURES if self.allows(name, enforced=enforced, settings=settings))
        return {
            "edition": self.name(),
            "edition_label": edition_label(self.name()),
            "valid": self.valid,
            "installed": self.body is not None,
            "licensee": payload.get("licensee") or "",
            "seats": int(payload.get("seats") or 0),
            "expires": payload.get("expires") or "",
            "license_id": payload.get("license_id") or "",
            "features": self.features(),
            "gated_features": sorted(GATED_FEATURES),
            "feature_registry": feature_registry(),
            "allowed_features": allowed,
            "policy_enforced": enforced,
            "problem": self.problem,
            "trusted_keys": sorted(vendor_keys(self.keys_folder)),
        }

    def install(self, text: str) -> dict:
        if len((text or "").encode("utf-8")) > MAX_LICENSE_BYTES:
            raise LicenseError("That file is too large to be a license.")
        try:
            body = json.loads(text or "")
        except ValueError as exc:
            raise LicenseError("The license is not valid JSON.") from exc
        check_license(body, vendor_keys(self.keys_folder), self._now())
        self.data_dir.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".json.tmp")
        temp.unlink(missing_ok=True)
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(body, indent=2) + "\n")
        os.replace(temp, self.path)
        self.reload()
        return self.status()

    def remove(self) -> dict:
        self.path.unlink(missing_ok=True)
        self.reload()
        return self.status()


def normalize_edition(name: str | None) -> str:
    text = str(name or "community").strip().lower()
    if text in {"", "community", "free"}:
        return "community"
    return text if text in EDITION_RANK else "community"


def edition_label(name: str | None) -> str:
    normalized = normalize_edition(name)
    return {"community": "Free", "pro": "Pro", "team": "Team"}[normalized]


def edition_covers(have: str | None, needed: str | None) -> bool:
    return EDITION_RANK.get(normalize_edition(have), 0) >= EDITION_RANK.get(normalize_edition(needed), 0)


def feature_registry() -> dict[str, dict[str, str]]:
    return {name: dict(row) for name, row in FEATURE_REGISTRY.items()}


def policy_enforced(settings: dict | None = None, env: dict | None = None) -> bool:
    env = os.environ if env is None else env
    flag = str(env.get("AI_ARCHIVE_ENFORCE_LICENSE") or "").strip().lower()
    if flag in TRUE_FLAGS:
        return True
    if flag in FALSE_FLAGS:
        return False
    return bool((settings or {}).get("license_policy_enforced"))


def feature_allowed(edition: Edition, feature: str, *, enforced: bool | None = None, settings: dict | None = None) -> bool:
    return edition.allows(feature, enforced=enforced, settings=settings)


def require_feature(edition: Edition, feature: str, settings: dict | None = None) -> None:
    if edition.allows(feature, settings=settings):
        return
    spec = FEATURE_REGISTRY.get(feature) or {}
    title = spec.get("title") or feature
    needed = edition_label(spec.get("edition") or "pro")
    raise LicenseError(f"{title} needs a {needed} license while license policy is enforced.")


def load_plugins(app, edition: Edition, entry_points=None) -> list[str]:
    """Load optional plugins. A broken plugin is logged and skipped, never fatal."""
    if entry_points is None:
        from importlib.metadata import entry_points as _entry_points  # noqa: PLC0415

        try:
            found = list(_entry_points(group=PLUGIN_GROUP))
        except Exception:  # noqa: BLE001
            logger.exception("Could not list plugins")
            return []
    else:
        found = list(entry_points)
    loaded = []
    for entry in found:
        name = getattr(entry, "name", str(entry))
        try:
            plugin = entry.load()
            plugin.register(app, edition)
        except Exception:  # noqa: BLE001
            logger.exception("Plugin %s failed to load and was skipped", name)
            continue
        loaded.append(name)
    return loaded
