"""Exercise search and page limits on a large installed opening with one shipped order."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch
from uuid import uuid4

from ledger import _apply_with_custody, local_port
from opening_stock import admit, preview
from verify_batch import (Browser, SimulatedOrders, discover, isolated_instance, probe_listener,
                          reserve, running_simulator, sales, signed_in, store)
from verify_opening_cost import _terms, encode, opening_plan
from verify_opening_financials import (command, day, handoff, inspection, parcel, prepare_parcel,
                                       report, require, submit)
from verify_volume import fixture

from verify import run_workbench_tests
from verify_add_part import bin_with_capacity
from verify_intake_receiving import item
from verify_management_exports import download


def populate(lab):
    plan = opening_plan(encode(fixture(later=True)).encode())
    run = plan["runs"][0]["run_id"]
    _apply_with_custody(lab, lab.database, plan, opening_cost=_terms(plan, "all_listed", "0.001"))

    def section(ordinal):
        owner = signed_in(Browser, lab)
        for k in range(ordinal, 201, 4):
            bin_with_capacity(owner, f"B-{k:04d}", None)
        for k in range(ordinal, 2001, 4):
            item(owner, "part", f"Training-{k}", "Fictional plate", 2)

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(section, range(1, 5)))
    proof = preview(lab, run)
    require((proof["included"], proof["excluded"], len(proof["positions"])) == (31920, 0, 2000))
    admit(lab, run, proof["reviewed_sha256"])
    return plan


def ship(lab, owner):
    orders = SimulatedOrders()
    orders.filed.clear()
    sales(orders, store())
    accepted = {}
    with running_simulator(orders) as port:
        pending = discover(lab, owner, orders, port, accepted)
        reserve(lab, orders, port, pending, accepted)
    require(len(accepted) == 60 and all(method == "GET" for method, _, _ in orders.requests))
    route = "fulfillment/orders/80041/"
    data = owner.call(route + "custody")["opening"]
    source, = data["sources"]
    require(source["itemNumber"] == "Training-41" and source["pickable"] == 2)
    pick = dict(commandId=str(uuid4()), runId=data["runId"], orderId=data["orderId"], expectedVersion=0,
                expectedOrderRevision=1, action="pick", pickId=None, quantity=2, toteCode="VERIFY-VOL",
                **{k: source[k] for k in ("claimId", "positionId", "binCode", "itemNumber", "colorId", "condition")})
    pack = dict(command(pick, submit(owner, pick), 2), confirmedOrder="80041")
    box = parcel(owner, pack)["entityId"]
    prepare_parcel(owner, 80041, box)
    receipt = dict(inspection(owner.call(route + "shipping"), box), orderId="80041", confirmedOrder="80041")
    handoff(owner, receipt)


def verify(lab):
    populate(lab)
    owner = signed_in(Browser, lab)
    today = day()
    ship(lab, owner)
    started = monotonic()
    data = report(owner, today, day())
    elapsed = monotonic() - started
    plan = json.loads(lab.sql("""EXPLAIN (ANALYZE, TIMING OFF, FORMAT JSON)
        SELECT * FROM brickvault.financial_opening_inventory ORDER BY code,item_number,listing,position_id""",
        lab.database, "bv_api"))[0]
    print(f"Report {elapsed:.2f}s. Opening inventory query {plan['Execution Time']:.1f}ms.", flush=True)
    rows = data["openingInventory"]
    require(len(rows) == len({p["positionId"] for p in rows}) == 2000)
    for units, cost, count in (("originalQuantity", "originalItemCost", 31920),
                               ("openQuantity", "remainingItemCost", 31918),
                               ("shippedQuantity", "shippedItemCost", 2)):
        require(sum(r[units] for r in rows) == count)
        require(sum(Decimal(r[cost]) for r in rows) == Decimal("0.001") * count)
    require(sum(r["customerQuantity"] for r in rows) == 118)
    bins = download(owner, "positions")
    require(len(bins) == 2000 and {p["position_id"] for p in bins} == {p["positionId"] for p in rows})
    require(sum(Decimal(p["known_item_basis_minor"]) for p in bins) == Decimal("3191.8"))
    require(sum(int(p["buyer_reserved_in_bins"]) for p in bins) == 118)
    order, = data["orderTotals"]
    require(order["orderId"] == "80041" and Decimal(order["knownCostOfGoods"]) == Decimal("-0.002"))
    with patch.dict("os.environ", BV_OPENING_VOLUME="1"):
        run_workbench_tests(lab, "opening-financials")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="bv-m8-volume-valuation-") as root:
        with isolated_instance(Path(root), "volume", local_port(probe_listener)) as instance:
            verify(instance)
    print("All 2,000 positions reconciled to exact costs and verified through Workbench search and paging.")
