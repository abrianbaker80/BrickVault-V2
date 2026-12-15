"""Read the two legacy Flutter journals from one private Windows profile.

The caller supplies file bytes and the independently inventoried backend names.
Only the caller may use the returned backend index. Never export its keys.
"""

from base64 import urlsafe_b64encode
from decimal import Decimal
import json

from snapshot import identity
from values import integer, require, uuid_string

_FAMILIES = {
    "inventory-mutation.pending": "client_inventory",
    "workbench.pending": "client_workbench",
}
_PROTOCOL = "receipt_protocol_version"
_INVALID = (ValueError, ArithmeticError, RecursionError)


def _unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


def _invalid_number(_):
    raise ValueError("Invalid preference number")


def _parse(text):
    # Shared preferences and command bodies can contain decimal numbers.
    return json.loads(text, object_pairs_hook=_unique, parse_float=Decimal, parse_constant=_invalid_number)


def _canonical(value):
    # Type-tag decimals so they cannot alias integers, strings or user objects.
    # Decimal preserves all persisted digits without a float conversion.
    if isinstance(value, Decimal):
        return "d" + str(value)
    if isinstance(value, dict):
        return "{" + ",".join(json.dumps(k) + ":" + _canonical(value[k]) for k in sorted(value)) + "}"
    if isinstance(value, list):
        return "[" + ",".join(_canonical(v) for v in value) + "]"
    return json.dumps(value)


def _text(value):
    return isinstance(value, str) and value and value == value.strip() and value.isprintable()


def _command(value, stream, backend):
    require(isinstance(value, str))
    command = _parse(value)
    require(isinstance(command, dict) and "request_id" in command)
    request = uuid_string(command["request_id"])
    protocol = None
    if stream == "client_inventory":
        # V1 matches the HTTP operation independently of receipt metadata.
        if _PROTOCOL in command:
            protocol = integer(command.pop(_PROTOCOL))
        require(command.keys() == {"request_id", "method", "path", "body"})
        require(command["method"] in ("POST", "PATCH", "PUT", "DELETE"))
        path = command["path"]
        require(_text(path) and (path.startswith("/") and not path.startswith("//")
                                 or path == backend + "/api/inventory/items"))
        require(isinstance(command["body"], dict))
    else:
        fields = {"request_id", "operation", "inventory_ids", "parameters"}
        require(command.keys() - {"requested_by"} == fields)
        require("requested_by" not in command or _text(command["requested_by"]))
        require(_text(command["operation"]) and isinstance(command["parameters"], dict))
        ids = command["inventory_ids"]
        require(isinstance(ids, list) and ids and all(integer(item) for item in ids))
        require(ids == sorted(set(ids)))
    return request, protocol, _canonical(command)


def _row(value, stream, backend, profile, identify):
    try:
        request, protocol, command = _command(value, stream, backend)
        key = ["command", command]
    except _INVALID:
        # The slot exists even when the saved value cannot be interpreted.
        request = protocol = None
        key = ["unreadable", _canonical(value)]
    row = dict(journal_id=identify("journal", profile, backend, stream, key), request_id=request)
    if stream == "client_inventory":
        row[_PROTOCOL] = protocol
    return row


def read_profile(raw, *, installation, profile, backends):
    """Return one private mapping per expected backend, including empty slots."""
    try:
        identify = identity(installation)
        uuid_string(profile)
        require(isinstance(backends, list) and backends and all(map(_text, backends)))
        require(len(set(backends)) == len(backends))
        require(isinstance(raw, bytes))
        prefs = _parse(raw.decode("utf-8"))
        require(isinstance(prefs, dict))
        result = {backend: {} for backend in backends}
        expected = {}
        for backend in backends:
            suffix = urlsafe_b64encode(backend.encode("utf-8")).decode("ascii")
            for family, stream in _FAMILIES.items():
                expected[f"{family}.v1.{suffix}"] = backend, stream
        for raw_key, value in prefs.items():
            key = raw_key.removeprefix("flutter.")
            lower = key.casefold()
            if not any(family in lower for family in _FAMILIES):
                continue
            require(key in expected)
            backend, stream = expected[key]
            require(stream not in result[backend])
            result[backend][stream] = _row(value, stream, backend, profile, identify)
        return result
    except _INVALID:
        pass
    # Do not retain the parser exception or its private source document.
    raise ValueError("Invalid workstation preference evidence")
