"""Reconcile opening handoffs to Profitability and order CSVs from the installed API in fictional labs."""

from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from verify_opening_handoff import (Browser, ORDER, SHIPPING, command, fresh, handoff, inspection,
                                    isolated_instance, local_port, parcel, prepare_parcel, probe_listener,
                                    require, sale, setup, signed_in, start, stop, submit)
from verify_opening_picks import check_position_export
from verify_financial_reports import SETTLEMENT, day, report
from verify_management_exports import download, verify_order_export


REFUNDS = "fulfillment/refund-reviews"


def orders(owner, start_date, end_date):
    return download(owner, "orders", **{"from": start_date, "through": end_date})


def check_valuation(report, units):
    positions = report["openingInventory"]
    require(not report["inventory"] and not report["estimates"] and not report["invoiceCandidates"])
    require(not report["purchaseTotals"] and not report["batchTotals"])
    require(len(positions) == 2 and len({p["positionId"] for p in positions}) == 2)
    for p, quantity, sent, held in zip(positions, (3, 1), (max(0, units-1), min(1, units)), (1, 0)):
        require((p["inventoryId"], p["itemNumber"], p["condition"], p["colorId"]) == ("999", "Fiction-1", "U", 2))
        require((p["originalQuantity"], p["openQuantity"], p["shippedQuantity"]) == (quantity, quantity-sent, sent))
        require(p["binQuantity"] == held)
        require((p["buildQuantity"], p["customerQuantity"], p["unclaimedQuantity"]) == (held, quantity-sent-held, 0))
        require(p["currency"] == "USD" and p["unitCost"] == "0.001")
        for field, count in (("originalItemCost", quantity), ("remainingItemCost", quantity-sent),
                             ("shippedItemCost", sent)):
            require(isinstance(p[field], str) and Decimal(p[field]) == Decimal("0.001") * count)


def check_statement(owner, since, units, contribution, missing):
    data = report(owner, since, day())
    check_valuation(data, units)
    verify_order_export(owner, since, day(), data)
    context, = data["orders"]
    require(context["orderId"] == "501" and context["handedOff"])
    total, = data["totals"]
    require(total["currency"] == "USD" and Decimal(total["knownContribution"]) == contribution)
    require(total["incompleteOrderCount"] == int(bool(missing)))
    # No part of this sale came from a V2 purchase. Reconcile the unmatched
    # amounts without adding any original order-level charge twice.
    direct = [f for f in data["facts"] if f["kind"] in ("merchandise", "cost-of-goods")]
    require(len(direct) == 2 * units and all(f["basis"] == "realized" and f["slots"] for f in direct))
    for fact in direct:
        require(fact["purchaseId"] is None and fact["deliveryId"] is None and fact["offerId"] is None)
        require(fact["positionId"] in {p["positionId"] for p in data["openingInventory"]})
        if fact["kind"] == "cost-of-goods":
            require(fact["amountPrecision"] == "opening-declaration")
    require(not any(f["basis"] == "allocated" for f in data["facts"]))
    unmatched = direct + [f for f in data["facts"] if f["basis"] == "unallocated"]
    require(sum(Decimal(f["amount"]) for f in unmatched) == contribution)


def check_order(owner, since, *, units, complete_terms, fees=False, reviewed=False):
    # The download helper independently reconciles all amount and missing-count controls.
    row, = orders(owner, since, day())
    require((row["order_id"], row["currency"]) == ("501", "USD"))
    partial = units == 2
    missing = set()
    if partial or not complete_terms:
        missing.add("order-terms")
    if not partial and not complete_terms:
        missing.add("order-gross-reconciliation")
    if not fees:
        missing.update(("marketplace-fee", "payment-fee"))
    if not reviewed:
        missing.add("refund-review")
    require(sorted(row["missing_evidence"].split("|") if row["missing_evidence"] else []) == sorted(missing))

    # Two bins share the first parcel. Postage is per handoff, cost and sales per unit.
    merchandise = 4 * units
    cost = Decimal("-0.001") * units
    postage = Decimal("-4.875") * (1 if partial else 2)
    fee = Decimal("-1.28") if fees else None
    contribution = merchandise + cost + postage + (fee or 0)
    expected = dict(shipped_units=units, known_basis_units=units, returned_units=0,
                    known_merchandise=merchandise, known_seller_revenue=merchandise,
                    known_cost_of_goods=cost, known_postage=postage, known_fees=fee,
                    known_discount=0 if not partial and complete_terms else None,
                    known_refund=0 if reviewed else None, known_pass_through=None,
                    known_contribution=contribution, realized_profit=None if missing else contribution)
    for field, amount in expected.items():
        require(row[field] == "" if amount is None else Decimal(row[field]) == amount)
    check_statement(owner, since, units, contribution, missing)


def prepare(owner, path, pick):
    first = submit(owner, pick)
    other = owner.call(path)["sources"][1]
    require(other["binCode"] != pick["binCode"])
    another = fresh(pick, expectedVersion=1, quantity=1, claimId=other["claimId"],
                    positionId=other["positionId"], binCode=other["binCode"])
    second = submit(owner, another)
    a = parcel(owner, fresh(command(pick, first), expectedVersion=2))["entityId"]
    parcel(owner, fresh(command(another, second), parcelId=a, expectedVersion=3))
    b = parcel(owner, fresh(command(pick, first, label="BOX-B"), expectedVersion=4))["entityId"]
    for box in (a, b):
        prepare_parcel(owner, 501, box)
    return a, b


def record_fees(owner):
    receipts = []
    for kind, amount in (("marketplace-fee", 1.03), ("payment-fee", 0.25)):
        cmd = dict(commandId=str(uuid4()), orderId="501", expectedRevision=1, kind=kind, currency="USD",
                   effectiveDate=day(), externalReference="FIN-" + kind, evidence="Fictional statement", amount=amount)
        stale = dict(cmd, expectedRevision=2)
        require(owner.call(SETTLEMENT, "POST", stale, expected=409)["code"] == "financial_order_changed")
        receipt = owner.call(SETTLEMENT, "POST", cmd)
        require(owner.call(SETTLEMENT, "POST", cmd) == receipt)
        require(owner.call(SETTLEMENT, "POST", fresh(cmd), expected=409)["code"] ==
                "financial_reference_already_recorded")
        receipts.append((cmd, receipt))
    return receipts


def verify(lab, *, complete_terms, workbench=None):
    owner, path, _, _, pick = setup(lab, split=True)
    sale(lab, complete_terms=complete_terms)
    since = day()
    a, b = prepare(owner, path, pick)
    # Only the build hold stays in a bin. Neither shipping nor cancelling the
    # two parcels can subtract those units again or restore them to the shelf.
    in_bins = {"A-01": (1, 0, 1), "A-02": (0, 0, 0)}
    check_position_export(owner, pick, in_bins)
    require(orders(owner, since, day()) == [])
    check_valuation(report(owner, since, day()), 0)

    first = inspection(owner.call(SHIPPING), a)
    sent = handoff(owner, first)
    require(handoff(owner, first) == sent)
    check_order(owner, since, units=2, complete_terms=complete_terms)
    check_position_export(owner, pick, in_bins)
    require(lab.sql("""SELECT count(DISTINCT position_id), sum(quantity), sum(cost_minor)=0.2
                       FROM brickvault.opening_handoff_lines""", lab.database, "bv_migrator") == "2|2|t")

    second = inspection(owner.call(SHIPPING), b)
    final = handoff(owner, second)
    check_order(owner, since, units=3, complete_terms=complete_terms)
    check_position_export(owner, pick, in_bins)
    receipts = record_fees(owner)
    check_order(owner, since, units=3, complete_terms=complete_terms, fees=True)
    refund = dict(commandId=str(uuid4()), orderId="501", expectedRevision=1, expectedSequence=0,
                  status="no-refund", evidence="Fictional settlement review", externalReference=None,
                  amount=None, currency=None)
    review = owner.call(REFUNDS, "POST", refund)
    check_order(owner, since, units=3, complete_terms=complete_terms, fees=True, reviewed=True)

    stop(lab)
    start(lab)
    owner = signed_in(Browser, lab)
    require(handoff(owner, first) == sent and handoff(owner, second) == final)
    for cmd, receipt in receipts:
        require(owner.call(SETTLEMENT, "POST", cmd) == receipt)
    require(owner.call(REFUNDS, "POST", refund) == review)
    check_order(owner, since, units=3, complete_terms=complete_terms, fees=True, reviewed=True)

    if workbench:
        workbench(lab, "opening-financials")

    # A later cancellation requires reconciliation. It does not reverse the handoffs or prove a refund.
    sale(lab, 2, status="CANCELLED", complete_terms=complete_terms)
    require(owner.call(ORDER)["order"]["nextAction"] == "opening-reconcile")
    check_order(owner, since, units=3, complete_terms=complete_terms, fees=True, reviewed=True)
    check_position_export(owner, pick, in_bins)
    before = date.fromisoformat(since) - timedelta(days=1)
    after = date.fromisoformat(day()) + timedelta(days=1)
    require(orders(owner, before, before) == [] and orders(owner, after, after) == [])
    for date_outside in (before, after):
        outside = report(owner, date_outside, date_outside)
        require(not outside["facts"] and not outside["orderTotals"] and not outside["totals"])
        check_valuation(outside, 3)
    require(lab.sql("""
        SELECT count(*), sum(quantity), sum(cost_minor)=0.3, count(DISTINCT handoff_id),
               (SELECT count(*) FROM brickvault.deliveries),
               (SELECT count(*) FROM brickvault.fulfillment_movements),
               (SELECT count(*) FROM brickvault.financial_settlement_entries),
               (SELECT count(*) FROM brickvault.fulfillment_refund_reviews)
        FROM brickvault.opening_handoff_lines
        """, lab.database, "bv_migrator") == "3|3|t|2|0|0|2|1")

    # Keep every arithmetic identity balanced, but pretend the handed pieces
    # are still in tote custody. The original handoff lines contradict this.
    lab.sql("""ALTER VIEW brickvault.financial_opening_inventory RENAME TO real_valuation;
               CREATE VIEW brickvault.financial_opening_inventory AS
               SELECT run_id,position_id,location_id,code,listing,item_number,color_id,condition_code,currency,
                      quantity,quantity AS on_hand,0 AS shipped,build_units,customer_units+shipped AS customer_units,
                      unclaimed_units,unit_cost,recorded_cost,recorded_cost AS on_hand_cost,0::numeric AS shipped_cost
               FROM brickvault.real_valuation;
               GRANT SELECT ON brickvault.financial_opening_inventory TO bv_api""", lab.database, "bv_migrator")
    for path in (f"financials?from={since}&through={day()}", f"financial-exports/positions?workspaceId={owner.lineage}"):
        require(owner.call(path, expected=409)["code"] == "opening_valuation_incomplete")


if __name__ == "__main__":
    for complete in (False, True):
        with TemporaryDirectory(prefix="bv-m8-opening-financials-") as root:
            with isolated_instance(Path(root), "opening-financials", local_port(probe_listener)) as instance:
                verify(instance, complete_terms=complete)
    print("Opening valuation and order CSVs verified with split handoffs, exact costs, settlement evidence and cancellation.")
