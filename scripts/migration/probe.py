"""Validate and reconcile the output of the isolated read-only SQL probe."""

from dataclasses import dataclass

from package_audit import _check_file
from snapshot import decode, digest, fingerprint
from source_map import CLIENTS, OPTIONAL, SOURCES
from values import integer, require

ACK_MIGRATION = "107_create_inventory_sync_acknowledgements.sql"
ACK_TABLE = "inventory_sync_acknowledgements"


def reviewed_digest(reviewed):
    """Bind every filename to its approved current and historical digests."""
    require(isinstance(reviewed, dict) and reviewed)
    normalized = {}
    for name, choices in reviewed.items():
        require(isinstance(choices, (list, tuple, set, frozenset)) and choices)
        for checksum in choices:
            _check_file(name, checksum)
        require(len(set(choices)) == len(choices))
        normalized[name] = sorted(choices)
    return digest(normalized)


@dataclass(frozen=True, init=False)
class IndividualHistory:
    """Proof for installations predating the fresh-install baseline table."""

    checksum: str
    count: int
    reviewed_sha256: str
    requires_acknowledgements: bool

    def __init__(self, records, reviewed):
        # reviewed is an independent, complete filename -> accepted digest list.
        # Never normalize unrecognized migration files or skip failed attempts.
        policy = reviewed_digest(reviewed)
        require(isinstance(records, (list, tuple)) and len(records) == len(reviewed))
        seen = set()
        for record in records:
            require(isinstance(record, (list, tuple)) and len(record) == 3)
            filename, success, checksum = record
            require(isinstance(filename, str) and success is True and filename not in seen and filename in reviewed)
            fingerprint(checksum)
            require(checksum in reviewed[filename])
            seen.add(filename)
        object.__setattr__(self, "count", len(records))
        object.__setattr__(self, "checksum", digest(sorted(records)))
        object.__setattr__(self, "reviewed_sha256", policy)
        object.__setattr__(self, "requires_acknowledgements", ACK_MIGRATION in seen)


def schema_digest(definitions, *, individual=False, acknowledgements=False):
    """Validate exact relation coverage, ordered keys and per-table hashes."""
    require(isinstance(definitions, dict))
    expected = SOURCES.keys() - CLIENTS
    if individual:
        expected.remove("schema_baselines")
    require(expected - OPTIONAL <= definitions.keys() <= expected)
    require(not acknowledgements or ACK_TABLE in definitions)
    for name, entry in definitions.items():
        require(isinstance(entry, dict) and entry.keys() == {"key", "definition_sha256"})
        require(entry["key"] == list(SOURCES[name].key))
        fingerprint(entry["definition_sha256"])
    return digest({name: row["definition_sha256"] for name, row in definitions.items()})


def probe_definitions(sources, *, history=None, schema_only=False):
    """Return a closed, count-free copy after validating observation shape."""
    require(type(schema_only) is bool and not (schema_only and history is not None))
    require(history is None or isinstance(history, IndividualHistory))
    require(isinstance(sources, dict))
    definitions = {}
    for name, row in sources.items():
        require(isinstance(row, dict) and row.keys() == {"key", "definition_sha256", "count"})
        integer(row["count"], 0)
        if schema_only:
            # One scoring configuration is initialized by the release DDL.
            require(row["count"] <= (1 if name == "pab_scoring_config" else 0))
        definitions[name] = dict(key=row["key"], definition_sha256=row["definition_sha256"])
    checksum = schema_digest(definitions, individual=schema_only or history is not None,
                             acknowledgements=history is not None and history.requires_acknowledgements)
    if history is not None:
        require(sources["schema_migrations"]["count"] == history.count)
    return definitions, checksum


def read_probe(data, *, history=None, schema_only=False):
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
        require(isinstance(name, str) and name not in sources)
        sources[name] = {k: v for k, v in row.items() if k != "source"}
    _, checksum = probe_definitions(sources, history=history, schema_only=schema_only)
    return dict(server_version=header["server_version"], sources=sources, schema_sha256=checksum)


def verify_probe(bundle, probe, approved_schema):
    """Check against a separately retained schema digest and projected manifest."""
    fingerprint(approved_schema)
    require(probe["schema_sha256"] == approved_schema)
    require(probe["sources"].keys() == bundle["sources"].keys() - CLIENTS)
    for name, observed in probe["sources"].items():
        entry = bundle["sources"][name]
        require(isinstance(entry, dict) and observed.keys() <= entry.keys())
        for field, value in observed.items():
            require(entry[field] == value)
