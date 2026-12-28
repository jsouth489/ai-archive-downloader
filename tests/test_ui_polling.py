"""The page polls gently: it pauses in a hidden tab, skips unchanged snapshots and says when the app stops."""

from app.main import ROOT

JS = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
HTML = (ROOT / "static" / "index.html").read_text(encoding="utf-8")


def test_polling_pauses_in_a_hidden_tab_and_backs_off():
    assert 'addEventListener("visibilitychange"' in JS
    assert "if (document.hidden || state.signedOut) return;" in JS
    assert "setInterval(() => {\n      if (!state.signedOut) refreshSoon()" not in JS


def test_unchanged_snapshots_are_not_redrawn_and_focus_is_kept():
    assert "if (poll && text === poller.lastSnapshot) return;" in JS
    assert "if (catalogChanged) renderCatalog();" in JS
    assert "function keepFocus(render)" in JS


def test_a_lost_connection_shows_a_banner_with_a_reload_button():
    assert 'id="connection-banner"' in HTML and 'id="connection-reload"' in HTML
    assert "The archive app restarted" in JS and "is not answering" in JS


def test_validation_errors_read_as_sentences():
    assert "Array.isArray(detail)" in JS and "function validationText(rows)" in JS


def test_catalog_makers_and_items_sort_case_insensitively():
    assert 'sensitivity: "base"' in JS
    assert "localeCompare" in JS
    assert "makers.forEach((maker)" in JS
