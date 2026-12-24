# Signed catalog feed

The catalog can update without a code change. Publish `catalog.json` and a detached signature `catalog.json.sig` at an https address. The app downloads both files, checks the signature, and uses the new catalog only after you apply it.

If the feed is unset, the computer is offline, or the signature is invalid, the app keeps the catalog that shipped with it, or the last applied catalog whose signature still checks out.

## Generate the signing keypair

Use the same publisher key that signs license files. Run this on your own computer, ideally offline. Do not commit the private key.

```
python tools/license_tool.py keygen ~/offline-keys
```

This writes:

- `~/offline-keys/vendor_ed25519.pem`: private key. Keep it offline and backed up.
- `~/offline-keys/vendor_ed25519.pub`: public key. Copy this file into `app/vendor_keys/`.

The app trusts only the `.pub` files in that folder, or in the folder named by `AI_ARCHIVE_VENDOR_KEYS_DIR`.

## Sign a catalog

Raise `version` in the catalog first. The signer never edits the file. A feed that is older than the catalog in use is refused.

```
python tools/publish_catalog.py data/catalog.json --key ~/offline-keys/vendor_ed25519.pem
```

That writes `data/catalog.json.sig` next to the catalog. The signature covers the SHA-256 of the catalog bytes.

## Host the feed

Put both files on any https host you control:

- `https://example.com/catalog.json`
- `https://example.com/catalog.json.sig`

The app fetches the feed URL and the same URL plus `.sig`. Redirects must stay on https and on the same host.

In the app, open Settings, Catalog feed, and paste the catalog URL. You can also set `AI_ARCHIVE_FEED_URL`.

A paid or team feed can require a subscription token. The app sends it as `Authorization: Bearer`. Save the token in Settings, or set `AI_ARCHIVE_FEED_TOKEN`. The token stays in the data folder as `feed_token`, readable by this user only. It is never logged.

Team catalog feeds are listed in `GATED_FEATURES`. While license policy is off, checking a feed stays available. See [EDITIONS.md](EDITIONS.md).

## What the app checks

1. The feed address is https.
2. The detached signature matches a trusted publisher key.
3. The catalog bytes match the signed SHA-256.
4. The catalog has suites, items, packs, a version, and safe item folders.
5. The version is not older than the catalog in use.

A tampered file, an unknown key, or a bad signature is refused with a plain error. The catalog already in use is left alone.

API: `GET /api/catalog-feed`, `POST /api/catalog-feed/check`, `POST /api/catalog-feed/apply`, `POST /api/catalog-feed/revert`, `POST /api/catalog-feed/token`.
