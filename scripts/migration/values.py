"""Strict scalar types for the offline interchange format."""

import re
from datetime import datetime
from uuid import UUID


def require(condition):
    if not condition:
        raise ValueError("invalid offline snapshot")


def integer(value, minimum=1):
    require(type(value) is int and minimum <= value <= 2**63 - 1)
    return value


def uuid_string(value):
    # UUID() can echo a malformed identifier in its integer conversion error.
    require(isinstance(value, str) and re.fullmatch(
        r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", value) and UUID(value).int)
    return value


def token(value, limit=64):
    require(isinstance(value, str) and 0 < len(value) <= limit)
    require(value.isprintable() and value == value.strip())
    return value


def stamp(value, *, aware=False):
    require(isinstance(value, str) and re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
        r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])?", value))
    parsed = datetime.fromisoformat(value)
    require((parsed.tzinfo is not None) == aware)
    return value


def amount(value, scale):
    require(isinstance(value, str) and re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.[0-9]+)?", value))
    whole, _, fraction = value.partition(".")
    require(len(whole) <= 10 - scale and len(fraction) <= scale)
    return value
