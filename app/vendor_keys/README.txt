Vendor public keys for Offline AI Archive.

Put the publisher's public key here as a .pub file (PEM, Ed25519). The app uses these keys to check
two things it receives from the publisher:

- license files for the Pro or Team edition (app/editions.py)
- the signed catalog feed (app/catalog_feed.py)

Only public keys belong in this folder. Never put a private key in the repository.
Make a key pair on an offline computer with:

    python tools/license_tool.py keygen /path/to/offline/folder

then copy the printed .pub file here. Tests point AI_ARCHIVE_VENDOR_KEYS_DIR at a temporary folder instead.
