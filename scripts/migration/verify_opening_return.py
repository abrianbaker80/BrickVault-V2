"""Rehearse both return paths on one translated, wholly fictional opening."""

from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic_ns

import backout_target
import verify_opening_reservation_volume as volume
from backout_readback import ledger
from effect_boundary import assess, capture
from fixture_archive import capture_seed, restore_seed
from instance import PG_BIN
from opening import opening_plan
from opening_return import project, verify_return
from opening_return_market import observe, reconcile
from recovery_exclusion import frozen_source
from snapshot import FIELDS, digest, encode, identity
from values import require, stamp
from verify_postgres import disposable, expect_rejection
from verify_volume import fixture
from volume_restore import _disconnected


# The drill creates reference data, imports an opening, reads the simulator and
# records one reservation. A financial entry, movement, send or other business
# effect outside that scope requires separate reconstruction.
_EXPECTED = {
    "catalog", "locations", "commands", "audit", "jobs", "job_effects",
    "location_registry_events", "location_labels", "location_capacity_fences",
    "opening_runs", "opening_sources", "opening_lots", "opening_positions", "opening_orders",
    "opening_lines", "opening_claims", "opening_seals", "opening_cost_declarations",
    "opening_stock_admissions", "opening_reservations", "fulfillment_order_terms",
    "sim_inventory_sweeps", "sim_inventory_scopes", "sim_inventory_lots",
    "sim_order_scans", "sim_order_scan_scopes", "sim_order_read_requests", "sim_order_read_headers",
    "sim_order_read_attempts", "sim_order_revisions", "sim_customer_demand_events",
    "sim_customer_demand_allocations", "sim_customer_demand_frontiers", "sim_marketplace_calls",
    "sim_marketplace_call_outcomes", "sim_order_collection_hints", "sim_inventory_reconciliation_requests",
    "sim_inventory_reconciliation_starts", "sim_inventory_reconciliation_outcomes",
}


def boundary(baseline, frozen, *, preserved):
    decision = assess(baseline, frozen)
    expected = ["ledger_changed", "current_not_clear"] if preserved else []
    require(decision["reasons"] == expected and not decision["publish_allowed"])
    require(decision["branch"] == ("preserve" if preserved else "catch_up"))
    gates = {k: v for k, v in decision["after"].items() if v}
    require(gates == (dict(opening_stock_admissions=1, opening_reservations=1) if preserved else {}))
    if preserved:
        require({"opening_positions", "opening_claims", "opening_stock_admissions", "opening_reservations",
                 "opening_cost_declarations", "locations", "location_labels"} <= set(decision["changed"]) <= _EXPECTED)
        for table in ("locations", "location_labels"):
            require(baseline["facts"][table][0] == 0 and frozen["facts"][table][0] == 200)
    else:
        require(ledger(baseline) == ledger(frozen))
    return decision


def check_labels(lab, positions):
    # Creating a bin claims its canonical label in the location registry.
    # No aliases, renames or reassignments belong to this opening.
    labels = lab.sql("""
        SELECT b.id, b.code
        FROM brickvault.locations b JOIN brickvault.location_labels l ON l.location_id=b.id
        WHERE b.code=l.label AND b.code=l.label_key AND l.claimed_revision=1 AND b.revision=1
    """, lab.database, "bv_migrator").splitlines()
    expected = {p["locationId"] + "|" + p["binCode"] for p in positions}
    require(len(labels) == len(expected) == 200 and set(labels) == expected)


def _seed(bundle):
    return {name: bundle["sources"].get(name, {}).get("rows", []) for name in FIELDS}


def compare_positions(bundle, plan, rows, recovered):
    """Check all bins, not just the sold listing or the grand total."""
    run, = plan["runs"]
    require(run["input_sha256"] == digest(bundle) and not run["publish_allowed"])
    key = identity(bundle["installation"])
    locations = {r["location_id"]: r["location_code"] for r in recovered["locations"]}
    lots = {r["inventory_id"]: r for r in recovered["inventory_items"]}
    positions = {p["placement"]: p for p in plan["positions"]}
    readback = {p["positionId"]: p for p in rows}
    require(len(positions) == len(plan["positions"]) == len(recovered["inventory_locations"])
            == len(readback) == len(rows) == 2000)
    claimed = {}
    for a in recovered["order_item_allocations"]:
        slot = a["inventory_location_id"]
        require(a["quantity_picked"] == a["quantity_packed"] and not a["released_at"])
        claimed[slot] = claimed.get(slot, 0) + a["quantity_reserved"] - a["quantity_packed"]
    total = Decimal(0)
    for place in recovered["inventory_locations"]:
        slot = place["inventory_location_id"]
        source = lots[place["inventory_id"]]
        translated = positions.pop(key("inventory_locations", slot))
        require(translated["lot"] == key("inventory_items", source["inventory_id"]))
        live = readback.pop(translated["position_id"])
        require(live["runId"] == run["run_id"] and live["binCode"] == locations[place["location_id"]])
        require(live["inventoryId"] == str(source["bl_inventory_id"]))
        require((live["itemNumber"], live["condition"], live["colorId"]) ==
                (source["item_no"], source["condition"], source["color_id"]))
        units = place["quantity"]
        require(units == translated["quantity"] == live["originalQuantity"] == live["openQuantity"] == live["binQuantity"])
        require(live["buildQuantity"] == live["shippedQuantity"] == 0 and not live.get("countShortageOpen"))
        require(live["customerQuantity"] == claimed.get(slot, 0) and live["unclaimedQuantity"] == units - claimed.get(slot, 0))
        require(live["currency"] == "USD" and Decimal(live["unitCost"]) == Decimal("0.001"))
        require(Decimal(live["shippedItemCost"]) == 0 and Decimal(live["originalItemCost"]) ==
                Decimal(live["remainingItemCost"]) == units * Decimal("0.001"))
        total += Decimal(live["remainingItemCost"])
    require(not positions and not readback and total == Decimal("31.920"))
    return str(total)


def _read(orders, market):
    with volume.running_simulator(orders) as port, volume.simulator(market) as market_port:
        observed = observe(port, market_port, market.store_id)
    require(all(request[0] == "GET" for request in orders.requests + market.requests))
    return observed


def _target(archive, bundle, recovered, evidence):
    seed = _seed(bundle)
    with disposable(PG_BIN) as sql:
        restore_seed(sql, archive, seed)
        cluster = sql("SELECT system_identifier FROM pg_control_system()").strip().decode()
        for _ in range(2):
            backout_target.apply(sql, seed, recovered, evidence)
            rows, saved = backout_target.read(sql)
            require(encode(rows) == encode(recovered) and encode(saved) == encode(evidence))
        expect_rejection(lambda: backout_target.apply(sql, seed, recovered, dict(evidence, publish_allowed=True)))
        final, proof = backout_target.read(sql)
        require(encode(final) == encode(rows) and encode(proof) == encode(saved))
    return rows, cluster


def check_window(sale, expected_sale, start_us, end_us, protection=None):
    header = sale["header"]
    require(digest([header, sale["line"]]) == expected_sale)
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)

    def micros(instant):
        return (datetime.fromisoformat(stamp(instant, aware=True)) - epoch) // datetime.resolution

    protected_us = micros(protection["recordedAt"]) if protection is not None else end_us
    require(start_us < micros(header["date_ordered"]) <= micros(header["payment"]["date_paid"])
            <= protected_us <= end_us)


def _exercise(source, bundle, archive, baseline, orders, market, expected_sale, *, installed=None):
    started = monotonic_ns()
    frozen = source.sample()
    _disconnected(source.lab, restored=False)
    decision = boundary(baseline, frozen, preserved=installed is not None)
    observed = _read(orders, market)
    sale, differences = reconcile(_seed(bundle), observed, edited=installed is not None)
    header, line = sale["header"], sale["line"]
    if installed:
        plan, positions, choice, receipt, protection, attested = installed
        check_window(sale, expected_sale, baseline["captured_us"], attested["captured_us"], protection)
        require(attested["captured_us"] < frozen["captured_us"] and ledger(attested) == ledger(frozen))
        require(digest(plan) == digest(opening_plan(encode(bundle).encode())))
        require(protection["commandId"] == choice["commandId"] == receipt["commandId"] == receipt["entityId"])
        require(receipt["kind"] == "fulfillment-opening-reservation" and protection["orderRevision"] == 1)
        require(str(header["order_id"]) == choice["orderId"] and header["total_count"] == protection["quantity"])
        require(str(line["inventory_id"]) == protection["inventoryId"] == choice["inventoryId"])
        position, = [p for p in positions if p["positionId"] == protection["positionId"]]
        require(position["inventoryId"] == protection["inventoryId"] and position["binCode"] == protection["binCode"])
        require(position["locationId"] == protection["locationId"] and position["positionId"] == choice["positionId"])
        code = position["binCode"]
    else:
        check_window(sale, expected_sale, baseline["captured_us"], frozen["captured_us"])
        plan = opening_plan(encode(bundle).encode())
        # Before admission the sole recorded bin for this part is the only candidate.
        lot, = [r for r in bundle["sources"]["inventory_items"]["rows"]
                if r["bl_inventory_id"] == line["inventory_id"]]
        place, = [r for r in bundle["sources"]["inventory_locations"]["rows"]
                  if r["inventory_id"] == lot["inventory_id"]]
        code, = [r["location_code"] for r in bundle["sources"]["locations"]["rows"]
                 if r["location_id"] == place["location_id"] and not r["is_archived"]]
    recovered = project(bundle, header, line, bin_code=code)
    cost = compare_positions(bundle, plan, positions, recovered) if installed else None
    evidence = dict(branch=decision["branch"], source=archive.sha256, plan=plan["runs"][0]["plan_sha256"],
                    before=digest(baseline), frozen=digest(frozen), observed=digest(observed), bin_code=code,
                    reservation=digest([choice, receipt, protection]) if installed else None,
                    changed=decision["changed"],
                    remaining_usd=cost, listing_differences=differences, publish_allowed=False)
    rows, cluster = _target(archive, bundle, recovered, evidence)
    totals = verify_return(bundle, rows, header, line, bin_code=code)
    require((totals["on_hand"], totals["reserved"], totals["shipped"], totals["sellable"], totals["orders"])
            == (31920, 123, 80, 31797, 101))
    require(encode(_read(orders, market)) == encode(observed))
    final = source.sample()
    require(final["captured_us"] > frozen["captured_us"] and ledger(final) == ledger(frozen))
    _disconnected(source.lab, restored=False)
    return dict(evidence, target=digest(cluster), after=digest(final), controls=totals,
                restore_and_reconcile_ns=monotonic_ns()-started, outcome="hold", cutover_allowed=False)


def run():
    if not __debug__:
        raise RuntimeError("Run the fictional return rehearsal with assertions enabled.")
    bundle = fixture(later=True)
    archive = capture_seed(PG_BIN, _seed(bundle))
    with TemporaryDirectory(prefix="bv-m8-translated-return-") as root:
        with volume.isolated_instance(Path(root), "return", volume.local_port(volume.probe_listener)) as lab:
            _disconnected(lab, restored=False)
            build = volume._build(lab)
            orders = volume.SimulatedOrders()
            orders.filed.clear()
            market = volume.store()
            volume.opening_sales(orders, market)
            baseline = capture(lab)
            with frozen_source(lab) as source:
                expected = volume.new_sale(orders, market)
                catch = _exercise(source, bundle, archive, baseline, orders, market, expected)
            print("Before admission, the restored projection protected the missed order exactly once.", flush=True)
            volume.start(lab)
            measured, _, plan, orders, market, choice, receipt, expected = volume.exercise_switch(lab)
            owner = volume.signed_in(volume.Browser, lab)
            positions = volume.report(owner, volume.day(), volume.day())["openingInventory"]
            protection = owner.call(volume.ORDER)["protection"]
            attested = capture(lab)
            check_labels(lab, positions)
            with frozen_source(lab) as source:
                keep = _exercise(source, bundle, archive, baseline, orders, market, expected,
                                 installed=(plan, positions, choice, receipt, protection, attested))
            require(volume._build(lab) == build)
            require(catch["source"] == keep["source"] and catch["plan"] == keep["plan"])
            require(catch["target"] != keep["target"])
            return dict(build_sha256=build, catch_up=catch, preserve=keep,
                        simulated_switch_ns=measured["elapsed_ns"], publish_allowed=False, cutover_allowed=False)


if __name__ == "__main__":
    print(encode(run()))
