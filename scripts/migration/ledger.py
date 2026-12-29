"""Only open disposable V2 databases. No external connection or provider option."""

from contextlib import contextmanager
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from fulfillment_basis import check_basis, read_basis
from opening import TABLES, opening_plan, receipt
from opening_custody import check_custody, read_custody
from rehearsal import local_port
from snapshot import digest, encode
from values import require


@contextmanager
def rehearsal_cluster():
    # Use the product's role separation, embedded SQL, checksum history and
    # grants. A fresh random temporary directory cannot select an installed DB.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "foundation"))
    try:
        from instance import init, probe_listener
    finally:
        sys.path.pop(0)
    with TemporaryDirectory(prefix="bv-m8-ledger-") as directory:
        root = Path(directory)
        lab = init(root / "workspace", root / "keys", local_port(probe_listener))
        lab.pg_start()
        try:
            yield lab
        finally:
            lab.pg_stop()


def _transaction(tables, declaration=None):
    """Use COPY for data, including arbitrary quotes, newlines and backslashes.

    SQL identifiers come exclusively from the fixed table register. PostgreSQL
    compares the full multisets of typed records in both directions before
    committing. A retry may verify the same immutable run but cannot append.
    """
    require(tuple(tables) == TABLES)
    rows = []
    # Keep the historical plan and its digest unchanged. The optional
    # decision must be included before the seal and match on every retry.
    batch = dict(tables)
    seal = batch.pop("seals")
    batch["cost_declarations"] = [] if declaration is None else [declaration]
    batch["seals"] = seal
    # Pin the request independently of COPY. Losing a declaration from the
    # stream must never turn a priced first import into an unpriced seal.
    expected = "NULL" if declaration is None else f"'{digest(declaration)}'"
    for name, records in batch.items():
        for record in records:
            line = encode(record)
            require(not any(character in line for character in "\n\r\t\x01"))
            rows.append(name + "\t" + line)
    statements = [
        "BEGIN;",
        "SET LOCAL search_path=pg_catalog;",
        "SELECT pg_advisory_xact_lock(471139, 80);",
        "CREATE TEMP TABLE incoming (target text, doc jsonb) ON COMMIT DROP;",
        r"COPY pg_temp.incoming FROM STDIN WITH (FORMAT csv, DELIMITER E'\t', QUOTE E'\x01');",
        *rows, r"\.",
        "CREATE INDEX ON pg_temp.incoming (target);",
        f"""
            DO $cost$ BEGIN
                IF (SELECT count(*) <> {int(declaration is not None)}
                           OR min(encode(sha256(convert_to(brickvault.opening_cost_object(doc),'UTF8')),'hex'))
                              IS DISTINCT FROM {expected}
                    FROM pg_temp.incoming WHERE target='cost_declarations') THEN
                    RAISE check_violation USING CONSTRAINT='opening_cost_request';
                END IF;
            END $cost$;
        """,
        "CREATE TEMP TABLE first_import ON COMMIT DROP AS "
        "SELECT NOT EXISTS (SELECT FROM brickvault.opening_runs) AS allowed;",
    ]
    for name in batch:
        table = "brickvault.opening_" + name
        rows_sql = (f"SELECT p.* FROM pg_temp.incoming i CROSS JOIN LATERAL "
                    f"jsonb_populate_record(NULL::{table}, i.doc) p WHERE i.target='{name}'")
        statements.append(f"INSERT INTO {table} {rows_sql} AND (SELECT allowed FROM pg_temp.first_import);")
        statements.append(f"""
            DO $compare$ BEGIN
                IF EXISTS (
                    WITH expected AS ({rows_sql})
                    (TABLE {table} EXCEPT ALL TABLE expected)
                    UNION ALL
                    (TABLE expected EXCEPT ALL TABLE {table})
                ) THEN
                    RAISE check_violation USING CONSTRAINT='opening_readback_{name}';
                END IF;
            END $compare$;
        """)
    statements.extend(["SET CONSTRAINTS ALL IMMEDIATE;", "COMMIT;"])
    return "\n".join(statements)


def _readback(lab, database, plan):
    # Read again after commit, in a fresh read-only transaction. A claim
    # counts against availability once, even if it has already been picked.
    row = lab.sql("""
        BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
        SELECT r.plan_sha256, s.source_count,
          (SELECT coalesce(sum(quantity),0) FROM brickvault.opening_positions),
          (SELECT coalesce(sum(quantity),0) FROM brickvault.opening_claims WHERE line_id IS NULL),
          (SELECT coalesce(sum(quantity),0) FROM brickvault.opening_claims WHERE line_id IS NOT NULL),
          (SELECT coalesce(sum(picked),0) FROM brickvault.opening_claims),
          (SELECT coalesce(sum(bridge),0) FROM brickvault.opening_lines),
          (SELECT coalesce(sum(historical),0) FROM brickvault.opening_lines),
          (SELECT coalesce(sum(quantity),0) FROM brickvault.opening_lots WHERE unit_cost IS NULL),
          (SELECT count(*) FROM brickvault.opening_stock_admissions),
          (SELECT count(*) FROM brickvault.opening_count_events),
          (SELECT count(*) FROM brickvault.purchases),
          (SELECT count(*) FROM brickvault.offers),
          (SELECT count(*) FROM brickvault.jobs),
          (SELECT count(*) FROM brickvault.sim_publication_intents),
          (SELECT count(*) FROM brickvault.fulfillment_events),
          (SELECT count(*) FROM brickvault.financial_settlement_entries)
        FROM brickvault.opening_runs r JOIN brickvault.opening_seals s USING (run_id)
        WHERE NOT r.publish_allowed;
        COMMIT;
    """, database, "bv_migrator")
    summary = receipt(plan)
    totals, orders = summary["controls"], summary["custody"]
    expected = [summary["plan_sha256"], summary["rows"]["sources"], totals["recorded_units"],
                totals["active_build_units"], orders["reserved"], orders["picked"], orders["bridge"],
                orders["historical"], totals["unknown_cost_units"], 0, 0, 0, 0, 0, 0, 0, 0]
    require(row == "|".join(map(str, expected)))
    return summary


def _declaration(plan, decision, report):
    return dict(run_id=plan["runs"][0]["run_id"], scope=report["scope"], unit_cost=report["unit_cost"],
                decision_sha256=decision.expected_sha256, positions_sha256=report["positions_sha256"])


def _apply_with_custody(lab, database, plan, *, opening_cost=None):
    declaration = projection = None
    if opening_cost is not None:
        from opening_costs import cost_report, cost_summary
        from opening_cost_sql import verify_saved_cost
        projection = cost_report(plan, opening_cost)
        declaration = _declaration(plan, opening_cost, projection)
    lab.sql(_transaction(plan, declaration), database, "bv_migrator")
    summary = _readback(lab, database, plan)
    if declaration is not None:
        verify_saved_cost(lab, database, projection, opening_cost)
        summary["opening_cost"] = cost_summary(projection)
    rows = read_custody(lab, database)
    custody = check_custody(plan, projection, rows)
    custody["fulfillment_basis"] = check_basis(plan, rows, read_basis(lab, database))
    return summary, custody


def _apply(lab, database, plan, *, opening_cost=None):
    summary, _ = _apply_with_custody(lab, database, plan, opening_cost=opening_cost)
    return summary


def rehearse_ledger(data, *, opening_cost=None, **options):
    first = opening_plan(data, **options)
    second = opening_plan(data, **options)
    require(first == second)
    with rehearsal_cluster() as lab:
        result = _apply_with_custody(lab, lab.database, first, opening_cost=opening_cost)
        require(result == _apply_with_custody(lab, lab.database, first, opening_cost=opening_cost))
        other = "bv_m2_opening_repeat"
        lab.create_db(other)
        lab.migrate(other)
        lab.grants(other)
        require(result == _apply_with_custody(lab, other, second, opening_cost=opening_cost))
    summary, custody = result
    return dict(summary, position_custody=custody, independent_databases=2, verified_retry=True)
