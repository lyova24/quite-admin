"""SQL integer ranges shared with the isolated SQLAlchemy 1.3 adapter."""

from sqlalchemy import INTEGER, BigInteger, Integer, SmallInteger


def integer_bounds(type_, *, sqlite_key=False):
    if not isinstance(type_, Integer):
        return {}
    name = type(type_).__name__.upper()
    bits = {"TINYINT": 8, "MEDIUMINT": 24}.get(name, 32)
    # SQLite INTEGER PRIMARY KEY uses a signed 64-bit rowid. Retain the
    # declared width for other integer types, including MySQL column overrides.
    if isinstance(type_, BigInteger) or (sqlite_key and type(type_) in (Integer, INTEGER)):
        bits = 64
    elif isinstance(type_, SmallInteger):
        bits = 16
    if getattr(type_, "unsigned", False):
        return {"minimum": 0, "maximum": 2**bits - 1}
    return {"minimum": -(2 ** (bits - 1)), "maximum": 2 ** (bits - 1) - 1}
