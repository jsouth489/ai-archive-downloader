"""P1-3: the Hugging Face token can survive a restart, but never lands on the archive."""

import os

from fastapi.testclient import TestClient

from app.main import create_app
from app.prereqs import TokenStore
from app.secretbox import TOKEN_FILE, TokenVault
from tests.conftest import AUTH, make_config

SECRET = "hf_exampleTokenValue123"


class XorProtector:
    def protect(self, data: bytes) -> bytes:
        return bytes(b ^ 0x5A for b in data)

    def unprotect(self, blob: bytes) -> bytes:
        return bytes(b ^ 0x5A for b in blob)


def _files_containing(root, needle: bytes):
    hits = []
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            path = os.path.join(dirpath, name)
            try:
                with open(path, "rb") as handle:
                    if needle in handle.read():
                        hits.append(path)
            except OSError:
                continue
    return hits


def test_vault_round_trips_through_the_protector(tmp_path):
    vault = TokenVault(tmp_path, XorProtector())
    vault.save(SECRET)
    raw = (tmp_path / TOKEN_FILE).read_bytes()
    assert SECRET.encode() not in raw
    assert vault.load() == SECRET
    vault.forget()
    assert not vault.exists()
    assert vault.load() is None


def test_saved_file_is_owner_only(tmp_path):
    if os.name == "nt":
        return
    TokenVault(tmp_path).save(SECRET)
    assert (tmp_path / TOKEN_FILE).stat().st_mode & 0o777 == 0o600


def test_without_remember_nothing_is_written(tmp_path):
    vault = TokenVault(tmp_path)
    store = TokenStore(vault)
    store.set(SECRET)
    assert store.get() == SECRET
    assert not vault.exists()
    assert not store.remembered()


def test_remember_then_restart_loads_the_token(tmp_path):
    vault = TokenVault(tmp_path, XorProtector())
    TokenStore(vault).set(SECRET, remember=True)
    again = TokenStore(TokenVault(tmp_path, XorProtector()))
    assert again.get() == SECRET
    assert again.remembered()


def test_clear_forgets_the_saved_copy(tmp_path):
    vault = TokenVault(tmp_path)
    store = TokenStore(vault)
    store.set(SECRET, remember=True)
    store.clear()
    assert not vault.exists()
    assert TokenStore(TokenVault(tmp_path)).get() is None


def test_api_remember_keeps_it_off_the_archive_and_out_of_export(tmp_path, clock, disk):
    config = make_config(tmp_path, clock=clock, disk=disk)
    with TestClient(create_app(config), headers=AUTH) as client:
        reply = client.post("/api/auth/token", json={"token": SECRET, "remember": True}).json()
        assert reply == {"provider": "hf", "token_set": True, "remembered": True}
        assert client.get("/api/snapshot").json()["token_remembered"] is True
        assert SECRET not in client.get("/api/export").text
        manifest = client.post("/api/manifest/export")
        assert SECRET not in manifest.text
    assert _files_containing(tmp_path / "nas", SECRET.encode()) == []
    assert (config.data_dir / TOKEN_FILE).exists()

    with TestClient(create_app(make_config(tmp_path, clock=clock, disk=disk)), headers=AUTH) as client:
        assert client.get("/api/snapshot").json()["token_set"] is True
        assert client.delete("/api/auth/token").json() == {"provider": "hf", "token_set": False, "remembered": False}
    assert not (config.data_dir / TOKEN_FILE).exists()


def test_api_without_remember_does_not_survive_restart(tmp_path, clock, disk):
    with TestClient(create_app(make_config(tmp_path, clock=clock, disk=disk)), headers=AUTH) as client:
        reply = client.post("/api/auth/token", json={"token": SECRET}).json()
        assert reply == {"provider": "hf", "token_set": True, "remembered": False}
    with TestClient(create_app(make_config(tmp_path, clock=clock, disk=disk)), headers=AUTH) as client:
        assert client.get("/api/snapshot").json()["token_set"] is False
