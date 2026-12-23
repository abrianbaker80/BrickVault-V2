"""Fictional proofs against the ordinary sealed ledger, never a production opening."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from decimal import Decimal
from hashlib import sha256

from examples import example
from ledger import _apply, _declaration, _transaction
from opening import TABLES, opening_plan
from opening_cost_sql import verify_cost_positions, verify_saved_cost
from opening_costs import OpeningDecision, cost_report, cost_summary, proposed_decision
from snapshot import digest, encode
from values import require
from verify_postgres import expect_rejection


def verify_declared_cost(lab, db, data):
    """Verify both scopes and reject altered positions even with fresh summaries."""
    plan = opening_plan(data)
    for scope, units, amount in (("parts", 3, "0.009"), ("all_listed", 5, "0.015")):
        raw = proposed_decision(plan, scope=scope, unit_cost="0.003")
        decision = OpeningDecision(data=raw, expected_sha256=sha256(raw).hexdigest())
        report = cost_report(plan, decision)
        require(report["controls"]["declared_units"] == units)
        require(report["controls"]["declared_amount"] == amount)
        verify_cost_positions(lab, db, report, decision)

    # The all-listed fixture has a part split 2+1 across two locations
    # and two separate one-unit sets with unknown legacy costs.
    def reject(changed):
        changed["positions_sha256"] = digest(changed["positions"])
        entries = [row for row in changed["positions"] if row["basis"] == "owner_declared"]
        changed["controls"].update(declared_units=sum(row["quantity"] for row in entries),
                                   declared_amount=format(sum(Decimal(r["extended_cost"]) for r in entries), ".3f"))
        expect_rejection(lambda: verify_cost_positions(lab, db, changed, decision))

    swapped = deepcopy(report)
    left, right = [r for r in swapped["positions"] if r["legacy_unit_cost"] is None]
    left["lot"], right["lot"] = right["lot"], left["lot"]
    reject(swapped)
    moved = deepcopy(report)
    left, right = [r for r in moved["positions"] if r["legacy_unit_cost"] is not None]
    for key in ("placement", "location_id"):
        left[key], right[key] = right[key], left[key]
    reject(moved)
    shifted = deepcopy(report)
    left, right = [r for r in shifted["positions"] if r["legacy_unit_cost"] is not None]
    left["extended_cost"], right["extended_cost"] = right["extended_cost"], left["extended_cost"]
    reject(shifted)
    altered = deepcopy(report)
    altered["positions"][0]["legacy_unit_cost"] = "0.0030"
    reject(altered)
    missing = deepcopy(report)
    missing["positions"].pop()
    reject(missing)
    for key in ("opening_allowed", "replay_allowed", "unrecognized"):
        altered = deepcopy(report)
        altered[key] = True
        reject(altered)
    for key in ("input_sha256", "plan_sha256", "decision_sha256"):
        altered = deepcopy(report)
        altered[key] = "0" * 64
        reject(altered)
    return report["controls"]["cache_comparison_units"]


def _terms(plan, scope, price):
    proposal = proposed_decision(plan, scope=scope, unit_cost=price)
    return OpeningDecision(data=proposal, expected_sha256=sha256(proposal).hexdigest())


def verify_durable_cost(lab, reject_write):
    """Exercise an atomic D23 opening, a restart and competing or missing approvals."""
    db = "bv_m2_opening_declaration"
    lab.create_db(db)
    lab.migrate(db)
    lab.grants(db)
    plan = opening_plan(encode(example()).encode())
    chosen = _terms(plan, "parts", "0.001")
    report = cost_report(plan, chosen)
    declaration = _declaration(plan, chosen, report)

    def query(statement):
        return lab.sql(statement, db, "bv_migrator")

    # A missing row, an unexpected decision or a fully consistent substitute
    # must fail before a new opening can be sealed, even on the first try.
    original = _transaction(plan, declaration)
    line = "cost_declarations\t" + encode(declaration) + "\n"
    require(original.count(line) == 1)
    other = _terms(plan, "all_listed", "0.002")
    substitute = _declaration(plan, other, cost_report(plan, other))
    for sql in (original.replace(line, ""), original.replace(line, line * 2),
                original.replace(line, "cost_declarations\t" + encode(substitute) + "\n"),
                _transaction(plan).replace("seals\t", line + "seals\t")):
        require(sql != original)
        reject_write(lambda: query(sql))
        require(query("SELECT count(*) FROM brickvault.opening_runs") == "0")

    # Force the database to recompute the exact eligibility and position
    # digests. Each mismatch must roll back the original opening too.
    for patch in (dict(decision_sha256="0" * 64), dict(positions_sha256="a" * 64), dict(scope="all_listed"),
                  dict(unit_cost="0.0011"), dict(unit_cost="0.002"), dict(unit_cost="0.000")):
        reject_write(lambda: query(_transaction(plan, declaration | patch)))
        require(query("""SELECT (SELECT count(*) FROM brickvault.opening_runs),
                             (SELECT count(*) FROM brickvault.opening_cost_declarations),
                             (SELECT count(*) FROM brickvault.opening_seals)""") == "0|0|0")

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(lambda _: _apply(lab, db, plan, opening_cost=chosen), (1, 2))
    require(first == second and first["opening_cost"] == cost_summary(report))
    require(query("""SELECT recorded_units, declared_units, declared_amount, source_only_units,
                            unknown_units, unresolved_placement_units
                     FROM brickvault.opening_cost_balances""") == "5|3|0.003|2|2|0")
    require(query("""SELECT count(*), sum(quantity), sum(extended_cost),
                            sum(legacy_unit_cost::numeric * quantity)
                     FROM brickvault.opening_cost_layers WHERE basis='owner_declared'""") == "2|3|0.003|3.6960")
    # No append, deletion, repricing, implicit removal or retroactive grant.
    for statement in ("UPDATE brickvault.opening_cost_declarations SET unit_cost=0.002",
                      "DELETE FROM brickvault.opening_cost_declarations",
                      "INSERT INTO brickvault.opening_cost_declarations SELECT * FROM brickvault.opening_cost_declarations"):
        reject_write(lambda: query(statement))
    for table in (*TABLES, "cost_declarations"):
        reject_write(lambda: query(f"TRUNCATE brickvault.opening_{table} CASCADE"))
    verify_saved_cost(lab, db, report, chosen)
    for other in (None, _terms(plan, "parts", "0.002"), _terms(plan, "all_listed", "0.001")):
        reject_write(lambda: _apply(lab, db, plan, opening_cost=other))

    lab.pg_stop()
    lab.pg_start()
    verify_saved_cost(lab, db, report, chosen)
    require(_apply(lab, db, plan, opening_cost=chosen) == first)
    require(query("SELECT count(*) FROM brickvault.opening_cost_declarations") == "1")
    print("Declared cost survived restart and concurrent retries. Three units retained USD 0.003. "
          "Two units remained source only. Divergent decisions were rejected.")
