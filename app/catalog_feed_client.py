"""Signed catalog feed client with a safe fallback to the bundled catalog.

fetch_signed_catalog downloads a feed URL and its detached .sig file, then checks the
Ed25519 signature. load_catalog_with_fallback always returns a usable catalog: the applied
override when it is still valid, a freshly verified feed when one is configured, or the
catalog that shipped with the app. Offline, unconfigured, or tampered feeds never replace
the local catalog.
"""

from __future__ import annotations

import json
from pathlib import Path

from app.catalog_feed import CatalogFeed, FeedError, default_fetch, effective_catalog_path, verify_catalog_bytes
from app.editions import vendor_keys


def fetch_signed_catalog(url: str, fetch=None, token: str | None = None, keys_folder: Path | None = None) -> dict:
    """Download and verify a signed catalog. Raise FeedError with a plain reason on failure."""
    feed = CatalogFeed(
        Path("."),
        lambda: {"version": "0", "verified_on": "0", "suites": [], "items": [], "packs": []},
        lambda: {"catalog_feed_url": url},
        fetch=fetch or default_fetch,
        keys_folder=keys_folder,
    )
    return feed.fetch_and_verify(url, token="" if token is None else token)


def _read_catalog(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_catalog_with_fallback(
    shipped: str | Path,
    data_dir: str | Path,
    feed_url: str | None = None,
    fetch=None,
    token: str | None = None,
    keys_folder: Path | None = None,
) -> dict:
    """Return a catalog dict plus source, never raising for network or signature problems."""
    shipped_path = Path(shipped)
    data_path = Path(data_dir)
    bundled = _read_catalog(shipped_path)
    chosen = effective_catalog_path(shipped_path, data_path, keys_folder)
    if chosen != shipped_path:
        try:
            catalog = verify_catalog_bytes(
                chosen.read_bytes(),
                (data_path / "catalog_override.json.sig").read_bytes(),
                vendor_keys(keys_folder),
            )
            return {
                "ok": True,
                "source": "feed",
                "path": str(chosen),
                "catalog": catalog,
                "message": f"Using signed catalog {catalog.get('version')}.",
            }
        except (FeedError, OSError, ValueError):
            pass
    url = (feed_url or "").strip()
    if not url:
        return {
            "ok": True,
            "source": "bundled",
            "path": str(shipped_path),
            "catalog": bundled,
            "message": "No catalog feed is set. Using the catalog that shipped with the app.",
        }
    try:
        catalog = fetch_signed_catalog(url, fetch=fetch, token=token, keys_folder=keys_folder)
    except FeedError as exc:
        message = str(exc)
        signature_problem = any(word in message.lower() for word in ("signature", "trust", "match", "tamper"))
        return {
            "ok": not signature_problem,
            "source": "bundled",
            "path": str(shipped_path),
            "catalog": bundled,
            "message": message,
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": True,
            "source": "bundled",
            "path": str(shipped_path),
            "catalog": bundled,
            "message": f"The feed could not be downloaded ({exc.__class__.__name__}). Using the catalog that shipped with the app.",
        }
    return {
        "ok": True,
        "source": "feed",
        "path": url,
        "catalog": catalog,
        "message": f"Signed catalog {catalog.get('version')} verified.",
    }
