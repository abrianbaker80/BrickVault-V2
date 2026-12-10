"""Exercise supplier effective dates against a fictional, previously handed parcel."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

from verify_financial_reports import ORDER, dec, import_order, record_postage, report, seed_purchases
from verify_focused import isolated_instance
from verify_lot_ownership import signed_in
from verify_management_exports import verify_order_export
from verify_pooled_offers import CAPABILITIES, CURRENT


def qualify_dated_supplier_cost(lab, port, browser_type):
    with isolated_instance(lab, "dated-supplier-invoice", port) as instance:
        client = signed_in(browser_type, instance)
        (first, _), _, offer = seed_purchases(client)
        import_order(instance, client, offer)
        route = f"fulfillment/orders/{ORDER}/"
        def custody(action, **fields):
            current = client.call(route+"custody")
            return client.call(route+"custody/commands", "POST", {
                "commandId": str(uuid4()), "action": action, "expectedOrderRevision": current["orderRevision"],
                "expectedVersion": current["version"], **fields,
            })
        source = next(row for row in client.call(route+"custody")["sources"] if row["positionId"] == first[2])
        pick = {key: source[key] for key in ("positionId", "inventoryId", "binCode", "itemNumber", "colorId", "condition")}
        pick.update(quantity=2, toteCode="DATED-INVOICE")
        picked = custody("pick", **pick)["entityId"]
        parcel = str(uuid4())
        custody("pack", **pick, pickId=picked, parcelId=parcel, parcelLabel="DATED-PARCEL")
        record_postage(client, route, parcel)
        custody("handoff", parcelId=parcel, parcelLabel="DATED-PARCEL", toteCode="DATED-INVOICE",
                reason="Fictional carrier collection", evidence="Witnessed parcel leave the shelf")

        # Establish a historical calendar in this disposable database before entering the invoice.
        # The normal handoff above supplies the real movements, receipt slots and order revisions.
        instance.sql("""
            UPDATE brickvault.audit SET occurred_at=occurred_at-interval '3 days';
            UPDATE brickvault.fulfillment_events SET recorded_at=recorded_at-interval '2 days';
        """, role="bv_migrator")
        today = datetime.now(timezone.utc).date()
        shipped_day = (today-timedelta(days=2)).isoformat()
        invoice_day = (today-timedelta(days=1)).isoformat()
        old = report(client, shipped_day, shipped_day)
        headers = {**CAPABILITIES, "X-BrickVault-Invoice-Components":"1", "X-BrickVault-Invoice-Allocation":"1",
                   "X-BrickVault-Fulfillment-Stock":"1"}
        purchase = next(row for row in client.call(CURRENT,headers=headers)["purchases"] if row["id"]==first[0])
        entry = dict(commandId=str(uuid4()),expectedRevision=purchase["revision"],purchaseId=first[0],
                     componentKind="freight",amountMinor=1000,currency="USD",source="Fictional dated carrier invoice",
                     effectiveDate=invoice_day)
        path = "receiving/invoice-components"
        future = {**entry, "commandId":str(uuid4()), "effectiveDate":(today+timedelta(days=1)).isoformat()}
        assert client.call(path,"POST",future,expected=400)["code"]=="invalid_receiving"
        receipt = client.call(path,"POST",entry)
        assert client.call(path,"POST",entry)==receipt
        assert client.call(path,"POST",{**entry,"effectiveDate":shipped_day},expected=409)["code"]=="command_mismatch"
        saved = next(row for row in client.call(CURRENT,headers=headers)["purchases"] if row["id"]==first[0])
        line, = saved["invoice"]["components"]
        assert line["effectiveDate"]==invoice_day and line["recordedAt"][:10]==today.isoformat()
        assert saved["deliveries"]==purchase["deliveries"]
        reopened = report(client,shipped_day,shipped_day)
        assert reopened["orderTotals"]==old["orderTotals"] and reopened["facts"]==old["facts"]
        due = report(client,invoice_day,invoice_day)
        freight, = [fact for fact in due["facts"] if fact["kind"]=="supplier-freight"]
        cost, = [fact for fact in due["facts"] if fact["kind"]=="landed-cost-adjustment"]
        remaining = next(row for row in due["inventory"] if row["deliveryId"]==first[1])
        assert freight["dateBasis"]=="invoice-effective-date" and dec(freight["amount"])==Decimal("10")
        assert cost["dateBasis"]=="invoice-adjustment" and dec(cost["amount"])==Decimal("-5")
        assert dec(remaining["remainingLandedAdjustment"])==Decimal("5")
        verify_order_export(client,invoice_day,invoice_day,due)
        assert not any(fact["kind"]=="landed-cost-adjustment" for fact in report(client,today,today)["facts"])
        print("Backdated supplier invoice reconciled to its original shipment slots, UTC period and audit time.", flush=True)
