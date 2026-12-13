"""Your own note and tags on any row, kept in the state record so a catalog update never wipes them."""

from __future__ import annotations

MAX_TAGS = 20
MAX_TAG = 40
MAX_NOTE = 2000


class MetaError(ValueError):
    pass


def _clean_text(value: str, limit: int, what: str) -> str:
    text = " ".join(str(value or "").split())
    if len(text) > limit:
        raise MetaError(f"Keep the {what} to {limit} characters or fewer.")
    if any(ord(ch) < 32 for ch in text):
        raise MetaError(f"The {what} has a control character in it.")
    return text


def clean_note(value) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise MetaError("A note is plain text.")
    text = value.replace("\r\n", "\n").strip()
    if len(text) > MAX_NOTE:
        raise MetaError(f"Keep the note to {MAX_NOTE} characters or fewer.")
    if any(ord(ch) < 32 and ch not in "\n\t" for ch in text):
        raise MetaError("The note has a control character in it.")
    return text


def clean_tags(values) -> list[str]:
    if values is None:
        return []
    if not isinstance(values, list):
        raise MetaError("Tags are a list of words.")
    out: list[str] = []
    for value in values:
        if not isinstance(value, str):
            raise MetaError("Each tag is plain text.")
        tag = _clean_text(value, MAX_TAG, "tag").lower()
        if tag and tag not in out:
            out.append(tag)
    if len(out) > MAX_TAGS:
        raise MetaError(f"Use {MAX_TAGS} tags or fewer on one row.")
    return out


def record_blob(record: dict | None) -> str:
    record = record or {}
    return " ".join([str(record.get("user_note") or "")] + [str(tag) for tag in record.get("user_tags") or []]).lower()


def has_tag(item: dict, record: dict | None, tag: str) -> bool:
    wanted = (tag or "").strip().lower()
    if not wanted:
        return True
    mine = [str(value).lower() for value in (record or {}).get("user_tags") or []]
    built_in = [str(value).lower() for value in item.get("tags") or []]
    return wanted in mine or wanted in built_in
