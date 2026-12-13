"""Make the publisher's key pair, issue license files, and check them.

Run this on the publisher's own computer, ideally an offline one. The private key never belongs
in the repository; only the .pub file is copied into app/vendor_keys/.

    python tools/license_tool.py keygen OUTDIR
    python tools/license_tool.py issue --key OUTDIR/vendor_ed25519.pem --licensee "Acme Labs" \
        --edition pro --seats 5 --days 365 --features bom,team_mode > license.json
    python tools/license_tool.py verify license.json --pub OUTDIR/vendor_ed25519.pub
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

from app.editions import EDITIONS, LicenseError, check_license, key_id_for, sign_payload  # noqa: E402

PRIVATE_NAME = "vendor_ed25519.pem"
PUBLIC_NAME = "vendor_ed25519.pub"


def keygen(outdir: Path) -> int:
    outdir.mkdir(parents=True, exist_ok=True)
    private_path = outdir / PRIVATE_NAME
    if private_path.exists():
        print(f"{private_path} already exists. Refusing to replace a key.", file=sys.stderr)
        return 1
    private = Ed25519PrivateKey.generate()
    pem = private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    fd = os.open(private_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(pem)
    public_pem = private.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    (outdir / PUBLIC_NAME).write_bytes(public_pem)
    print(f"key_id: {key_id_for(public_pem)}")
    print(f"Private key: {private_path}")
    print(f"Public key:  {outdir / PUBLIC_NAME}  (copy this one into app/vendor_keys/)")
    print("Keep the private key offline and backed up. Anyone who has it can issue licenses and sign catalogs.")
    return 0


def load_private(path: Path) -> Ed25519PrivateKey:
    key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise SystemExit("That is not an Ed25519 private key.")
    return key


def issue(args) -> int:
    if args.edition not in EDITIONS or args.edition == "community":
        print("Edition must be pro or team.", file=sys.stderr)
        return 2
    now = datetime.now(UTC).replace(microsecond=0)
    payload = {
        "license_id": args.license_id or str(uuid.uuid4()),
        "licensee": args.licensee,
        "edition": args.edition,
        "seats": int(args.seats),
        "features": sorted({f.strip() for f in (args.features or "").split(",") if f.strip()}),
        "issued": now.isoformat(),
        "expires": (now + timedelta(days=int(args.days))).isoformat() if int(args.days) > 0 else "",
    }
    if args.email:
        payload["email"] = args.email
    print(json.dumps(sign_payload(payload, load_private(Path(args.key))), indent=2))
    return 0


def verify(args) -> int:
    body = json.loads(Path(args.license).read_text(encoding="utf-8"))
    pem = Path(args.pub).read_bytes()
    try:
        payload = check_license(body, {key_id_for(pem): pem})
    except LicenseError as exc:
        print(f"invalid: {exc}")
        return 1
    print(json.dumps({"valid": True, **payload}, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    gen = sub.add_parser("keygen")
    gen.add_argument("outdir")
    iss = sub.add_parser("issue")
    iss.add_argument("--key", required=True)
    iss.add_argument("--licensee", required=True)
    iss.add_argument("--email", default="")
    iss.add_argument("--edition", default="pro")
    iss.add_argument("--seats", default=1, type=int)
    iss.add_argument("--days", default=365, type=int, help="0 means it never expires")
    iss.add_argument("--features", default="")
    iss.add_argument("--license-id", default="")
    ver = sub.add_parser("verify")
    ver.add_argument("license")
    ver.add_argument("--pub", required=True)
    args = parser.parse_args(argv)
    if args.command == "keygen":
        return keygen(Path(args.outdir))
    if args.command == "issue":
        return issue(args)
    return verify(args)


if __name__ == "__main__":
    raise SystemExit(main())
