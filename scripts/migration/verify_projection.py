"""Exercise the restricted reader against a fictional SQL projection."""

from pathlib import Path

from examples import example
from isolated import DECIMALS, EVIDENCE, capture
from probe import IndividualHistory, read_probe
from snapshot import FIELDS, decode, digest, encode, rehearse
from source_map import CLIENTS, SOURCES
from values import require


def _source(rows):
    result = []
    for row in rows:
        item = dict(row)
        for field, column in EVIDENCE.items():
            if field in item:
                present = item.pop(field)
                item[column] = {"evidence": True} if present else None
        if "attempt_operation" in item:
            item["dispatch_attempt"] = dict(operation=item.pop("attempt_operation"),
                                            inventory_id=item.pop("attempt_inventory_id"))
        result.append(item)
    return result


def _type(rows, field):
    if field.endswith('_qty') or field.startswith('quantity'):
        return 'bigint'
    if field in DECIMALS:
        return "numeric"
    if field in EVIDENCE.values():
        return "jsonb"
    value = next((r[field] for r in rows if r[field] is not None), None)
    return {bool: "boolean", int: "bigint"}.get(type(value), "text")


def verify_projection(sql):
    fixture = example(interrupted=True)
    reference = rehearse(encode(fixture).encode())["logical"]
    checksum = digest("fictional SQL statement")
    applied = [["setup.sql", True, checksum]]
    reviewed = {"setup.sql": [checksum]}
    db = "brickvault_restore_example"
    sql(f"CREATE DATABASE {db}; CREATE ROLE exercise_reader;")
    statements = [f"\\connect {db}"]
    counts = {}
    for name, spec in SOURCES.items():
        if name in CLIENTS or name == "schema_baselines":
            continue
        if name == "schema_migrations":
            statements.append("CREATE TABLE schema_migrations (migration_id text PRIMARY KEY, "
                              "success boolean, checksum_sha256 text);"
                              f"INSERT INTO schema_migrations VALUES ('setup.sql',true,'{checksum}');")
            counts["public." + name] = 1
            continue
        typed = _source(fixture["sources"][name].get("rows", []))
        counts["public." + name] = len(typed)
        if typed:
            keys = typed[0].keys()
        else:
            keys = dict.fromkeys(EVIDENCE.get(k, k) for k in FIELDS.get(name, spec.key)
                                 if k not in ("attempt_operation", "attempt_inventory_id"))
        columns = ", ".join(f"{field} {_type(typed, field)}" for field in keys)
        statements.append(f"CREATE TABLE {name} ({columns}, PRIMARY KEY ({', '.join(spec.key)}));")
        if typed:
            # Only code-owned examples are used to construct this fixture.
            statements.append(f"INSERT INTO {name} SELECT * FROM jsonb_populate_recordset("
                              f"NULL::{name}, $fixture$" + encode(typed) + "$fixture$);")
    statements.append("GRANT USAGE ON SCHEMA public TO exercise_reader;"
                      "GRANT SELECT ON ALL TABLES IN SCHEMA public TO exercise_reader;")
    sql("\n".join(statements))

    def read(query):
        return sql(f"\\connect {db}\nSET ROLE exercise_reader; SET TIME ZONE 'UTC'; "
                   "SET default_transaction_read_only=on;\n" + query).decode("utf-8").strip()

    observed = read(Path(__file__).with_name("probe.sql").read_text(encoding="utf-8"))
    schema = read_probe(observed.encode(), history=IndividualHistory(applied, reviewed))["schema_sha256"]
    manifest = dict(format_version=1, backup_id="example", archive_verified=True, sha256=digest("database"),
                    row_counts=counts, snapshot_started_at=fixture["captured_at"])
    data, options = capture(
        read, installation=fixture["installation"], manifest=manifest, reviewed=reviewed,
        archive_sha256=digest("example archive"), schema_sha256=schema,
        journals={k: dict(rows=fixture["sources"][k]["rows"], observed_at="2026-02-02T12:00:00Z")
                  for k in CLIENTS},
    )
    require(decode(data)["controls"] == fixture["controls"])
    require(rehearse(data, **options)["logical"] == reference)
    print("Restricted SQL projection matched the independent fictional extract.")
