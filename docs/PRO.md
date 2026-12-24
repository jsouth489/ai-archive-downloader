# Editions, license files, signed catalog feed and drives

This page explains the plumbing for a paid edition. It is not a license agreement, and it
does not decide what is sold. Those choices are listed at the end.

## Editions and license files

The app runs as the **Community** edition unless a valid license file is installed. A
license file is JSON with a `payload` (licensee, edition `pro` or `team`, seats, features,
issued and expiry dates, license id) and an Ed25519 signature over the canonical payload.

The app checks it offline against the publisher's public keys in `app/vendor_keys/*.pub`.
No license server is involved. The installed file lives in the app's data folder as
`license.json`, readable by the current user only, and never in the archive folder.

`app/editions.py` has `GATED_FEATURES`, the set of feature names that a paid edition can gate.
The default local policy is open, so every feature still works until you turn enforcement on.
See [EDITIONS.md](EDITIONS.md) for the registry, the Free, Pro and Team tiers, and how to
configure keys when you are ready to monetize.

Paid features can also live in a separate package. It declares an entry point in the group
`offline_ai_archive.plugins`; the object it names has `register(app, edition)`. A plugin that
fails to load is logged and skipped.

API: `GET /api/edition`, `POST /api/edition/license` (`{"text": "<license json>"}`),
`DELETE /api/edition/license`.

### Making keys and licenses

Run these on your own computer, ideally offline:

```
python tools/license_tool.py keygen ~/offline-keys
python tools/license_tool.py issue --key ~/offline-keys/vendor_ed25519.pem \
    --licensee "Acme Labs" --edition pro --seats 5 --days 365 --features bom,team_mode > acme.json
python tools/license_tool.py verify acme.json --pub ~/offline-keys/vendor_ed25519.pub
```

Copy only `vendor_ed25519.pub` into `app/vendor_keys/`. Keep the `.pem` private key offline
and backed up: anyone who has it can issue licenses and sign catalogs.

## Signed catalog feed

The full hosting steps are in [SIGNED-CATALOG-FEED.md](SIGNED-CATALOG-FEED.md).

The catalog can update without a code change. Publish `catalog.json` and its detached
signature `catalog.json.sig` at an https address and set `catalog_feed_url` in Settings (or
`AI_ARCHIVE_FEED_URL`). The app:

1. downloads the catalog and `URL + ".sig"`,
2. checks the signature against the same keys in `app/vendor_keys/`,
3. refuses a catalog whose `version` is older than the one in use (rollback protection),
4. on apply, saves it as `data/catalog_override.json` with its signature, and uses it after a
   restart, checking the signature again at every start.

A paid feed can require a subscription token, sent as `Authorization: Bearer`. The token is
kept in `data/feed_token` (user-only) or `AI_ARCHIVE_FEED_TOKEN`. It is never logged or written
to the archive. Serving the feed and checking tokens is the publisher's server, which is not
part of this repo.

Sign a catalog with `python tools/publish_catalog.py --key ~/offline-keys/vendor_ed25519.pem`.
Raise `version` first; the tool never edits the catalog.

API: `GET /api/catalog-feed`, `POST /api/catalog-feed/check`, `POST /api/catalog-feed/apply`,
`POST /api/catalog-feed/revert`, `POST /api/catalog-feed/token`.

## Preloaded drives

`app/drive_builder.py` copies chosen archived items to a target folder (a drive to sell or
give), checks every copy's SHA-256, and writes a fresh signed `ARCHIVE-MANIFEST.json`,
`SHA256SUMS`, `README-FIRST.txt` and `LICENSES.csv` on the drive.

Items are left off unless their catalog license label is an open license: non-commercial,
research-only, custom, unknown and gated items are excluded, with the reason recorded, unless
`allow_restricted` is set. This reads labels only and is not legal advice.

API: `GET /api/drives/redistribution`, `POST /api/drives/build`
(`{"target", "item_ids", "allow_restricted"}`), `GET /api/drives/build`,
`POST /api/drives/build/cancel`.

## Decisions left to the publisher

- Which features are paid, if any (the `GATED_FEATURES` set), and the prices.
- The license agreement text for paid editions, and whether paid code lives in this repo or
  in a separate package under its own license. This repo is MIT, so anything in it can be used
  by anyone.
- Where the signed feed is hosted and how subscription tokens are issued and checked.
- Whether each catalog item's license allows selling it on a drive. The label check is a
  first filter only.
- Whether an employer's outside-business policy applies.
