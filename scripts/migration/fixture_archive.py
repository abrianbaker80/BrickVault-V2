"""Transfer one pre-outage fictional projection between disposable clusters."""

from dataclasses import dataclass, field
from hashlib import sha256
from subprocess import CalledProcessError

import backout_target
from snapshot import digest, encode
from values import require
from verify_postgres import disposable


@dataclass(frozen=True, slots=True)
class _Receipt:
    sha256: str
    _archive: bytes = field(repr=False)
    _seed: str
    _empty_schema: str
    _schema: str
    _source: int


def _cluster(sql):
    # A fresh target has neither user objects (checked by schema digest) nor
    # large objects, whose contents would be invisible to a schema-only dump.
    value = sql("""SELECT system_identifier FROM pg_control_system()
                   WHERE NOT EXISTS (SELECT FROM pg_largeobject_metadata);""").strip()
    require(value.isdigit())
    return int(value)


def _verify_seed(sql, seed):
    rows, proof = backout_target.read(sql)
    require(proof is None and encode(rows) == encode(seed))
    require(sql("""SELECT (SELECT seed FROM backout.origin) = backout.image()
                       AND NOT EXISTS (SELECT FROM backout.proof);""").strip() == b"t")


def capture_seed(binaries, seed):
    """Create the origin once and keep its custom-format dump in this process."""
    with disposable(binaries) as sql:
        source = _cluster(sql)
        empty = sha256(sql.schema_definition()).hexdigest()
        backout_target.initialize(sql, seed)
        _verify_seed(sql, seed)
        schema = sha256(sql.schema_definition()).hexdigest()
        require(schema != empty)
        data = sql.dump_backout()
        require(data.startswith(b"PGDMP"))
        return _Receipt(sha256(data).hexdigest(), data, digest(seed), empty, schema, source)


def restore_seed(sql, receipt, seed):
    """Reject stale inputs before restoring. Never overwrite an existing target."""
    require(isinstance(receipt, _Receipt) and digest(seed) == receipt._seed)
    require(sha256(receipt._archive).hexdigest() == receipt.sha256)
    try:
        require(_cluster(sql) != receipt._source)
        require(sha256(sql.schema_definition()).hexdigest() == receipt._empty_schema)
        sql.restore_backout(receipt._archive)
        # Compare the complete schema, including the functions, foreign keys,
        # checks and statement triggers that guard both evidence tables.
        require(sha256(sql.schema_definition()).hexdigest() == receipt._schema)
        _verify_seed(sql, seed)
    except CalledProcessError as error:
        raise ValueError("fictional recovery archive failed verification") from error
