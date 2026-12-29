"""Reconcile a declared cost projection to the sealed, unmodified opening."""

from collections import Counter
from decimal import Decimal, localcontext

from opening_costs import OpeningDecision, cost_summary
from snapshot import decode, digest, encode, identity
from values import require


def _read(lab, db):
    # Count every binding before joining to positive positions. A zero lot
    # or an out-of-scope item can still make a listing ambiguous.
    result = lab.sql("""
        BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
        SET LOCAL search_path = pg_catalog;
        WITH inventory AS (
            SELECT run_id, source AS lot, fact, fact->>'bl_inventory_id' AS listing,
                   count(fact->>'bl_inventory_id') OVER
                       (PARTITION BY run_id, fact->>'bl_inventory_id') AS owners
            FROM brickvault.opening_sources WHERE stream='inventory_items'
        ), verified AS (
            SELECT p.run_id, p.position_id, p.lot, p.placement, p.location_id, p.quantity,
                   i.fact#>>'{money,cost_per_unit}' AS legacy_unit_cost,
                   l.quantity AS lot_units, i.listing, i.owners, i.fact->>'item_type' AS item_type,
                   (cache.fact->>'quantity')::bigint AS cached,
                   (cache.fact->>'last_refreshed_at')::timestamptz >
                       (opening.evidence->>'captured_at')::timestamptz AS future_cache
            FROM brickvault.opening_positions p
            JOIN brickvault.opening_lots l USING (run_id,lot)
            JOIN inventory i USING (run_id,lot)
            JOIN brickvault.opening_runs opening USING (run_id)
            LEFT JOIN brickvault.opening_sources cache
              ON cache.run_id=p.run_id AND cache.stream='bricklink_store_inventory_cache'
             AND cache.fact->>'bl_inventory_id'=i.listing
            WHERE l.quantity=(i.fact->>'quantity')::bigint
              AND l.unit_cost IS NOT DISTINCT FROM (i.fact#>>'{money,cost_per_unit}')::numeric
              AND p.extended_cost IS NOT DISTINCT FROM p.quantity*l.unit_cost
        )
        SELECT json_build_object(
            'run_id', r.run_id, 'installation', r.installation, 'snapshot', r.snapshot,
            'input_sha256', r.input_sha256, 'plan_sha256', r.plan_sha256,
            'recorded_units', (r.controls#>>'{stock,recorded_units}')::bigint,
            'position_count', (SELECT count(*) FROM brickvault.opening_positions),
            'positions', coalesce((SELECT json_agg(v ORDER BY v.position_id) FROM verified v
                                  WHERE v.run_id=r.run_id), '[]'::json))
        FROM brickvault.opening_runs r JOIN brickvault.opening_seals s USING (run_id)
        WHERE NOT r.publish_allowed AND (SELECT count(*) FROM brickvault.opening_runs)=1
          AND s.source_count=(SELECT count(*) FROM brickvault.opening_sources);
        COMMIT;
    """, db, "bv_migrator")
    require(bool(result))
    sealed = decode(result)
    require(sealed["run_id"] == identity(sealed["installation"])("opening_run", sealed["snapshot"]))
    require(len(sealed["positions"]) == sealed["position_count"])
    return sealed


def verify_cost_positions(lab, db, report, decision):
    """Check a separately pinned decision against a fresh SQL read, without posting."""
    require(type(decision) is OpeningDecision and isinstance(report, dict))
    requested = decision.read()
    sealed = _read(lab, db)
    require(report.get("decision_sha256") == decision.expected_sha256 == digest(requested))
    for key in ("installation", "snapshot", "input_sha256", "plan_sha256"):
        require(requested[key] == sealed[key])
    for key in ("input_sha256", "plan_sha256", "scope", "unit_cost", "currency"):
        require(report.get(key) == requested[key])
    require(requested["scope"] in ("parts", "all_listed") and requested["currency"] == "USD")
    cost_summary(report)  # Reject extra fields and any asserted authority.
    positions = report.get("positions")
    require(isinstance(positions, list) and len(positions) == sealed["position_count"])
    require(digest(positions) == report.get("positions_sha256"))
    eligible = {}
    recorded = declared = unknown = unresolved = 0
    prior, excluded, cached = Counter(), Counter(), Counter()
    # Use decimal arithmetic on the independently read quantities. The
    # unrounded three-place rate fixes the scale of every extended amount.
    with localcontext() as context:
        context.prec = 64
        rate = Decimal(requested["unit_cost"])
        for row, stored in zip(positions, sealed["positions"]):
            expected = {key: stored[key] for key in (
                "position_id", "lot", "placement", "location_id", "quantity", "legacy_unit_cost")}
            quantity = stored["quantity"]
            recorded += quantity
            if (stored["owners"] == 1 and stored["listing"] is not None
                    and (requested["scope"] == "all_listed" or stored["item_type"] == "PART")):
                eligible[stored["lot"]] = [stored["listing"], stored["lot_units"]]
                declared += quantity
                if stored["placement"] is None:
                    unresolved += quantity
                prior["unknown" if stored["legacy_unit_cost"] is None else "recorded"] += quantity
                if stored["cached"] is None:
                    cached["missing"] += quantity
                elif stored["future_cache"]:
                    cached["after_capture"] += quantity
                else:
                    cached["same" if stored["cached"] == stored["lot_units"] else "different"] += quantity
                expected.update(basis="owner_declared", unit_cost=requested["unit_cost"],
                                extended_cost=format(rate * quantity, ".3f"))
            else:
                if requested["scope"] == "parts" and stored["item_type"] != "PART":
                    excluded["other_item_type"] += quantity
                else:
                    excluded["unbound" if stored["listing"] is None else "ambiguous_binding"] += quantity
                if stored["legacy_unit_cost"] is None:
                    unknown += quantity
                expected.update(basis="source_only", unit_cost=None, extended_cost=None)
            # Compare types too. Python equality alone would accept true as 1.
            require(encode(row) == encode(expected))
        amount = format(rate * declared, ".3f")
    require(recorded == sealed["recorded_units"])
    require(declared == sum(qty for _, qty in eligible.values()))
    require(requested["eligible_sha256"] == digest([[lot, *eligible[lot]] for lot in sorted(eligible)]))
    require(requested["declared_units"] == declared and requested["declared_amount"] == amount)
    totals = dict(recorded_units=recorded, declared_lots=len(eligible), declared_units=declared,
                  declared_amount=amount, source_only_units=recorded - declared, unknown_units=unknown,
                  excluded_units=dict(excluded), legacy_units=dict(prior), cache_comparison_units=dict(cached),
                  unresolved_placement_units=unresolved)
    require(encode(report.get("controls")) == encode(totals))


def verify_saved_cost(lab, db, report, decision):
    """Match the saved decision and every derived layer to independent source readback."""
    verify_cost_positions(lab, db, report, decision)
    raw = lab.sql("""
        BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
        SET LOCAL search_path=pg_catalog;
        SELECT json_build_object(
            'decision_sha256', b.decision_sha256, 'positions_sha256', b.positions_sha256,
            'scope', b.scope, 'unit_cost', b.unit_cost::text, 'currency', b.currency,
            'recorded_units', b.recorded_units, 'declared_units', b.declared_units,
            'declared_lots', b.declared_lots, 'declared_amount', b.declared_amount::text,
            'positions', b.positions, 'source_only_units', b.source_only_units,
            'unknown_units', b.unknown_units, 'unresolved_placement_units', b.unresolved_placement_units,
            'layers', (SELECT json_agg(json_build_object(
                'position_id',l.position_id, 'lot',l.lot, 'placement',l.placement,
                'location_id',l.location_id, 'quantity',l.quantity, 'basis',l.basis,
                'legacy_unit_cost',l.legacy_unit_cost, 'unit_cost',l.unit_cost::text,
                'extended_cost',l.extended_cost::text) ORDER BY l.position_id)
                FROM brickvault.opening_cost_layers l WHERE l.run_id=b.run_id))
        FROM brickvault.opening_cost_balances b JOIN brickvault.opening_seals s USING (run_id)
        JOIN brickvault.opening_runs r USING (run_id) WHERE NOT r.publish_allowed;
        COMMIT;
    """, db, "bv_migrator")
    require(bool(raw))
    saved = decode(raw)
    expected = {key: report[key] for key in ("decision_sha256", "positions_sha256", "scope", "unit_cost", "currency")}
    expected.update({key: report["controls"][key] for key in (
        "recorded_units", "declared_units", "declared_lots", "declared_amount",
        "source_only_units", "unknown_units", "unresolved_placement_units")})
    expected.update(positions=len(report["positions"]), layers=report["positions"])
    require(encode(saved) == encode(expected))
    return saved
