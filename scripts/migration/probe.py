"""Validate and reconcile the output of the isolated read-only SQL probe."""

from dataclasses import dataclass

from snapshot import decode, digest, fingerprint
from source_map import CLIENTS, OPTIONAL, SOURCES
from values import integer, require


@dataclass(frozen=True, init=False)
class IndividualHistory:
    """Proof for installations predating the fresh-install baseline table."""

    checksum: str
    count: int

    def __init__(self, records, reviewed):
        # reviewed is an independent, complete filename -> accepted digest list.
        # Never normalize unrecognized migration files or skip failed attempts.
        require(records and len(records) == len(reviewed))
        seen = set()
        for filename, success, checksum in records:
            require(success is True and filename not in seen and filename in reviewed)
            fingerprint(checksum)
            require(checksum in reviewed[filename])
            seen.add(filename)
        object.__setattr__(self, "count", len(records))
        object.__setattr__(self, "checksum", digest(sorted(records)))


def read_probe(data, *, history=None):
    records = [decode(line) for line in data.splitlines() if line.strip()]
    require(len(records) >= 2 and all(isinstance(row, dict) for row in records))
    header, *rows, trailer = records
    require(header.keys() == {"server_version", "read_only", "isolation"})
    integer(header["server_version"])
    require(header["read_only"] is True and header["isolation"] == "repeatable read")
    require(trailer.keys() == {"relations"} and integer(trailer["relations"], 0) == len(rows))
    sources = {}
    for row in rows:
        require(row.keys() == {"source", "key", "definition_sha256", "count"})
        name = row["source"]
        require(name in SOURCES and name not in CLIENTS and name not in sources)
        require(row["key"] == list(SOURCES[name].key))
        integer(row["count"], 0)
        fingerprint(row["definition_sha256"])
        sources[name] = {k: v for k, v in row.items() if k != "source"}
    optional = set(OPTIONAL)
    if history is not None:
        require(isinstance(history, IndividualHistory) and "schema_baselines" not in sources)
        require(sources.get("schema_migrations", {}).get("count") == history.count)
        optional.add("schema_baselines")
    require(SOURCES.keys() - CLIENTS - optional <= sources.keys())
    return dict(server_version=header["server_version"], sources=sources,
                schema_sha256=digest({k: v["definition_sha256"] for k, v in sources.items()}))


def verify_probe(bundle, probe, approved_schema):
    """Check against a separately retained schema digest and projected manifest."""
    fingerprint(approved_schema)
    require(probe["schema_sha256"] == approved_schema)
    require(probe["sources"].keys() == bundle["sources"].keys() - CLIENTS)
    for name, observed in probe["sources"].items():
        for field, value in observed.items():
            require(bundle["sources"][name][field] == value)
