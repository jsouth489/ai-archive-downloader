"""Ed25519 signatures for the archive manifest.

The private key stays in the app's data folder, outside the archive, so a copy of the
archive never carries it. The public key is copied next to the manifest as
ARCHIVE-MANIFEST.pub. The signature covers the SHA-256 of ARCHIVE-MANIFEST.json and of
SHA256SUMS, so changing either file, or any file digest listed in them, breaks it.

Check a copied archive on any computer with Python and the cryptography package:

    python -m app.signing /path/to/archive
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
from pathlib import Path

KEY_NAME = "manifest_ed25519.pem"
PROTECTED_NAME = "manifest_ed25519.key.bin"  # Windows: the key wrapped with DPAPI for this user
PUB_NAME = "manifest_ed25519.pub"
TRUSTED_DIR = "trusted_keys"
BACKUP_FORMAT = "offline-ai-archive-key-backup-v1"
MIN_PASSPHRASE = 12
ARCHIVE_PUB = "ARCHIVE-MANIFEST.pub"
SIG_NAME = "ARCHIVE-MANIFEST.json.sig"
SIGNED_FILES = ("ARCHIVE-MANIFEST.json", "SHA256SUMS")


class SigningUnavailable(Exception):
    pass


def _crypto():
    try:
        from cryptography.hazmat.primitives import serialization  # noqa: PLC0415
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey  # noqa: PLC0415
    except ImportError as exc:  # pragma: no cover - depends on the install
        raise SigningUnavailable("Install the cryptography package to sign the manifest.") from exc
    return serialization, Ed25519PrivateKey, Ed25519PublicKey


def key_id(public_pem: bytes) -> str:
    serialization, _, _ = _crypto()
    key = serialization.load_pem_public_key(public_pem)
    raw = key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return hashlib.sha256(raw).hexdigest()[:16]


def _protector():
    from app.secretbox import default_protector  # noqa: PLC0415

    return default_protector()


def _write_private(folder: Path, pem: bytes) -> None:
    """Save the key for this user only: DPAPI on Windows, an owner-only file elsewhere."""
    folder.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        try:
            blob = _protector().protect(pem)
        except OSError:
            blob = None
        if blob is not None:
            _write_owner_only(folder / PROTECTED_NAME, blob)
            try:
                (folder / KEY_NAME).unlink()
            except OSError:
                pass
            return
    _write_owner_only(folder / KEY_NAME, pem)


def _write_owner_only(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
        handle.flush()
        try:
            os.fsync(handle.fileno())
        except OSError:
            pass
    os.replace(tmp, path)
    if os.name != "nt":
        os.chmod(path, 0o600)


def _read_private_pem(folder: Path) -> bytes | None:
    protected = folder / PROTECTED_NAME
    if protected.is_file():
        return _protector().unprotect(protected.read_bytes())
    plain = folder / KEY_NAME
    if plain.is_file():
        pem = plain.read_bytes()
        if os.name == "nt":
            _write_private(folder, pem)  # an older plain key moves under DPAPI
        return pem
    return None


def ensure_key(data_dir: str | os.PathLike) -> dict:
    """Load the signing key, making one on first use. Returns key_id and the public key."""
    serialization, private_cls, _ = _crypto()
    folder = Path(data_dir) / "signing"
    public_path = folder / PUB_NAME
    pem = _read_private_pem(folder)
    if pem is not None:
        private = serialization.load_pem_private_key(pem, password=None)
    else:
        private = private_cls.generate()
        _write_private(folder, private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    public_pem = private.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    if not public_path.is_file() or public_path.read_bytes() != public_pem:
        public_path.write_bytes(public_pem)
    return {"private": private, "public_pem": public_pem, "key_id": key_id(public_pem)}


def public_key(data_dir: str | os.PathLike) -> dict | None:
    path = Path(data_dir) / "signing" / PUB_NAME
    if not path.is_file():
        return None
    pem = path.read_bytes()
    try:
        return {"key_id": key_id(pem), "public_key_pem": pem.decode("ascii")}
    except (SigningUnavailable, ValueError):
        return None


def _trusted_dir(data_dir) -> Path:
    return Path(data_dir) / "signing" / TRUSTED_DIR


def trusted_keys(data_dir) -> list[dict]:
    """Keys whose signatures count as valid on this computer, besides its own key."""
    folder = _trusted_dir(data_dir)
    out = []
    if not folder.is_dir():
        return out
    for path in sorted(folder.glob("*.pub")):
        try:
            pem = path.read_bytes()
            found = key_id(pem)
        except (OSError, ValueError, SigningUnavailable):
            continue
        label_path = path.with_suffix(".label")
        label = label_path.read_text(encoding="utf-8").strip() if label_path.is_file() else ""
        out.append({"key_id": found, "label": label, "public_key_pem": pem.decode("ascii")})
    return out


def trust_key(data_dir, public_pem: str | bytes, label: str = "") -> dict:
    pem = public_pem.encode("ascii") if isinstance(public_pem, str) else public_pem
    serialization, _, public_cls = _crypto()
    try:
        key = serialization.load_pem_public_key(pem)
    except ValueError as exc:
        raise ValueError("That is not a PEM public key.") from exc
    if not isinstance(key, public_cls):
        raise ValueError("Only Ed25519 keys sign archive manifests.")
    found = key_id(pem)
    folder = _trusted_dir(data_dir)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{found}.pub").write_bytes(pem)
    clean = " ".join(str(label or "").split())[:80]
    if clean:
        (folder / f"{found}.label").write_text(clean + "\n", encoding="utf-8")
    return {"key_id": found, "label": clean}


def untrust_key(data_dir, found: str) -> bool:
    if not found or not all(ch in "0123456789abcdef" for ch in found):
        return False
    folder = _trusted_dir(data_dir)
    removed = False
    for suffix in (".pub", ".label"):
        try:
            (folder / f"{found}{suffix}").unlink()
            removed = removed or suffix == ".pub"
        except OSError:
            pass
    return removed


def backup_key(data_dir, passphrase: str) -> dict:
    """The signing key, sealed with a passphrase, plus the trusted keys. Safe to keep with the archive."""
    if len(passphrase or "") < MIN_PASSPHRASE:
        raise ValueError(f"Use a passphrase of at least {MIN_PASSPHRASE} characters.")
    serialization, _, _ = _crypto()
    key = ensure_key(data_dir)
    sealed = key["private"].private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.BestAvailableEncryption(passphrase.encode("utf-8"))
    )
    return {
        "format": BACKUP_FORMAT,
        "key_id": key["key_id"],
        "private_key_pem": sealed.decode("ascii"),
        "public_key_pem": key["public_pem"].decode("ascii"),
        "trusted": [{"label": row["label"], "public_key_pem": row["public_key_pem"]} for row in trusted_keys(data_dir)],
    }


def restore_key(data_dir, backup: dict, passphrase: str) -> dict:
    """Bring back a backed-up key. The key it replaces stays trusted, so its signatures still check."""
    if not isinstance(backup, dict) or backup.get("format") != BACKUP_FORMAT:
        raise ValueError("This is not a signing key backup from this app.")
    serialization, private_cls, _ = _crypto()
    try:
        private = serialization.load_pem_private_key(str(backup.get("private_key_pem") or "").encode("ascii"), password=(passphrase or "").encode("utf-8"))
    except (TypeError, ValueError) as exc:
        raise ValueError("The passphrase is wrong or the backup is damaged.") from exc
    if not isinstance(private, private_cls):
        raise ValueError("The backup does not hold an Ed25519 key.")
    folder = Path(data_dir) / "signing"
    previous = public_key(data_dir)
    public_pem = private.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    restored = key_id(public_pem)
    if previous and previous["key_id"] != restored:
        trust_key(data_dir, previous["public_key_pem"], "replaced by a restored key")
    _write_private(folder, private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    (folder / PUB_NAME).write_bytes(public_pem)
    for row in backup.get("trusted") or []:
        try:
            if key_id(str(row.get("public_key_pem") or "").encode("ascii")) != restored:
                trust_key(data_dir, row.get("public_key_pem") or "", row.get("label") or "")
        except (ValueError, AttributeError, SigningUnavailable):
            continue
    untrust_key(data_dir, restored)
    return {"key_id": restored, "replaced": previous["key_id"] if previous and previous["key_id"] != restored else None}


def rotate_key(data_dir) -> dict:
    """Make a new signing key. The old one is kept as trusted, so older archives still check."""
    serialization, private_cls, _ = _crypto()
    old = ensure_key(data_dir)
    trust_key(data_dir, old["public_pem"], "retired by rotation")
    folder = Path(data_dir) / "signing"
    private = private_cls.generate()
    _write_private(folder, private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    public_pem = private.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    (folder / PUB_NAME).write_bytes(public_pem)
    return {"key_id": key_id(public_pem), "retired": old["key_id"]}


def _digests(base: Path) -> dict[str, str]:
    out = {}
    for name in SIGNED_FILES:
        path = base / name
        out[name] = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""
    return out


def _message(signed: dict) -> bytes:
    return json.dumps(signed, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sign_archive(base_dir: str, data_dir: str | os.PathLike) -> dict:
    key = ensure_key(data_dir)
    base = Path(base_dir)
    signed = {"format": "offline-ai-archive-signature-v1", "key_id": key["key_id"], "files": _digests(base)}
    signature = key["private"].sign(_message(signed))
    body = {**signed, "algorithm": "ed25519", "signature": base64.b64encode(signature).decode("ascii")}
    (base / SIG_NAME).write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
    (base / ARCHIVE_PUB).write_bytes(key["public_pem"])
    return {"status": "signed", "key_id": key["key_id"]}


def verify_signature(base_dir: str, data_dir: str | os.PathLike | None = None) -> dict:
    """valid: signed by this computer's key. valid_untrusted: signed by the key shipped in the archive
    only, so compare its key_id with one you trust. invalid: the files changed after signing."""
    base = Path(base_dir)
    sig_path = base / SIG_NAME
    if not sig_path.is_file():
        return {"status": "unsigned", "message": "The manifest is not signed. Export it again to sign it."}
    try:
        serialization, _, _ = _crypto()
    except SigningUnavailable as exc:
        return {"status": "unavailable", "message": str(exc)}
    try:
        body = json.loads(sig_path.read_text(encoding="utf-8"))
        signature = base64.b64decode(str(body.get("signature") or ""), validate=True)
        signed = {"format": body.get("format"), "key_id": body.get("key_id"), "files": body.get("files")}
    except (OSError, ValueError) as exc:
        return {"status": "invalid", "message": f"The signature file could not be read: {exc}"}
    if signed["files"] != _digests(base):
        return {"status": "invalid", "key_id": signed["key_id"], "message": "The manifest or SHA256SUMS changed after it was signed."}
    candidates = []
    trusted = Path(data_dir) / "signing" / PUB_NAME if data_dir else None
    if trusted and trusted.is_file():
        candidates.append(("valid", trusted.read_bytes()))
    if data_dir:
        candidates.extend(("valid_trusted", row["public_key_pem"].encode("ascii")) for row in trusted_keys(data_dir))
    shipped = base / ARCHIVE_PUB
    if shipped.is_file():
        candidates.append(("valid_untrusted", shipped.read_bytes()))
    if not candidates:
        return {"status": "invalid", "key_id": signed["key_id"], "message": "No public key was found to check the signature."}
    for status, pem in candidates:
        try:
            public = serialization.load_pem_public_key(pem)
            public.verify(signature, _message(signed))
        except Exception:  # noqa: BLE001, S112 - try the next key
            continue
        found = key_id(pem)
        if status == "valid":
            message = "Signed by this computer's key."
        elif status == "valid_trusted":
            status = "valid"
            message = f"Signed by a key you trust ({found})."
        else:
            message = f"Signed by the key stored in the archive ({found}). Compare it with a key ID you trust."
        return {"status": status, "key_id": found, "message": message}
    return {"status": "invalid", "key_id": signed["key_id"], "message": "The signature does not match the public key."}


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print("usage: python -m app.signing <archive folder> [trusted data folder]")
        return 2
    trusted = args[1] if len(args) > 1 else None
    if trusted and not Path(trusted).is_dir():
        print(f"{trusted} is not a folder. Give the data folder that holds the trusted signing key.")
        return 2
    result = verify_signature(args[0], trusted)
    print(json.dumps(result, indent=2))
    # With a trusted data folder named, only its key counts as a pass.
    passing = {"valid"} if trusted else {"valid", "valid_untrusted"}
    return 0 if result["status"] in passing else 1


if __name__ == "__main__":
    raise SystemExit(main())
