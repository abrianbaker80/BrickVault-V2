"""Private location names for a blind sheet. Never add them to the sealed worksheet."""

from collections import Counter
from pathlib import Path
from unicodedata import normalize

from archive_evidence import scan
from observer import guarded
from opening import opening_plan
from physical_evidence import physical_worksheet
from snapshot import RESTORED, decode, digest, encode
from values import require, token


_NAMES = """SELECT row_to_json(item) FROM (
    SELECT location_id, location_code, parent_location_id, is_archived, location_name
    FROM public.locations ORDER BY location_id
) item;"""


def _read_names(read, bundle, probe_data):
    # As in isolated.observe, require a trusted immutable restore. Check the
    # full-row root on both sides because the projection omits location_name.
    query = guarded(read)
    script = Path(__file__).with_name("probe.sql").read_text(encoding="utf-8")
    entry = bundle["sources"]["locations"]
    expected = bundle["archive_roots"]["locations"]

    def check():
        require(query(script).encode() == probe_data)
        roots, _ = scan(query, {"locations": entry})
        if roots["locations"] != expected:
            raise ValueError("Location records differ from the verified capture")

    check()
    data = query(_NAMES)
    if query(_NAMES) != data:
        raise ValueError("Location records changed while preparing the count")
    check()
    records = [decode(line) for line in data.split("\n") if line]
    names = {}
    for record in records:
        require(type(record) is dict and "location_id" in record and "location_name" in record)
        names[str(record["location_id"])] = record.pop("location_name")
    # Matches every sorted original key, code, parent and archive flag.
    require(digest(records) == entry["checksum"])
    return names


def _path_key(path):
    # Punctuation and case can be hard to distinguish on physical labels.
    return tuple("".join(c for c in normalize("NFKC", name).casefold() if c.isalnum()) for name in path)


def _paths(plan, names):
    active = {r["source"]: (r["fact"]["parent"], names[r["original_key"]])
              for r in plan["sources"] if r["stream"] == "locations" and not r["fact"]["archived"]}
    paths = {}
    for location in active:
        key, chain, seen = location, [], set()
        while key is not None and key not in paths:
            if key not in active or key in seen:
                raise ValueError("Cannot verify active location ancestry")
            seen.add(key)
            chain.append(key)
            key = active[key][0]
        path = paths.get(key, ())
        for member in reversed(chain):
            try:
                name = token(active[member][1], limit=255)
            except ValueError:
                raise ValueError("Missing or unsupported active location name") from None
            if "/" in name:
                raise ValueError("A location name contains the printed path separator")
            path = paths[member] = (*path, name)
    # Include active locations with no worksheet rows, even for a focused count.
    counts = Counter(map(_path_key, paths.values()))
    return {key: (path, counts[_path_key(path)] > 1) for key, path in paths.items()}


def verified_paths(read, later, rows, release, plan_sha256):
    """Bind a full or partial blank sheet to the same later capture and restore."""
    data, proof = later
    plan = opening_plan(data, **proof)
    bundle = decode(data)
    if bundle["format"] != RESTORED:
        raise ValueError("Named counts require a version 4 restore with archive roots")
    require(plan["runs"][0]["plan_sha256"] == plan_sha256)
    templates = {r["position_id"]: r for r in physical_worksheet(plan, release=release)}
    for row in rows:
        require(encode(row) == encode(templates.get(row["position_id"])))
    return _paths(plan, _read_names(read, bundle, proof["probe_data"]))
