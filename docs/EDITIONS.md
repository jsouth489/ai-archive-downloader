# Editions and feature gates

The app has three editions: Free, Pro, and Team. The Free edition is also called Community in license status. A personal archive starts on Free, with every feature available.

## Default: license policy is off

`GATED_FEATURES` names the features that a paid edition can gate:

| Feature | Edition | What it covers |
| --- | --- | --- |
| `compliance_export` | Pro | Compliance export pack |
| `airgap_drill_automation` | Pro | Air-gap drill automation |
| `team_catalog_feeds` | Team | Team catalog feeds |

The default local policy is open. Unless you turn enforcement on, `Edition.allows()` returns true for every feature, including the names above. Joe's own workflow is never blocked by a missing license file.

Turn enforcement on only when you are ready to sell editions:

1. Settings, Edition and license, tick **Enforce license policy for Pro and Team features**.
2. Or set `license_policy_enforced` to true in settings.
3. Or set `AI_ARCHIVE_ENFORCE_LICENSE=1` in the environment.

`AI_ARCHIVE_ENFORCE_LICENSE=0` forces the policy off even if the setting is on.

While the policy is on:

- Free has no gated features.
- A valid Pro license unlocks Pro features.
- A valid Team license unlocks Pro and Team features.
- A named feature on the license also unlocks that feature.

The rest of the app, including downloads, verify, Plan a drive, and the bundled catalog, stays available on Free.

## License files

A license file is JSON with a `payload` (licensee, edition `pro` or `team`, seats, features, issued and expiry dates, license id) and an Ed25519 signature. The app checks it offline against `app/vendor_keys/*.pub`. No license server is contacted.

Install the file from Settings, or copy it to `license.json` in the data folder. The file is readable by the current user only.

API: `GET /api/edition`, `POST /api/edition/license`, `DELETE /api/edition/license`.

## Making keys and licenses

Run these on your own computer, ideally offline. Do not commit the private key.

```
python tools/license_tool.py keygen ~/offline-keys
python tools/license_tool.py issue --key ~/offline-keys/vendor_ed25519.pem \
    --licensee "Acme Labs" --edition pro --seats 5 --days 365 \
    --features compliance_export,airgap_drill_automation > acme.json
python tools/license_tool.py issue --key ~/offline-keys/vendor_ed25519.pem \
    --licensee "Acme Labs" --edition team --seats 20 --days 365 \
    --features team_catalog_feeds > acme-team.json
python tools/license_tool.py verify acme.json --pub ~/offline-keys/vendor_ed25519.pub
```

Copy only `vendor_ed25519.pub` into `app/vendor_keys/`. Keep the `.pem` private key offline and backed up. Anyone who has it can issue licenses and sign catalogs.

A Pro license unlocks every Pro feature in the registry. A Team license unlocks Pro and Team features. The `--features` list can name extra features if you add them to `GATED_FEATURES` later.

## What stays a publisher decision

- Prices, and the license agreement text.
- Whether paid code lives in this MIT repo or in a separate package under `offline_ai_archive.plugins`.
- When to turn `license_policy_enforced` on.

See also [PRO.md](PRO.md) and [SIGNED-CATALOG-FEED.md](SIGNED-CATALOG-FEED.md).
