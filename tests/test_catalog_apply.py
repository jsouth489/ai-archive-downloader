"""Apply catalog update adds new feed rows, including suite 11 and 12, and reports failures."""

from app.main import ROOT


def _feed(items):
    def fetch(url):
        if "catalog.json" in url:
            return {"items": items}
        if "api/models" in url:
            return []
        return {"tag_name": "v0", "assets": []}

    return fetch


def test_apply_adds_suite_11_and_12_feed_items(tmp_path, clock, disk):
    from fastapi.testclient import TestClient

    from app.main import create_app
    from tests.conftest import AUTH, make_config

    feed = [
        {"name": "New Uncensored Model", "src": "acme/new-uncensored", "method": "hf_snapshot", "kind": "hf", "suite": 11, "tier": "opt", "category": "open_weight_model", "gb": 1, "license": "Apache-2.0"},
        {"name": "New Cyber Model", "src": "acme/new-cyber", "method": "hf_snapshot", "kind": "hf", "suite": 12, "tier": "opt", "category": "open_weight_model", "gb": 1, "license": "Apache-2.0"},
    ]
    app = create_app(make_config(tmp_path, clock=clock, disk=disk, update_fetch=_feed(feed)))
    with TestClient(app, headers=AUTH) as client:
        status = client.post("/api/updates/check").json()
        assert status["feed_count"] == 2
        applied = client.post("/api/updates/apply", json={"items": status["feed_new"]}).json()
        assert applied["ok"] is True
        assert len(applied["added"]) == 2
        assert applied["errors"] == []
        names = {item["name"] for item in client.get("/api/items", params={"q": "New "}).json()["items"]}
        assert "New Uncensored Model" in names
        assert "New Cyber Model" in names


def test_apply_skips_a_duplicate_and_keeps_going(tmp_path, clock, disk):
    from fastapi.testclient import TestClient

    from app.main import create_app
    from tests.conftest import AUTH, make_config

    feed = [{"name": "Feed Model", "src": "acme/feed-model", "method": "hf_snapshot", "kind": "hf", "suite": 1, "tier": "opt", "category": "open_weight_model", "gb": 1, "license": "Apache-2.0"}]
    app = create_app(make_config(tmp_path, clock=clock, disk=disk, update_fetch=_feed(feed)))
    with TestClient(app, headers=AUTH) as client:
        items = client.post("/api/updates/check").json()["feed_new"]
        first = client.post("/api/updates/apply", json={"items": items}).json()
        assert first["added"]
        second = client.post("/api/updates/apply", json={"items": items}).json()
        assert second["added"] == []
        assert second["skipped"]
        assert second["ok"] is True


def test_apply_reports_a_bad_row_instead_of_failing_silently(client):
    bad = {"name": "Broken", "src": "acme/broken", "method": "not-a-method", "suite": 1}
    result = client.post("/api/updates/apply", json={"items": [bad]}).json()
    assert result["added"] == []
    assert result["errors"]
    assert result["ok"] is False
    assert "Broken" in result["errors"][0]["name"]


def test_apply_button_stays_above_the_refreshed_list_and_shows_progress():
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
    css = (ROOT / "static" / "styles.css").read_text(encoding="utf-8")
    drawer = html[html.index('id="updates-drawer"') : html.index("</section>", html.index('id="updates-drawer"'))]
    assert drawer.index('id="updates-apply"') < drawer.index('id="updates-list"')
    assert 'id="updates-progress"' in html
    assert 'id="updates-status"' in html
    assert "async function applyCatalogUpdates" in script
    assert "setUpdatesBusy(true)" in script
    assert "Catalog update finished" in script
    assert "drawer.hidden = true" in script
    assert "#updates-drawer .drawer-pin" in css
