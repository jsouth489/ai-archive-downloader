"""Signed catalog feed: new catalog versions delivered as a signed file.

The publisher serves the catalog JSON at a URL and a detached signature at the same URL plus
".sig". The app checks the signature against the publisher keys in app/vendor_keys/*.pub (the
same trusted keys that check license files) before it uses anything in the file. A feed that is
older than the catalog in use is refused, so a stale or replayed file cannot roll the catalog back.

A paid feed can require a subscription token. The token is sent as "Authorization: Bearer" and is
kept only in the app's data folder (feed_token, readable by this user only) or in the
AI_ARCHIVE_FEED_TOKEN environment variable. It is never logged, never shown back, and never
written to the archive folder.

Applying a feed writes data_dir/catalog_override.json and its signature. At start-up
effective_catalog_path() checks that pair again and uses it only while it is valid and newer than
the shipped catalog.

Sign a catalog for publishing with tools/publish_catalog.py.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

from app.editions import LicenseError, canonical, keys_dir, vendor_keys, verify_detached
from app.mirror import safe_relative
from app.util import atomic_write_json, read_json

SIG_FORMAT = "offline-ai-archive-catalog-signature-v1"
OVERRIDE_NAME = "catalog_override.json"
OVERRIDE_SIG = OVERRIDE_NAME + ".sig"
TOKEN_NAME = "feed_token"  # noqa: S105 - a file name, not a secret
STATUS_NAME = "catalog_feed.json"
MAX_FEED_BYTES = 50 * 1024 * 1024
REQUIRED_KEYS = ("suites", "items", "packs")


class FeedError(Exception):
    pass


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def version_key(catalog: dict) -> tuple:
    """Order catalogs by version, then verified_on. "2026-12-12" < "2026-12-12.2" < "2027-01-03"."""
    def parts(value) -> tuple:
        return tuple(int(piece) for piece in re.findall(r"\d+", str(value or "")))

    return (parts(catalog.get("version")), parts(catalog.get("verified_on")))


def sign_catalog_bytes(data: bytes, private_key) -> dict:
    """Detached signature body for catalog bytes. Used by tools/publish_catalog.py and tests."""
    import base64  # noqa: PLC0415

    from cryptography.hazmat.primitives import serialization  # noqa: PLC0415

    from app.editions import key_id_for  # noqa: PLC0415

    pem = private_key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    signed = {"format": SIG_FORMAT, "key_id": key_id_for(pem), "sha256": hashlib.sha256(data).hexdigest()}
    return {**signed, "algorithm": "ed25519", "signature": base64.b64encode(private_key.sign(canonical(signed))).decode("ascii")}


def verify_catalog_bytes(data: bytes, sig_bytes: bytes, keys: dict[str, bytes]) -> dict:
    """Return the parsed catalog when the signature is valid, or raise FeedError with the reason."""
    try:
        sig = json.loads(sig_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise FeedError("The feed signature file could not be read.") from exc
    if not isinstance(sig, dict) or sig.get("format") != SIG_FORMAT or (sig.get("algorithm") or "ed25519") != "ed25519":
        raise FeedError("The feed signature is in an unknown format.")
    signed = {"format": sig.get("format"), "key_id": sig.get("key_id"), "sha256": sig.get("sha256")}
    if not keys:
        raise FeedError("No publisher key is installed, so a signed feed cannot be checked. Add the publisher's .pub file to app/vendor_keys.")
    try:
        verify_detached(canonical(signed), sig.get("signature") or "", str(sig.get("key_id") or ""), keys)
    except LicenseError as exc:
        raise FeedError(f"The feed signature failed: {exc}") from exc
    if hashlib.sha256(data).hexdigest() != str(sig.get("sha256") or "").lower():
        raise FeedError("The feed file does not match its signature, so it was changed after signing.")
    try:
        catalog = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise FeedError("The signed feed is not valid JSON.") from exc
    problem = catalog_problem(catalog)
    if problem:
        raise FeedError(problem)
    return catalog


def catalog_problem(catalog) -> str | None:
    if not isinstance(catalog, dict):
        return "The feed is not a catalog."
    for key in REQUIRED_KEYS:
        if not isinstance(catalog.get(key), list):
            return f"The feed catalog has no {key} list."
    seen = set()
    for item in catalog["items"]:
        if not isinstance(item, dict) or not item.get("id") or not item.get("name"):
            return "The feed has an item without an id or name."
        if item["id"] in seen:
            return f"The feed lists item {item['id']} twice."
        seen.add(item["id"])
        rel = item.get("relpath")
        if rel and safe_relative(str(rel)) is None:
            return f"Item {item['id']} has a folder that leaves the archive."
    if not version_key(catalog)[0]:
        return "The feed catalog has no version."
    return None


class _SameSiteRedirects(HTTPRedirectHandler):
    """Follow a redirect only to https on the same host. urllib would otherwise send the
    subscription token (the Authorization header) on to any address the server names."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old, new = urlparse(req.full_url), urlparse(newurl)
        if new.scheme != "https" or new.netloc.lower() != old.netloc.lower():
            raise FeedError("The feed server redirected to another address, so the download was stopped.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def default_fetch(url: str, headers: dict) -> bytes:
    request = Request(url, headers={"User-Agent": "offline-ai-archive/1.0", **headers})  # noqa: S310 - https checked by the caller
    opener = build_opener(_SameSiteRedirects)
    with opener.open(request, timeout=60) as response:
        data = response.read(MAX_FEED_BYTES + 1)
    if len(data) > MAX_FEED_BYTES:
        raise FeedError("The feed is larger than 50 MB, so it was not read.")
    return data


def effective_catalog_path(shipped: Path, data_dir: Path, keys_folder: Path | None = None) -> Path:
    """The catalog file to load: a verified applied feed when it is newer than the shipped one."""
    override = Path(data_dir) / OVERRIDE_NAME
    sig = Path(data_dir) / OVERRIDE_SIG
    if not override.is_file() or not sig.is_file():
        return shipped
    try:
        applied = verify_catalog_bytes(override.read_bytes(), sig.read_bytes(), vendor_keys(keys_folder))
        base = json.loads(Path(shipped).read_text(encoding="utf-8"))
    except (FeedError, OSError, ValueError):
        return shipped
    return override if version_key(applied) > version_key(base) else shipped


class CatalogFeed:
    def __init__(self, data_dir: str | os.PathLike, current_catalog, settings, fetch=None, keys_folder: Path | None = None):
        """current_catalog returns the catalog dict in use. settings returns the settings dict."""
        self.data_dir = Path(data_dir)
        self.current_catalog = current_catalog
        self.settings = settings
        self.fetch = fetch or default_fetch
        self.keys_folder = keys_folder
        self.pending: tuple[bytes, bytes, dict] | None = None
        self.last = read_json(self.data_dir / STATUS_NAME) or {}

    def feed_url(self) -> str:
        return str((self.settings() or {}).get("catalog_feed_url") or os.environ.get("AI_ARCHIVE_FEED_URL") or "").strip()

    def _token(self) -> str:
        env = os.environ.get("AI_ARCHIVE_FEED_TOKEN")
        if env:
            return env.strip()
        path = self.data_dir / TOKEN_NAME
        try:
            return path.read_text(encoding="utf-8").strip() if path.is_file() else ""
        except OSError:
            return ""

    def set_token(self, token: str) -> dict:
        path = self.data_dir / TOKEN_NAME
        text = (token or "").strip()
        if not text:
            path.unlink(missing_ok=True)
            return self.status()
        if len(text) > 4096 or any(ch.isspace() for ch in text):
            raise FeedError("The subscription token looks wrong. Paste it without spaces.")
        self.data_dir.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".tmp")
        temp.unlink(missing_ok=True)
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(temp, path)
        return self.status()

    def _save(self, **values) -> None:
        self.last = {**self.last, **values}
        atomic_write_json(self.data_dir / STATUS_NAME, self.last)

    def status(self) -> dict:
        current = self.current_catalog() or {}
        applied = (self.data_dir / OVERRIDE_NAME).is_file()
        return {
            "feed_url": self.feed_url(),
            "configured": bool(self.feed_url()),
            "token_set": bool(self._token()),
            "trusted_keys": sorted(vendor_keys(self.keys_folder)),
            "keys_folder": str(self.keys_folder or keys_dir()),
            "current_version": str(current.get("version") or ""),
            "applied_feed": applied,
            "pending_version": self.last.get("pending_version") if self.pending else "",
            "checked_at": self.last.get("checked_at") or "",
            "applied_at": self.last.get("applied_at") or "",
            "result": self.last.get("result") or "",
            "message": self.last.get("message") or "",
            "new_items": self.last.get("new_items") if self.pending else [],
        }

    def fetch_and_verify(self, feed_url: str | None = None, token: str | None = None) -> dict:
        url = (feed_url or self.feed_url()).strip()
        if not url:
            raise FeedError("No catalog feed is set. Add the feed address in Settings.")
        parsed = urlparse(url)
        if parsed.scheme != "https" or not parsed.netloc:
            raise FeedError("The catalog feed must be an https address.")
        token = self._token() if token is None else token
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            data = self.fetch(url, headers)
            sig = self.fetch(url + ".sig", headers)
        except FeedError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise FeedError(f"The feed could not be downloaded ({exc.__class__.__name__}).") from exc
        catalog = verify_catalog_bytes(data, sig, vendor_keys(self.keys_folder))
        current = self.current_catalog() or {}
        if version_key(catalog) < version_key(current):
            raise FeedError(
                f"The feed holds catalog {catalog.get('version')}, which is older than {current.get('version')} in use, so it was refused."
            )
        self.pending = (data, sig, catalog)
        return catalog

    def check(self) -> dict:
        try:
            catalog = self.fetch_and_verify()
        except FeedError as exc:
            self.pending = None
            self._save(checked_at=_now(), result="error", message=str(exc))
            return {**self.status(), "ok": False}
        current = self.current_catalog() or {}
        newer = version_key(catalog) > version_key(current)
        known = {item.get("id") for item in current.get("items") or []}
        new_items = [{"id": item["id"], "name": item.get("name")} for item in catalog["items"] if item["id"] not in known][:200]
        if not newer:
            self.pending = None
            self._save(checked_at=_now(), result="current", message=f"The catalog is up to date ({current.get('version')}).", new_items=[])
            return {**self.status(), "ok": True, "newer": False}
        self._save(
            checked_at=_now(),
            result="newer",
            pending_version=str(catalog.get("version") or ""),
            message=f"Signed catalog {catalog.get('version')} is ready to apply, with {len(new_items)} new items.",
            new_items=new_items,
        )
        return {**self.status(), "ok": True, "newer": True}

    def apply(self) -> dict:
        """Write the checked feed as the catalog override. Takes effect when the app restarts."""
        if self.pending is None:
            raise FeedError("Check the feed first. Only a checked, signed catalog can be applied.")
        data, sig, catalog = self.pending
        current = self.current_catalog() or {}
        if version_key(catalog) <= version_key(current):
            raise FeedError("The checked catalog is not newer than the one in use.")
        self.data_dir.mkdir(parents=True, exist_ok=True)
        for name, payload in ((OVERRIDE_SIG + ".tmp", sig), (OVERRIDE_NAME + ".tmp", data)):
            (self.data_dir / name).write_bytes(payload)
        os.replace(self.data_dir / (OVERRIDE_NAME + ".tmp"), self.data_dir / OVERRIDE_NAME)
        os.replace(self.data_dir / (OVERRIDE_SIG + ".tmp"), self.data_dir / OVERRIDE_SIG)
        self.pending = None
        self._save(
            applied_at=_now(),
            result="applied",
            applied_version=str(catalog.get("version") or ""),
            message=f"Catalog {catalog.get('version')} is saved. Restart the app to use it.",
            new_items=[],
        )
        return {**self.status(), "restart_needed": True}

    def revert(self) -> dict:
        (self.data_dir / OVERRIDE_NAME).unlink(missing_ok=True)
        (self.data_dir / OVERRIDE_SIG).unlink(missing_ok=True)
        self._save(result="reverted", message="The shipped catalog will be used after a restart.")
        return {**self.status(), "restart_needed": True}
