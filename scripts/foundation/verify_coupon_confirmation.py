"""Prove dated coupon recognition with the signed-in report and order CSV."""

from datetime import datetime,timedelta,timezone
from decimal import Decimal
from uuid import uuid4

from verify_financial_reports import (ORDER,SETTLEMENT,dec,import_order,place_order,record_postage,report,
                                      seed_purchases,usd_order)
from verify_focused import isolated_instance
from verify_lot_ownership import signed_in
from verify_management_exports import verify_order_export


def qualify_coupon_confirmation(lab,port,browser_type):
    with isolated_instance(lab,"dated-coupon-confirmation",port) as instance:
        client=signed_in(browser_type,instance)
        (first,second),_,offer=seed_purchases(client)
        orders=import_order(instance,client,offer,gross="101.74")
        route=f"fulfillment/orders/{ORDER}/"
        today=datetime.now(timezone.utc).date()
        first_day=(today-timedelta(days=3)).isoformat()
        second_day=(today-timedelta(days=2)).isoformat()
        effective=(today-timedelta(days=1)).isoformat()
        saved_day=today.isoformat()

        def custody(action,**fields):
            current=client.call(route+"custody")
            fields.update(commandId=str(uuid4()),action=action,expectedOrderRevision=current["orderRevision"],
                          expectedVersion=current["version"])
            return client.call(route+"custody/commands","POST",fields)

        def ship(number,quantities):
            sources=client.call(route+"custody")["sources"]
            parcel=dict(parcelId=str(uuid4()),parcelLabel=f"COUPON-{number}")
            tote="COUPON-TOTE"
            for position,quantity in quantities:
                source=next(row for row in sources if row["positionId"]==position)
                fields={key:source[key] for key in ("positionId","inventoryId","binCode","itemNumber","colorId","condition")}
                fields.update(quantity=quantity,toteCode=tote)
                receipt=custody("pick",**fields)
                custody("pack",**fields,**parcel,pickId=receipt["entityId"])
            label = record_postage(client,route,parcel["parcelId"])
            custody("handoff",**parcel,toteCode=tote,reason="Fictional carrier collection",
                    evidence="Parcel handed to the carrier", **label)

        ship(1,[(first[2],4),(second[2],1)])
        place_order(instance,orders,version=2,quantity=6,subtotal="117",shipping="2.25",coupon="3.01",gross="120.24")
        ship(2,[(second[2],1)])
        # Place the genuine custody movements on two prior dates in this
        # disposable fixture. Statements and their audit dates use the normal API.
        instance.sql("""
            UPDATE brickvault.fulfillment_events
            SET recorded_at=recorded_at-CASE order_revision WHEN 1 THEN interval '3 days' ELSE interval '2 days' END
            WHERE order_id=71180;
        """,role="bv_migrator")

        def discounts(page,basis="realized"):
            return [row for row in page["facts"] if row["kind"]=="discount" and row["basis"]==basis]

        old=report(client,first_day,second_day)
        assert not discounts(old) and "discount-treatment" in usd_order(old)["missing"]
        assert not report(client,saved_day,saved_day)["orderTotals"]
        verify_order_export(client,first_day,second_day,old)

        def statement(reference,amount,revision,currency="USD"):
            return dict(commandId=str(uuid4()),orderId=ORDER,expectedRevision=revision,kind="pass-through",
                        currency=currency,effectiveDate=effective,externalReference=reference,
                        evidence="Fictional independently witnessed marketplace tax",amount=amount)

        place_order(instance,orders,version=3,quantity=6,subtotal="117.0000",shipping="2.2500",coupon="3.0100",
                    gross="120.2400",status="READY")
        client.call(SETTLEMENT,"POST",statement("COUPON-FOREIGN",4,3,"CAD"))
        client.call(SETTLEMENT,"POST",statement("COUPON-SECOND-1",1,3))
        assert not discounts(report(client,saved_day,saved_day))
        matching=statement("COUPON-SECOND-3",3,3)
        receipt=client.call(SETTLEMENT,"POST",matching)
        assert client.call(SETTLEMENT,"POST",matching)==receipt
        assert client.call(SETTLEMENT,"POST",{**matching,"commandId":str(uuid4())},expected=409
                           )["code"]=="financial_reference_already_recorded"
        newer=report(client,saved_day,saved_day)
        line,=discounts(newer)
        assert line["orderRevision"]==2 and line["dateBasis"]=="settlement-confirmed"
        assert line["externalReference"]==receipt["entityId"] and dec(line["amount"])==Decimal("-3.01")
        assert usd_order(newer)["knownPassThrough"] is None
        assert dec(usd_order(newer)["knownContribution"])==Decimal("-3.01")
        verify_order_export(client,saved_day,saved_day,newer)

        # A subsequent accepted observation contains the older terms. The older
        # coupon confirmation uses its own merchandise shares after the amendment.
        place_order(instance,orders,version=4,quantity=5,subtotal="97.5000",shipping="1.2500",coupon="2.0100",
                    gross="101.7400",status="READY")
        earlier=client.call(SETTLEMENT,"POST",statement("COUPON-ORIGINAL",5,4))
        final=report(client,saved_day,saved_day)
        adjustments=[row for row in discounts(final) if row["externalReference"]==earlier["entityId"]]
        assert [(row["orderRevision"],dec(row["amount"])) for row in sorted(adjustments,key=lambda row:row["orderRevision"])]==[
            (1,Decimal("-2.01")),(2,Decimal("2.01"))]
        shares={(row["orderRevision"],row["purchaseId"]):dec(row["amount"])
                for row in discounts(final,"allocated") if row["externalReference"]==earlier["entityId"]}
        assert shares[(1,first[0])] in (Decimal("-1.60"),Decimal("-1.61"))
        assert shares[(1,second[0])] in (Decimal("-0.40"),Decimal("-0.41"))
        assert shares[(2,first[0])]==Decimal("1.34") and shares[(2,second[0])]==Decimal("0.67")
        assert usd_order(final)["knownContribution"]==usd_order(newer)["knownContribution"]
        assert "discount-treatment" not in usd_order(final)["missing"]
        assert "order-gross-reconciliation" not in usd_order(final)["missing"]
        earlier_period=report(client,first_day,second_day)
        assert earlier_period["facts"]==old["facts"] and earlier_period["orderTotals"]==old["orderTotals"]
        settlement_period=report(client,effective,effective)
        assert not discounts(settlement_period) and dec(usd_order(settlement_period)["knownPassThrough"])==9
        verify_order_export(client,effective,effective,settlement_period)
        verify_order_export(client,saved_day,saved_day,final)

        # A conflicting additional charge keeps gross coverage open. The
        # already confirmed coupon remains exactly once at its dated amount.
        client.call(SETTLEMENT,"POST",statement("COUPON-EXCESS",1,4))
        conflicting=report(client,saved_day,saved_day)
        assert "order-gross-reconciliation" in usd_order(conflicting)["missing"]
        assert discounts(conflicting)==discounts(final)
        print("Coupon qualification passed for backdated statements, amendment shares, duplicates, conflicts and dated CSV.",flush=True)
