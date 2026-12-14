"""Back up, restore and rotate the manifest signing key, and keep a list of trusted keys."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from app import signing


class PassphraseIn(BaseModel):
    passphrase: str = Field(min_length=1, max_length=1024)


class RestoreIn(BaseModel):
    backup: dict
    passphrase: str = Field(min_length=1, max_length=1024)


class TrustIn(BaseModel):
    public_key_pem: str = Field(min_length=1, max_length=4096)
    label: str = Field(default="", max_length=80)


def register(app: FastAPI) -> None:
    def data_dir():
        return app.state.config.data_dir

    def guarded(call):
        try:
            return call()
        except signing.SigningUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(400, f"Could not read or write the signing key: {exc}") from exc

    @app.get("/api/signing")
    def signing_status():
        current = signing.public_key(data_dir())
        return {
            "key_id": current["key_id"] if current else None,
            "public_key_pem": current["public_key_pem"] if current else None,
            "trusted": [{"key_id": row["key_id"], "label": row["label"]} for row in signing.trusted_keys(data_dir())],
        }

    @app.post("/api/signing/backup")
    def signing_backup(body: PassphraseIn):
        return guarded(lambda: signing.backup_key(data_dir(), body.passphrase))

    @app.post("/api/signing/restore")
    def signing_restore(body: RestoreIn):
        return guarded(lambda: signing.restore_key(data_dir(), body.backup, body.passphrase))

    @app.post("/api/signing/rotate")
    def signing_rotate():
        return guarded(lambda: signing.rotate_key(data_dir()))

    @app.post("/api/signing/trusted")
    def signing_trust(body: TrustIn):
        return guarded(lambda: signing.trust_key(data_dir(), body.public_key_pem, body.label))

    @app.delete("/api/signing/trusted/{key_id}")
    def signing_untrust(key_id: str):
        if not signing.untrust_key(data_dir(), key_id):
            raise HTTPException(404, "No trusted key with that ID.")
        return {"removed": key_id}
