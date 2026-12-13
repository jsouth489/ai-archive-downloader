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
PUB_NAME = "manifest_ed25519.pub"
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


def ensure_key(data_dir: str | os.PathLike) -> dict:
    """Load the signing key, making one on first use. Returns key_id and the public key."""
    serialization, private_cls, _ = _crypto()
    folder = Path(data_dir) / "signing"
    private_path = folder / KEY_NAME
    public_path = folder / PUB_NAME
    if private_path.is_file():
        private = serialization.load_pem_private_key(private_path.read_bytes(), password=None)
    else:
        folder.mkdir(parents=True, exist_ok=True)
        private = private_cls.generate()
        pem = private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        fd = os.open(private_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(pem)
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
