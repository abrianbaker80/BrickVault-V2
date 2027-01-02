"""Exercise finished handoff and dated purchase reallocations in a fictional simulator lab."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from inventory_simulator import running_simulator
from order_simulator import SimulatedOrders
from publication_simulator import PublicationStore
from recovery import row_signatures
from verify_finished_comparison import ITEM, LOT, make_id
from verify_finished_ownership import no_writes
from verify_finished_parcels import (
    CURRENT, DEMAND, FIRST, HEADERS as PARCEL_HEADERS, PARCEL, SECOND, TOTE, TRACKING,
    check_parcel, check_postage_document, check_slip, find_parcel, listing, make_slip, mixed_listing, no_recognized_shipping,
    only_paid_purchase, pack, postage_command, send_postage, source, submit,
)
from verify_finished_picks import custody_route, finished_command, ordinary_pick, receipt_lot, request, save
from verify_finished_reservations import order_read
from verify_focused import isolated_instance
from verify_fulfillment_custody import after_admission_busy
from verify_fulfillment_shipping import assert_drive_thru_wire, fetch_document
from verify_lot_ownership import signed_in
from verify_order_discovery import scan
from verify_order_revisions import collect
from verify_publication import operator, simulator, writes


LEGACY_HEADERS = {**PARCEL_HEADERS, "X-BrickVault-Handoff-Labels": "1",
               "X-BrickVault-Invoice-Components": "1", "X-BrickVault-Invoice-Allocation": "1",
               "X-BrickVault-Fulfillment-Stock": "1"}
HEADERS = {**LEGACY_HEADERS, "X-BrickVault-Finished-Handoff": "1"}
CUSTODY = custody_route(FIRST)
MOVEMENT_TABLES = ("finished_shipments", "fulfillment_events", "fulfillment_movements",
                   "fulfillment_handoff_shipping", "fulfillment_dispatch_steps", "fulfillment_postage",
                   "fulfillment_shipping_documents")


MANIFEST_HEADERS = {**HEADERS, "X-BrickVault-Finished-Manifest": "1"}


def _custody(owner, headers=HEADERS):
    return owner.call(CUSTODY, headers=headers)


def _report(owner, begin):
    through = datetime.now(timezone.utc).date()
    return owner.call(f"financials?from={begin}&through={through}",
                      headers={**HEADERS, "X-BrickVault-Finished-Returns": "1"})


def _totals(report, currency="USD"):
    row, = [r for r in report["orderTotals"] if r["orderId"] == str(FIRST) and r["currency"] == currency]
    return row


def _allocations(report, evidence, kind, *, currency="USD", adjustments=False):
    rows = [row for row in report["facts"] if row.get("orderId") == str(FIRST) and row["currency"] == currency
            and row["evidenceId"] == evidence and row["kind"] == kind and row["basis"] == "allocated"
            and (row["dateBasis"] == "invoice-adjustment") == adjustments]
    if not adjustments:
        assert len({row["purchaseId"] for row in rows}) == len(rows), rows
    amounts = {}
    for row in rows:
        purchase = row["purchaseId"]
        amounts[purchase] = amounts.get(purchase, Decimal(0)) + Decimal(row["amount"])
    return amounts


def _orders(bound_at, native_lot):
    orders = SimulatedOrders()
    ordered_at = max(datetime.now(timezone.utc), bound_at + timedelta(microseconds=1))
    order_read(orders, FIRST, ordered_at, 1, receipt_lot=native_lot)
    order_read(orders, SECOND, ordered_at + timedelta(microseconds=1), 1)
    header, items = orders.documents[FIRST]
    subtotal = "39.0000" if native_lot else "19.5000"
    header["data"]["cost"].update(subtotal=subtotal, grand_total="33.0000" if native_lot else subtotal,
                                  coupon="6.0000" if native_lot else "0.0000", shipping="0.0000")
    orders.set_documents(FIRST, header, items)
    return orders


def _no_live_reservation(owner, draft, begin):
    position = draft["positionId"]
    assert not any(row.get("reserved") or row.get("pickId") or row.get("packId")
                   for row in _custody(owner).get("finished", []) if row["positionId"] == position)
    lines = owner.call(DEMAND, headers=HEADERS)["lines"]
    assert all(row["backedQuantity"] == 0 for row in lines if row["inventoryId"] == str(LOT)), lines
    waiting = owner.call(f"marketplace/orders/{SECOND}/customer-demand", headers=HEADERS)["lines"]
    other, = [row for row in waiting if row["inventoryId"] == str(LOT)]
    assert other["quantity"] == 1 and other["backedQuantity"] == 0, other
    saved = owner.call(f"inventory/positions?positionId={position}", headers=HEADERS)
    assert saved["matchingUnits"] == 0, saved
    estimated = _report(owner, begin)
    assert not any(row["positionId"] == position for row in estimated.get("finishedInventory") or []), estimated
    assert owner.call(f"locations/{draft['locationId']}/capacity", headers=HEADERS)["bin"]["physicalQuantity"] == 0


def _invoice(owner, purchase_id, day, kind):
    purchase, = [row for row in owner.call(CURRENT, headers=HEADERS)["purchases"] if row["id"] == purchase_id]
    command = dict(commandId=make_id(), expectedRevision=purchase["revision"], purchaseId=purchase_id,
                   componentKind=kind, amountMinor=100, currency="USD", amountScaleVersion=1,
                   source="Fictional supplier " + kind + " after handoff", effectiveDate=day)
    route = "receiving/invoice-components"
    saved = owner.call(route, "POST", command, headers=HEADERS, expected=(200, 201))
    assert owner.call(route, "POST", command, headers=HEADERS) == saved
    owner.call(route, "POST", dict(command, amountMinor=101), headers=HEADERS, expected=409)
    return day


def _historical_handoff(instance, days_ago):
    # Give the real fictional movements prior report dates, as in the supplier-date lab.
    instance.sql(f"""
        UPDATE brickvault.audit SET occurred_at=occurred_at-interval '{days_ago + 1} days'
            WHERE command_id IN (SELECT command_id FROM brickvault.deliveries);
        UPDATE brickvault.fulfillment_events SET recorded_at=recorded_at-interval '{days_ago} days';
    """, role="bv_migrator")
    return datetime.now(timezone.utc).date() - timedelta(days=days_ago)


def _adjust_allocations(instance, owner, purchases, native_purchase, pack_id, order_revision, handoff_id):
    begin = _historical_handoff(instance, 2)
    yesterday = begin + timedelta(days=1)
    today = begin + timedelta(days=2)

    def period(day):
        return owner.call(f"financials?from={day}&through={day}", headers=HEADERS)

    frame, roof = (next(row["purchaseId"] for row in purchases if row["purchaseReference"] == ref)
                   for ref in ("PARCEL-FRAME", "PARCEL-ROOF"))
    fee = dict(commandId=make_id(), orderId=str(FIRST), expectedRevision=order_revision, kind="payment-fee",
               currency="USD", amount=6, effectiveDate=begin.isoformat(),
               externalReference="FICTIONAL-TRAIN-FEE", evidence="Fictional reconciled payment statement")
    owner.call("financials/settlement", "POST", fee, headers=HEADERS, expected=(200, 201))
    original = _report(owner, begin)
    original_merchandise = {frame: Decimal("13"), roof: Decimal("6.50")}
    original_fee = {frame: Decimal("-2"), roof: Decimal("-1"), native_purchase: Decimal("-3")}
    assert _allocations(original, pack_id, "merchandise") == original_merchandise, original["facts"]
    assert _allocations(original, fee["commandId"], "payment-fee") == original_fee, original["facts"]
    assert not _allocations(original, pack_id, "merchandise", adjustments=True)
    assert not _allocations(original, fee["commandId"], "payment-fee", adjustments=True)
    frozen = row_signatures(instance, instance.database, (*MOVEMENT_TABLES, "project_consumption_inputs",
                                                       "financial_settlement_entries"))
    assert _allocations(original, handoff_id, "discount") == original_fee
    assert Decimal(_totals(original)["knownDiscount"]) == -6
    old_period = period(begin)
    invoice_day = _invoice(owner, roof, yesterday.isoformat(), "freight")
    revised = _report(owner, begin)
    repeated = _report(owner, begin)
    assert repeated["facts"] == revised["facts"] and repeated["orderTotals"] == revised["orderTotals"]
    assert _allocations(revised, pack_id, "merchandise") == original_merchandise, revised["facts"]
    assert _allocations(revised, fee["commandId"], "payment-fee") == original_fee, revised["facts"]
    merchandise_delta = _allocations(revised, pack_id, "merchandise", adjustments=True)
    fee_delta = _allocations(revised, fee["commandId"], "payment-fee", adjustments=True)
    assert merchandise_delta == {frame: Decimal("-3.25"), roof: Decimal("3.25")}, revised["facts"]
    assert fee_delta == {frame: Decimal("0.50"), roof: Decimal("-0.50")}, revised["facts"]
    adjustments = [r for r in revised["facts"] if r["dateBasis"] == "invoice-adjustment"
                   and r["evidenceId"] in (pack_id, fee["commandId"]) and r["basis"] == "allocated"]
    assert len(adjustments) == 4 and all(r["occurredAt"][:10] == invoice_day for r in adjustments), adjustments
    assert all(original_merchandise[p] + merchandise_delta[p] == Decimal("9.75") for p in (frame, roof))
    assert all(original_fee[p] + fee_delta[p] == Decimal("-1.50") for p in (frame, roof))
    assert Decimal(_totals(revised)["knownMerchandise"]) == Decimal(_totals(original)["knownMerchandise"]) == 39
    assert Decimal(_totals(revised)["knownFees"]) == Decimal(_totals(original)["knownFees"]) == -6
    assert _totals(revised)["shippedQuantity"] == 2
    by_purchase = {row["purchaseId"]: row for row in revised["purchaseTotals"] if row["currency"] == "USD"}
    for purchase_id, merchandise, fee_total in ((frame, "9.75", "-1.50"), (roof, "9.75", "-1.50"),
                                                (native_purchase, "19.50", "-3.00")):
        total = by_purchase[purchase_id]
        assert (Decimal(total["knownMerchandise"]), Decimal(total["knownFees"])) == (
            Decimal(merchandise), Decimal(fee_total)), total
    assert _allocations(revised, handoff_id, "discount", adjustments=True) == fee_delta
    change = period(yesterday)
    assert _allocations(change, pack_id, "merchandise", adjustments=True) == merchandise_delta
    assert _allocations(change, fee["commandId"], "payment-fee", adjustments=True) == fee_delta
    assert _allocations(change, handoff_id, "discount", adjustments=True) == fee_delta
    assert _totals(change)["shippedQuantity"] == 0 and _totals(change)["knownMerchandise"] is None
    assert _totals(change)["knownFees"] is None and Decimal(_totals(change)["knownCostOfGoods"]) == -1
    _invoice(owner, roof, today.isoformat(), "discount")
    credit = period(today)
    assert _allocations(credit, pack_id, "merchandise", adjustments=True) == {p: -n for p, n in merchandise_delta.items()}
    for event, kind in ((fee["commandId"], "payment-fee"), (handoff_id, "discount")):
        assert _allocations(credit, event, kind, adjustments=True) == {p: -n for p, n in fee_delta.items()}
    for day, prior in ((begin, old_period), (yesterday, change)):
        reread = period(day)
        assert _totals(reread) == _totals(prior)
        assert [r for r in reread["facts"] if r.get("orderId") == str(FIRST)] == [
            r for r in prior["facts"] if r.get("orderId") == str(FIRST)]
    assert row_signatures(instance, instance.database, tuple(frozen)) == frozen


def _out_of_order_invoices(instance, owner, purchases, native_purchase, pack_id, order_revision):
    # Receipt dates precede handoff. Effective dates say A came first, but
    # the operator recorded B, then the fee, and only afterward received A.
    handoff_day = _historical_handoff(instance, 4)
    frame_day = handoff_day + timedelta(days=1)
    roof_day = handoff_day + timedelta(days=2)
    fee_day = handoff_day + timedelta(days=4)
    frame, roof = (next(row["purchaseId"] for row in purchases if row["purchaseReference"] == ref)
                   for ref in ("PARCEL-FRAME", "PARCEL-ROOF"))
    _invoice(owner, roof, roof_day.isoformat(), "freight")
    fee = dict(commandId=make_id(), orderId=str(FIRST), expectedRevision=order_revision, kind="payment-fee",
               currency="USD", amount=6, effectiveDate=fee_day.isoformat(),
               externalReference="FICTIONAL-LATER-FEE", evidence="Payment fee recorded after the first freight invoice")
    owner.call("financials/settlement", "POST", fee, headers=HEADERS, expected=(200, 201))
    original = _report(owner, handoff_day)
    sale = {frame: Decimal("13"), roof: Decimal("6.50")}
    posted_fee = {frame: Decimal("-1.50"), roof: Decimal("-1.50"), native_purchase: Decimal("-3.00")}
    assert _allocations(original, pack_id, "merchandise") == sale, original["facts"]
    assert _allocations(original, pack_id, "merchandise", adjustments=True) == {
        frame: Decimal("-3.25"), roof: Decimal("3.25")}, original["facts"]
    assert _allocations(original, fee["commandId"], "payment-fee") == posted_fee, original["facts"]
    assert not _allocations(original, fee["commandId"], "payment-fee", adjustments=True)
    roof_adjustments = [row for row in original["facts"] if row["evidenceId"] == pack_id and
                        row["kind"] == "merchandise" and row["dateBasis"] == "invoice-adjustment"]
    frozen = row_signatures(instance, instance.database, (*MOVEMENT_TABLES, "financial_settlement_entries"))
    _invoice(owner, frame, frame_day.isoformat(), "freight")
    revised = _report(owner, handoff_day)
    assert _allocations(revised, pack_id, "merchandise") == sale, revised["facts"]
    assert all(row in revised["facts"] for row in roof_adjustments), revised["facts"]
    assert _allocations(revised, fee["commandId"], "payment-fee") == posted_fee, revised["facts"]
    assert _allocations(revised, pack_id, "merchandise", adjustments=True) == {
        frame: Decimal("-1.30"), roof: Decimal("1.30")}, revised["facts"]
    assert _allocations(revised, fee["commandId"], "payment-fee", adjustments=True) == {
        frame: Decimal("-0.30"), roof: Decimal("0.30")}, revised["facts"]
    by_purchase = {row["purchaseId"]: row for row in revised["purchaseTotals"] if row["currency"] == "USD"}
    for purchase, merchandise, payment in ((frame, "11.70", "-1.80"), (roof, "7.80", "-1.20"),
                                           (native_purchase, "19.50", "-3.00")):
        total = by_purchase[purchase]
        assert (Decimal(total["knownMerchandise"]), Decimal(total["knownFees"])) == (
            Decimal(merchandise), Decimal(payment)), total
    totals = _totals(revised)
    assert Decimal(totals["knownMerchandise"]) == 39 and Decimal(totals["knownFees"]) == -6, totals
    assert totals["shippedQuantity"] == 2, totals
    assert _report(owner, handoff_day)["facts"] == revised["facts"]
    assert row_signatures(instance, instance.database, tuple(frozen)) == frozen


def _check_unknown_basis(owner, finance, pack_id):
    total = _totals(finance)
    assert Decimal(total["knownCostOfGoods"]) == -2, total
    assert (total["shippedQuantity"], total["knownBasisQuantity"]) == (1, 0), total
    assert "cost-basis" in total["missing"], total
    frame, = [row for row in owner.call(CURRENT, headers=HEADERS)["purchases"] if row["reference"] == "PARCEL-FRAME"]
    assert _allocations(finance, pack_id, "cost-of-goods") == {frame["id"]: Decimal("-2")}, finance["facts"]
    unallocated, = [row for row in finance["facts"] if row["evidenceId"] == pack_id and
                    row["kind"] == "merchandise" and row["basis"] == "unallocated"]
    assert Decimal(unallocated["amount"]) == Decimal("19.50"), unallocated
    assert "unknown-cost" in unallocated["evidence"], unallocated


def _check_cross_currency_basis(owner, finance, pack_id):
    usd, cad = (_totals(finance, currency) for currency in ("USD", "CAD"))
    assert (Decimal(usd["knownCostOfGoods"]), Decimal(cad["knownCostOfGoods"])) == (-2, -1), (usd, cad)
    assert (usd["shippedQuantity"], cad["shippedQuantity"]) == (1, 0), (usd, cad)
    assert (usd["knownBasisQuantity"], cad["knownBasisQuantity"]) == (0, 0), (usd, cad)
    assert all("cross-currency" in row["missing"] for row in (usd, cad)), (usd, cad)
    assert Decimal(usd["knownMerchandise"]) == Decimal("19.50") and cad["knownMerchandise"] is None, (usd, cad)

    purchases = {row["reference"]: row["id"] for row in owner.call(CURRENT, headers=HEADERS)["purchases"]}
    assert _allocations(finance, pack_id, "cost-of-goods", currency="USD") == {
        purchases["PARCEL-FRAME"]: Decimal("-2")}, finance["facts"]
    assert _allocations(finance, pack_id, "cost-of-goods", currency="CAD") == {
        purchases["PARCEL-ROOF"]: Decimal("-1")}, finance["facts"]
    merchandise = [row for row in finance["facts"] if row["evidenceId"] == pack_id and row["kind"] == "merchandise"]
    assert not any(row.get("purchaseId") or row["basis"] == "allocated" for row in merchandise), merchandise
    unallocated, = [row for row in merchandise if row["basis"] == "unallocated"]
    assert unallocated["currency"] == "USD" and Decimal(unallocated["amount"]) == Decimal("19.50"), unallocated
    assert "different-currencies" in unallocated["evidence"], unallocated


def _verify_finished_dispatch(instance, owner, store, simulator_port, orders, draft, begin, before_readback=None):
    store.set_shipping_documents(*orders.documents[FIRST])
    before = _totals(_report(owner, begin))
    manifest = _custody(owner, MANIFEST_HEADERS)["parcels"]
    operator(instance, "configure-publication", "--simulator-port", str(simulator_port))
    try:
        deadline = monotonic() + 65
        while True:
            steps = owner.call(f"fulfillment/orders/{FIRST}/dispatch", headers=HEADERS)["steps"]
            if len(steps) == 3 and all(row["state"] == "confirmed" for row in steps):
                break
            if monotonic() >= deadline:
                raise AssertionError([(row["kind"], row["state"], row["reason"]) for row in steps])
            sleep(0.3)

        assert_drive_thru_wire(store, FIRST, TRACKING)
        if before_readback:
            # Receipt must not invalidate the exact witnessed status send.
            before_readback()
            from verify_finished_returns import HEADERS as return_headers
            before = _totals(_report(owner, begin))
            manifest = _custody(owner, return_headers)["parcels"]
        # The collector requires a new, matching revision for the header and
        # items. Leave all order fields exactly as the simulated store saved them.
        with store.lock:
            meta, items = store.shipping_documents[FIRST]
            meta["simulator_revision"] = items["meta"]["simulator_revision"] = 2
        for expected in ("accepted", "unchanged"):
            observed = after_admission_busy(
                lambda key: collect(instance, simulator_port, key, order_id=FIRST),
                lambda result: (result["status"], result["reason"]) == ("deferred", "admission-busy"),
            )
            assert (observed["status"], observed["revision"]) == (expected, 2), observed
        status_id, = [s["id"] for s in steps if s["kind"] == "status"]
        deadline = monotonic() + 65
        while True:
            current = owner.call(f"fulfillment/orders/{FIRST}/dispatch", headers=HEADERS)
            if any(event["stepId"] == status_id and event["state"] == "confirmed" and
                   event["evidenceOrderRevision"] == 2 for event in current["events"]):
                break
            if monotonic() >= deadline:
                raise AssertionError("Missing dispatch confirmation against the shipped revision.")
            sleep(0.3)
        assert {s["id"] for s in current["steps"]} == {s["id"] for s in steps}
        assert all(s["state"] == "confirmed" for s in current["steps"])
        order = owner.call(f"fulfillment/orders/{FIRST}", headers=HEADERS)["order"]
        assert (order["providerStatus"], order["nextAction"]) == ("SHIPPED", "closed"), order
        if not before_readback:
            _no_live_reservation(owner, draft, begin)
        assert _totals(_report(owner, begin)) == before
        assert _custody(owner, return_headers if before_readback else MANIFEST_HEADERS)["parcels"] == manifest
    finally:
        operator(instance, "disable-publication")
    prefix = f"/api/store/v1/orders/{FIRST}"
    assert [path for _, path, _ in writes(store)] == [prefix, prefix + "/status", prefix + "/drive_thru"]


def _exercise(instance, owner, store, simulator_port, *, mixed, unknown_roof=False, out_of_order=False, roof_currency="USD"):
    if unknown_roof or roof_currency != "USD":
        draft, bound_at, purchases = mixed_listing(instance, owner, store, simulator_port,
                                                   unknown_roof=unknown_roof, roof_currency=roof_currency)
    else:
        draft, bound_at, purchases = listing(instance, owner, store, simulator_port, mixed)
    native_lot = LOT + 1 if mixed else None
    native_position = receipt_lot(instance, owner, store, simulator_port, draft, native_lot, "RECEIPT-PARCEL") if mixed else None
    orders = _orders(bound_at, native_lot)
    with running_simulator(orders) as order_port:
        assert scan(instance, order_port, make_id())["status"] == "complete"
        for buyer in (FIRST, SECOND):
            assert collect(instance, order_port, order_id=buyer)["status"] == "accepted"

        parcel = make_id()
        native_purchase = None
        if native_position:
            native, = [row for row in _custody(owner)["sources"] if row["positionId"] == native_position]
            native_purchase = native["purchaseId"]
            picking = ordinary_pick(owner, FIRST, native_position, TOTE)
            picked = submit(owner, picking)
            scans = {key: picking[key] for key in ("inventoryId", "positionId", "itemNumber", "colorId",
                                                    "condition", "quantity", "toteCode")}
            submit(owner, request(_custody(owner), "pack", pickId=picked["entityId"], parcelId=parcel,
                                  parcelLabel=PARCEL, **scans))
        page, row = source(owner)
        submit(owner, finished_command(page, row, "finished-pick"))
        packed = submit(owner, pack(owner, parcel))
        quantity = 2 if mixed else 1
        _, row = check_parcel(owner, parcel, version=packed["revision"], quantity=quantity, pack_id=packed["entityId"])
        slip_path, slip = make_slip(owner, parcel)
        check_slip(slip, receipt_inventory=native_lot)
        postage = postage_command(owner, parcel, row)
        paid = send_postage(owner, postage)
        document = check_postage_document(owner, postage, paid, postage["commandId"])
        paid_once = only_paid_purchase(instance, parcel)
        assert len(paid_once.splitlines()) == 1
        no_recognized_shipping(owner)
        assert not find_parcel(_custody(owner, LEGACY_HEADERS), parcel)["handoffLabels"]
        page = _custody(owner)
        ready = find_parcel(page, parcel)
        label, = ready["handoffLabels"]
        assert label == {key: document[key] for key in ("carrier", "service", "trackingNumber", "purchaseReference")} | {
            "documentId": document["id"]}
        body = request(page, "handoff", parcelId=parcel, parcelLabel=PARCEL, toteCode=TOTE,
                       postageDocumentId=document["id"], expectedPackVersion=ready["packVersion"],
                       reason="Fictional carrier collection", evidence="Witnessed the sealed parcel leave the station")
        baseline = row_signatures(instance, instance.database, ("commands", "audit", *MOVEMENT_TABLES))
        save(owner, FIRST, body, headers=LEGACY_HEADERS, expected=(409, 426))
        for change in ({"postageDocumentId": None}, {"postageDocumentId": make_id()},
                       {"expectedPackVersion": ready["packVersion"] - 1}):
            save(owner, FIRST, dict(body, **change), headers=HEADERS, expected=409)
        assert row_signatures(instance, instance.database, tuple(baseline)) == baseline
        begin = datetime.now(timezone.utc).date()
        handed = save(owner, FIRST, body, headers=HEADERS)
        handoff_id = handed["entityId"]
        after = row_signatures(instance, instance.database, tuple(baseline))
        assert save(owner, FIRST, body, headers=HEADERS) == handed
        save(owner, FIRST, dict(body, evidence="Changed replay"), headers=HEADERS, expected=409)
        assert row_signatures(instance, instance.database, tuple(after)) == after
        shipment, = [json.loads(line) for line in instance.sql(
            "SELECT to_jsonb(s)::text FROM brickvault.finished_shipments s").splitlines()]
        assert shipment["pack_id"] == packed["entityId"], shipment
        parcel_state = find_parcel(_custody(owner), parcel)
        assert parcel_state["handoffEventId"] == handoff_id and not parcel_state["handoffLabels"], parcel_state
        assert "shippedBuilds" not in parcel_state
        witnessed = _custody(owner, MANIFEST_HEADERS)
        build, = find_parcel(witnessed, parcel)["shippedBuilds"]
        assert (build["packId"], build["positionId"], build["handoffId"], build["inventoryId"]) == (
            packed["entityId"], draft["positionId"], handoff_id, str(LOT)), build
        assert (build["itemNumber"], build["condition"], build["trackingNumber"]) == (ITEM, "U", TRACKING), build
        assert "Box included" in build["variantDetails"] and "No instructions" in build["variantDetails"], build
        handoff, = [event for event in witnessed["events"] if event["id"] == handoff_id]
        assert (build["orderRevision"], build["handedAt"]) == (page["orderRevision"], handoff["recordedAt"]), build
        assert only_paid_purchase(instance, parcel) == paid_once
        printed, _ = fetch_document(owner, slip_path)
        assert printed == slip
        assert instance.sql(f"""
            SELECT document_id FROM brickvault.fulfillment_handoff_shipping
            WHERE order_id={FIRST} AND parcel_id='{parcel}'
        """).strip() == document["id"]
        actual_lines = instance.sql(f"""
            SELECT inventory_id,quantity FROM brickvault.dispatch_shipped_lines WHERE event_id='{handoff_id}'
            ORDER BY inventory_id
        """).splitlines()
        assert actual_lines == [f"{lot}|1" for lot in (LOT, native_lot) if lot is not None], actual_lines
        assert instance.sql(f"""
            SELECT tracking_number,order_complete FROM brickvault.fulfillment_dispatch_targets WHERE order_id={FIRST}
        """).strip() == f"{TRACKING}|t"
        steps = instance.sql(f"""
            SELECT kind FROM brickvault.fulfillment_dispatch_steps WHERE handoff_id='{handoff_id}' ORDER BY kind
        """).splitlines()
        assert steps == ["drive-thru", "status", "tracking"], steps

        _no_live_reservation(owner, draft, begin)
        assert collect(instance, order_port, order_id=FIRST)["status"] == "unchanged"
        assert collect(instance, order_port, order_id=SECOND)["status"] == "unchanged"
        _no_live_reservation(owner, draft, begin)
        finance = _report(owner, begin)
        totals = _totals(finance)
        assert Decimal(totals["knownMerchandise"]) == Decimal("19.50") * quantity, totals
        assert Decimal(totals["knownPostage"]) == Decimal("-4.875") and totals["shippedQuantity"] == quantity, totals
        assert _allocations(finance, packed["entityId"], "merchandise") == {
            p["purchaseId"]: Decimal(p["share"]) for p in purchases}, finance["facts"]
        assert row_signatures(instance, instance.database, MOVEMENT_TABLES) == {
            table: after[table] for table in MOVEMENT_TABLES}
        if unknown_roof:
            _check_unknown_basis(owner, finance, packed["entityId"])
        if roof_currency != "USD":
            _check_cross_currency_basis(owner, finance, packed["entityId"])
        if out_of_order:
            _out_of_order_invoices(instance, owner, purchases, native_purchase, packed["entityId"], page["orderRevision"])
        elif mixed:
            _adjust_allocations(instance, owner, purchases, native_purchase, packed["entityId"], page["orderRevision"], handoff_id)
        assert orders.requests and all(method == "GET" and peer == "127.0.0.1" for method, _, peer in orders.requests)
    no_writes(store)
    def receive():
        from verify_finished_returns import check_customer_return
        before_return = writes(store)
        check_customer_return(instance, owner, draft, parcel, begin, store, simulator_port,
                              mixed=mixed, out_of_order=out_of_order,
                              unknown_roof=unknown_roof, roof_currency=roof_currency)
        assert writes(store) == before_return

    if not mixed and not unknown_roof:
        _verify_finished_dispatch(instance, owner, store, simulator_port, orders, draft, begin,
                                  before_readback=receive if roof_currency != "USD" else None)
    if roof_currency == "USD":
        receive()


def qualify_finished_shipments(lab, port, browser):
    cases = (
        ("finished-shipment", dict(mixed=False)),
        ("finished-shipment-mixed", dict(mixed=True)),
        ("finished-shipment-unknown-basis", dict(mixed=False, unknown_roof=True)),
        ("finished-shipment-out-of-order", dict(mixed=True, out_of_order=True)),
        ("finished-shipment-cross-currency", dict(mixed=False, roof_currency="CAD")),
    )
    for label, options in cases:
        store = PublicationStore()
        with simulator(store) as simulator_port, isolated_instance(lab, label, port) as instance:
            _exercise(instance, signed_in(browser, instance), store, simulator_port, **options)
    print("Verified finished handoff, preserved shipment evidence and dated purchase allocation adjustments.")


if __name__ == "__main__":
    from instance import probe_listener
    from verify import Browser
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "migration"))
    from rehearsal import local_port

    with TemporaryDirectory(prefix="bv-finished-shipments-") as root:
        qualify_finished_shipments(Path(root), local_port(probe_listener), Browser)
