"""Compressed storage for large text columns.

SQLite columns are dynamically typed, so one column can hold both forms: short text stays TEXT,
large text becomes a zlib BLOB. Readers call ``unpack`` on whatever they get, which also keeps
rows written before compression readable.
"""
from __future__ import annotations

import zlib

MIN_BYTES = 16 << 10   # smaller texts are a few percent of the volume; keep them plain


def pack(text, level=1):
    """Text -> value to store. Level 1 suits live writes; background jobs can afford more."""
    if not isinstance(text, str):
        return text
    raw = text.encode("utf-8")
    if len(raw) < MIN_BYTES:
        return text
    data = zlib.compress(raw, level)
    return data if len(data) < len(raw) else text


def unpack(value):
    """Stored value -> text; plain text and NULL pass through."""
    return zlib.decompress(value).decode("utf-8") if isinstance(value, bytes) else value
