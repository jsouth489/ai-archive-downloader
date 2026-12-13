"""Sign a catalog file for the signed catalog feed.

    python tools/publish_catalog.py --key /offline/vendor_ed25519.pem [data/catalog.json]

Writes catalog.json.sig next to the catalog. Upload both files to the feed address; the app
fetches FEED_URL and FEED_URL + ".sig". The catalog is signed exactly as it is on disk: this tool
never changes it, so raise "version" yourself before publishing, or the app will refuse the feed
as not newer than the catalog it already has.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.catalog_feed import catalog_problem, sign_catalog_bytes  # noqa: E402
from tools.license_tool import load_private  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("catalog", nargs="?", default=str(ROOT / "data" / "catalog.json"))
    parser.add_argument("--key", required=True)
    args = parser.parse_args(argv)
    path = Path(args.catalog)
    data = path.read_bytes()
    problem = catalog_problem(json.loads(data.decode("utf-8")))
    if problem:
        print(f"Not signed: {problem}", file=sys.stderr)
        return 1
    body = sign_catalog_bytes(data, load_private(Path(args.key)))
    sig_path = path.with_name(path.name + ".sig")
    sig_path.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
    version = json.loads(data.decode("utf-8")).get("version")
    print(f"Signed catalog version {version} with key {body['key_id']}: {sig_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
