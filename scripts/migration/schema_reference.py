"""Bind historical table definitions to a separately reviewed release.

Build only on an isolated schema-only database. Independently verify release
provenance, DDL construction and the retained reference pin outside this library.
"""

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from observer import guarded
from probe import ACK_MIGRATION, ACK_TABLE, IndividualHistory, probe_definitions, read_probe, reviewed_digest, schema_digest
from snapshot import decode, digest, encode, fingerprint
from values import integer, require

_FORMAT = "brickvault-individual-schema-reference-v1"


def _policy(release, reviewed):
    policy = reviewed_digest(reviewed)
    require(isinstance(release, dict) and release.keys() == reviewed.keys())
    for filename, current in release.items():
        fingerprint(current)
        require(current in reviewed[filename])
    return dict(format=_FORMAT, release_sha256=digest(release), reviewed_sha256=policy)


def _major(version):
    # PostgreSQL 10 and later encode the major version in the high digits.
    return integer(version, 100000) // 10000


def build_reference(read, *, release, reviewed):
    """Read the same isolated catalog twice. Retain no counts or names of release files."""
    policy = _policy(release, reviewed)
    query = guarded(read, reference=True)
    script = Path(__file__).with_name("probe.sql").read_text(encoding="utf-8")
    try:
        first = query(script).encode()
        observed = read_probe(first, schema_only=True)
        require(first == query(script).encode())
        definitions, _ = probe_definitions(observed["sources"], schema_only=True)
        require(ACK_MIGRATION not in release or ACK_TABLE in definitions)
        return encode(dict(policy, server_major=_major(observed["server_version"]), definitions=definitions)).encode()
    except (ValueError, TypeError, RecursionError, OverflowError):
        pass
    # Discard decoder exceptions and their input documents.
    raise ValueError("invalid reference observation")


@dataclass(frozen=True, init=False)
class SchemaReference:
    """An independently pinned schema for one release and exact ledger policy."""

    checksum: str
    schema_sha256: str
    reviewed_sha256: str
    release_sha256: str
    server_major: int

    def __init__(self, data, *, expected_sha256, release, reviewed):
        fingerprint(expected_sha256)
        require(type(data) is bytes and sha256(data).hexdigest() == expected_sha256)
        policy = _policy(release, reviewed)
        try:
            record = decode(data)
            require(isinstance(record, dict) and record.keys() == policy.keys() | {"server_major", "definitions"})
            require(encode(record).encode() == data)
            require(all(record[k] == value for k, value in policy.items()))
            major = integer(record["server_major"], 10)
            schema = schema_digest(record["definitions"], individual=True, acknowledgements=ACK_MIGRATION in release)
        except (ValueError, TypeError, RecursionError, OverflowError):
            pass
        else:
            object.__setattr__(self, "checksum", expected_sha256)
            object.__setattr__(self, "schema_sha256", schema)
            object.__setattr__(self, "reviewed_sha256", policy["reviewed_sha256"])
            object.__setattr__(self, "release_sha256", policy["release_sha256"])
            object.__setattr__(self, "server_major", major)
            return
        raise ValueError("invalid schema reference")

    def check(self, probe, history):
        """Recompute the observed definition hash, including the exact table set."""
        require(isinstance(history, IndividualHistory) and history.reviewed_sha256 == self.reviewed_sha256)
        require(isinstance(probe, dict) and probe.keys() == {"server_version", "sources", "schema_sha256"})
        require(_major(probe["server_version"]) == self.server_major)
        _, checksum = probe_definitions(probe["sources"], history=history)
        require(checksum == probe["schema_sha256"] == self.schema_sha256)
