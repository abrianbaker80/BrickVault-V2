"""Validate and reconcile the output of the isolated read-only SQL probe."""

from snapshot import decode, digest, fingerprint
from source_map import CLIENTS, OPTIONAL, SOURCES
from values import integer, require


def read_probe(data):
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
    require(SOURCES.keys() - CLIENTS - OPTIONAL <= sources.keys())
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
