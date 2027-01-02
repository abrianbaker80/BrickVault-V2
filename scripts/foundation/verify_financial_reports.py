"""Prove signed-in financial evidence, original-slot conservation and dated CSV controls."""

from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from uuid import uuid4

from inventory_simulator import BOXED, DEMAND_LOT, DEMAND_SET, provider_lot, running_simulator
from order_simulator import SimulatedOrders, demand_sale
from publication_simulator import PublicationStore
from verify_customer_demand import seed_catalog, write
from verify_fulfillment_custody import after_admission_busy, discovery_was_busy
from verify_lot_ownership import LOTS, command, selection, signed_in
from verify_market_observations import observe
from verify_order_discovery import scan
from verify_order_revisions import collect
from verify_part_outs import output, source_fields
from verify_pooled_offers import CAPABILITIES, CURRENT, FULL_SET
from verify_publication import simulator
from verify_stock_recoveries import receive


ORDER = "71180"
SETTLEMENT = "financials/settlement"
ALLOCATIONS = "financials/invoice-allocations"
CLOSURES = "financials/invoice-allocation-closures"


def dec(value):
    return Decimal(str(value))


def day():
    return datetime.now(timezone.utc).date().isoformat()


def report(client, start, end):
    return client.call(f"financials?from={start}&through={end}")


def usd_order(finance):
    return next(row for row in finance["orderTotals"] if row["orderId"] == ORDER and row["currency"] == "USD")


def shares_of(finance):
    return {(row["evidenceId"],row["kind"],row["purchaseId"]):dec(row["amount"])
            for row in finance["facts"] if row["basis"]=="allocated" and row["orderId"]==ORDER}


def record_postage(client, route, parcel):
    shipping = client.call(route+"shipping")
    packed = next(row for row in shipping["parcels"] if row["id"]==parcel)
    body = dict(commandId=str(uuid4()),orderId=ORDER,expectedRevision=shipping["revision"],parcelId=parcel,
                expectedPackVersion=packed["packVersion"],expectedAddressReviewId=shipping["addressReviewId"],
                destinationConfirmed=True,existingPostageId=None,carrier="Training Carrier",service="Tracked parcel",
                purchaseReference="FIN-"+parcel,currency="USD",actualCost=4.875,trackingNumber="TRAIN-"+parcel,labelPdf=None)
    receipt = client.call("fulfillment/postage","POST",body)
    return dict(postageDocumentId=receipt["commandId"], expectedPackVersion=packed["packVersion"])


def seed_purchases(client, first_units=4):
    catalog = seed_catalog(client)
    location = write(client,"locations",0,code="FINANCE-MIXED",name="Fictional mixed shelf")["entityId"]
    other = write(client,"locations",0,code="FINANCE-UNKNOWN",name="Fictional separately marked shelf")["entityId"]
    purchases = []
    for name, basis, count, ordered in (("First",1001,first_units,first_units),("Second",0,2,4)):
        purchase = write(client,"receiving/purchases",0,reference=f"FIN-{name}",source="Fictional supplier",
                         currency="USD",orderedQuantity=ordered,pendingChargeMinor=None)["entityId"]
        delivery = write(client,"receiving/deliveries",1,purchaseId=purchase,catalogId=catalog,quantity=count,
                         reference=f"Original receipt {name}",itemCostMinor=basis,setContents=FULL_SET)["entityId"]
        position = write(client,"receiving/putaway",2,purchaseId=purchase,deliveryId=delivery,catalogId=catalog,
                         locationId=location,confirmedLocationCode="FINANCE-MIXED",quantity=count,setContents=FULL_SET)["entityId"]
        purchases.append((purchase,delivery,position))
    second_purchase = purchases[1][0]
    unknown = write(client,"receiving/deliveries",3,purchaseId=second_purchase,catalogId=catalog,quantity=2,
                    reference="Separately marked receipt",itemCostMinor=None,setContents=FULL_SET)["entityId"]
    write(client,"receiving/putaway",4,purchaseId=second_purchase,deliveryId=unknown,catalogId=catalog,
          locationId=other,confirmedLocationCode="FINANCE-UNKNOWN",quantity=2,setContents=FULL_SET)

    first_purchase,_,first_position = purchases[0]
    _,_,second_position = purchases[1]
    pooled = {"commandId":str(uuid4()),"purchaseId":first_purchase,"expectedRevision":3,"catalogId":catalog,
              "expectedCatalogRevision":1,"currency":"USD","unitPriceMinor":1950,"setContents":FULL_SET,
              "backing":[{"placementId":first_position,"quantity":4}],
              "additionalSources":[{"purchaseId":second_purchase,"expectedRevision":5,
                                    "backing":[{"placementId":second_position,"quantity":2}]}]}
    offer = client.call("receiving/pooled-offers","POST",pooled,headers=CAPABILITIES)["entityId"]
    return purchases, unknown, offer


def import_order(instance, client, offer, *, gross="96.74"):
    store = PublicationStore()
    lot = provider_lot(DEMAND_LOT,DEMAND_SET,"Fictional mixed trains",BOXED,6,"19.5000","Y")
    with store.lock:
        store.lots[DEMAND_LOT] = {**lot,"provider_scope":"Y","includes_box":True,"includes_instructions":True}
    with simulator(store) as port:
        assert observe(instance,port,str(uuid4()))["status"] == "complete"
    seen = selection(client,str(DEMAND_LOT),offer)
    client.call(LOTS+"/bind","POST",command(seen,offer,FULL_SET),expected=(200,201))
    orders = SimulatedOrders()
    orders.record(int(ORDER),filed=False)
    orders.financial_ordered_at = datetime.now(timezone.utc)
    place_order(instance,orders,version=1,quantity=5,subtotal="97.50",shipping="1.25",coupon="2.01",gross=gross)
    return orders


def place_order(instance, orders, *, version, quantity, subtotal, shipping, coupon, gross, status="PAID"):
    header,items = demand_sale(orders.financial_ordered_at,quantity=quantity,revision=version,status=status)
    header["data"].update(order_id=int(ORDER))
    header["data"]["cost"].update(subtotal=subtotal,shipping=shipping,coupon=coupon,grand_total=gross)
    for doc in (header,items): doc["meta"]["simulator_order_id"]=int(ORDER)
    orders.set_documents(int(ORDER),header,items)
    with running_simulator(orders) as port:
        if version==1:
            assert after_admission_busy(lambda key: scan(instance,port,key),discovery_was_busy)["status"] == "complete"
        result = after_admission_busy(lambda key: collect(instance,port,key,order_id=int(ORDER)),
                                      lambda row:(row["status"],row["reason"])==("deferred","admission-busy"))
        assert result["status"] == "accepted", result


def seed_transformations(client):
    articles = []
    for kind,name in (("set","Input set"),("part","Child part"),("minifigure","Child minifigure")):
        articles.append(write(client,"catalog",0,itemType=kind,itemNumber="FIN-TRANSFORM-"+kind,name=name,variant=None,
                              colorId=0,colorState="known",condition="used",completeness="complete",
                              source="Fictional cost transformation",license="operator-owned",mapping="confirmed"))
    source,child,figure = articles
    result = []
    for label,cost in (("PAID",100),("ZERO",0),("UNKNOWN",None)):
        where,delivery,revision = receive(client,source["entityId"],"FIN-PART-"+label,3,cost)
        pieces = [output(child,where,2,18 if cost else cost,"stock"),output(figure,where,1,11 if cost else cost,"stock")]
        left = [{"lineId":str(uuid4()),"disposition":"discarded","quantity":1,"description":"Fictional packaging fragment"}]
        fields = source_fields(where,source,1,pieces,4 if cost else cost,left)
        transaction = write(client,"receiving/part-outs",revision,**fields)
        result.append((where["purchaseId"],delivery,transaction["revision"]))
    return result


def qualify_financial_reports(lab, port, browser_type, run_tests, *, include_recovery=False):
    from verify_focused import isolated_instance
    from verify_management_exports import verify_order_export, verify_receipt_export

    with isolated_instance(lab,"financials",port) as instance:
        today = day()
        yesterday = (datetime.now(timezone.utc).date()-timedelta(days=1)).isoformat()
        client = signed_in(browser_type,instance)
        route = f"fulfillment/orders/{ORDER}/"
        assert browser_type(instance).call(f"financials?from={today}&through={today}",expected=401)
        assert client.call(f"financials?from={today}&through={today}",
                           headers={"X-Workspace-Id":str(uuid4())},expected=409)["code"]=="workspace_mismatch"
        assert client.call(f"financials?from={today}&through={yesterday}",expected=400)["code"]=="financial_date_range"
        (first,second),unknown,offer = seed_purchases(client)
        fixture = import_order(instance,client,offer)

        def custody(action, *, expect=200, **fields):
            page = client.call(route+"custody")
            body = {"commandId":str(uuid4()),"action":action,"expectedOrderRevision":page["orderRevision"],
                    "expectedVersion":page["version"],**fields}
            return client.call(route+"custody/commands","POST",body,expected=expect)

        def source(position, quantity):
            row = next(row for row in client.call(route+"custody")["sources"] if row["positionId"]==position)
            result = {key:row[key] for key in ("positionId","inventoryId","binCode","itemNumber","colorId","condition")}
            return {**result,"toteCode":"FINANCE-TOTE","quantity":quantity}

        def pick(position, quantity, expect=200):
            return custody("pick",expect=expect,**source(position,quantity),basisMode="fifo",
                           evidence="Operator saw identical units mixed loose on the same shelf")

        def ship(index, selections):
            parcel = str(uuid4())
            label = f"FINANCE-PARCEL-{index}"
            for row,pick_id in selections:
                custody("pack",**row,pickId=pick_id,parcelId=parcel,parcelLabel=label)
            assert all(row["kind"]!="cost-of-goods" or row["parcelId"]!=parcel
                       for row in report(client,today,today)["facts"])
            label_confirmation = record_postage(client,route,parcel)
            custody("handoff",parcelId=parcel,parcelLabel=label,toteCode="FINANCE-TOTE",reason="Fictional carrier collection",
                    evidence="Witnessed scanned parcel leave the shelf", **label_confirmation)
            return parcel,label

        assert pick(second[2],1,409)["code"]=="fulfillment_blocked"
        first_source = source(first[2],2)
        first_pick = pick(first[2],2)["entityId"]
        first_parcel,first_label = ship(1,[(first_source,first_pick)])
        partial = usd_order(report(client,today,today))
        assert (dec(partial["knownMerchandise"]),partial["shippedQuantity"],partial["knownFees"])==(Decimal("39"),2,None)
        assert "marketplace-fee" in partial["missing"] and partial["knownDiscount"] is None

        prior_client = {**CAPABILITIES,"X-BrickVault-Invoice-Components":"1","X-BrickVault-Fulfillment-Stock":"1"}
        headers = {**prior_client,"X-BrickVault-Invoice-Allocation":"1"}
        def purchase_revision(purchase):
            return next(p["revision"] for p in client.call(CURRENT,headers=headers)["purchases"] if p["id"]==purchase)
        def invoice(purchase, minor, name):
            result = write(client,"receiving/invoice-components",purchase_revision(purchase),purchaseId=purchase,
                           componentKind="freight",amountMinor=minor,currency="USD",source=name)
            return result["entityId"]
        invoice(first[0],401,"Fictional late freight after first carrier handoff")
        interim = report(client,today,today)
        assert client.call(CURRENT,headers=prior_client,expected=426)["code"]=="invoice_allocation_client_upgrade_required"
        invoice_snapshot = client.call(CURRENT,headers=headers)
        assert next(p for p in invoice_snapshot["purchases"] if p["id"]==first[0])["invoice"]["unappliedMinor"]=="0"
        late, = [row for row in interim["facts"] if row["kind"]=="landed-cost-adjustment"]
        assert late["dateBasis"]=="invoice-adjustment" and dec(late["amount"])==Decimal("-2.00")
        open_first = next(row for row in interim["inventory"] if row["deliveryId"]==first[1])
        assert dec(open_first["remainingLandedAdjustment"])==Decimal("2.01")

        second_sources = [(source(first[2],2),pick(first[2],2)["entityId"])]
        second_sources.append((source(second[2],1),pick(second[2],1)["entityId"]))
        ship(2,second_sources)
        custody("return",**{**first_source,"quantity":1,"condition":"damaged"},pickId=first_pick,parcelId=first_parcel,
                parcelLabel=first_label,sourceState="shipped",inspection="quarantine",
                reason="Physical return observed",evidence="Witnessed same original parcel and item")

        freight = invoice(second[0],251,"Fictional supplier charge for separately marked receipts")
        allocation = dict(commandId=str(uuid4()),componentId=freight,deliveryId=second[1],
                          expectedPurchaseRevision=purchase_revision(second[0]),amountMinor=150,
                          evidence="Carrier priced the marketed cartons separately")
        rejected = {**allocation,"commandId":str(uuid4()),"deliveryId":first[1]}
        assert client.call(ALLOCATIONS,"POST",rejected,expected=409)["code"]=="financial_invoice_allocation_invalid"
        allocation_receipt = client.call(ALLOCATIONS,"POST",allocation)
        assert client.call(ALLOCATIONS,"POST",allocation)==allocation_receipt
        assert client.call(ALLOCATIONS+"/"+allocation["commandId"])==allocation_receipt
        assert client.call(ALLOCATIONS,"POST",{**allocation,"commandId":str(uuid4()),"amountMinor":102},expected=409
                           )["code"]=="financial_invoice_allocation_invalid"
        invoice_snapshot = client.call(CURRENT,headers=headers)
        assert next(p for p in invoice_snapshot["purchases"] if p["id"]==second[0])["invoice"]["unappliedMinor"]=="101"

        revision = client.call(route+"shipping")["revision"]
        refund = dict(commandId=str(uuid4()),orderId=ORDER,expectedRevision=revision,expectedSequence=0,status="observed",
                      evidence="Fictional payment statement and returned parcel",externalReference="FIN-REFUND",amount=3.25,currency="USD")
        client.call("fulfillment/refund-reviews","POST",refund)
        receipts = []
        for kind,currency,amount in (("marketplace-fee","USD",1.03),("payment-fee","USD",0),("pass-through","CAD",7)):
            cmd = dict(commandId=str(uuid4()),orderId=ORDER,expectedRevision=revision,kind=kind,currency=currency,
                       effectiveDate=today,externalReference="FIN-"+kind,evidence="Verified fictional statement",amount=amount)
            stale = {**cmd,"expectedRevision":revision+1}
            assert client.call(SETTLEMENT,"POST",stale,expected=409)["code"]=="financial_order_changed"
            receipt = client.call(SETTLEMENT,"POST",cmd)
            assert client.call(SETTLEMENT,"POST",cmd)==receipt
            assert client.call(SETTLEMENT,"POST",{**cmd,"commandId":str(uuid4())},expected=409
                               )["code"]=="financial_reference_already_recorded"
            receipts.append((cmd,receipt))

        for index,(purchase,delivery,transformation_revision) in enumerate(seed_transformations(client)):
            write(client,"receiving/invoice-components",transformation_revision,purchaseId=purchase,
                  componentKind="freight",amountMinor=101,currency="USD",source="Late charge after part-out inspection")
            snapshot = report(client,today,today)
            original_layer = next(row for row in snapshot["inventory"] if row["deliveryId"]==delivery)
            children = [row for row in snapshot["inventory"] if row["sourceDeliveryId"]==delivery]
            assert len(children)==2 and dec(original_layer["remainingLandedAdjustment"])==Decimal("0.68")
            if index==0:
                residual, = [row for row in snapshot["facts"] if row["kind"]=="supplier-transformation-residual"
                             and row["purchaseId"]==purchase]
                assert residual["basis"]=="basis-transfer"
                assert sum(dec(row["remainingLandedAdjustment"]) for row in children)+dec(residual["amount"])==Decimal("0.33")
            else:
                assert dec(original_layer["unallocatedTransformAdjustment"])==Decimal("0.33")
                assert all(row["remainingLandedAdjustment"] is None and not row["landedCoverageComplete"] for row in children)

        final = report(client,yesterday,today)
        usd = usd_order(final)
        expected = {"knownMerchandise":"97.5","knownSellerRevenue":"98.75","knownDiscount":"-2.01","knownFees":"-1.03",
                    "knownPostage":"-9.75","knownRefund":"-3.25","knownCostOfGoods":"-11.27","knownContribution":"71.44"}
        assert {key:dec(usd[key]) for key in expected} == {key:Decimal(value) for key,value in expected.items()}, usd
        assert (usd["shippedQuantity"],usd["returnedQuantity"],usd["knownBasisQuantity"])==(5,1,5)
        cad, = [row for row in final["orderTotals"] if row["currency"]=="CAD"]
        assert dec(cad["knownPassThrough"])==7 and cad["knownContribution"] is None
        reversal, = [row for row in final["facts"] if row["kind"]=="cost-of-goods-return"]
        original, = [row for row in final["facts"] if row["kind"]=="cost-of-goods" and row["parcelId"]==reversal["parcelId"]]
        assert reversal["deliveryId"]==original["deliveryId"]==first[1]
        assert reversal["slots"]=="{[0,1)}" and dec(reversal["amount"])==Decimal("2.50") and "FIFO" in reversal["evidence"]
        zero, = [row for row in final["facts"] if row["kind"]=="cost-of-goods" and row["deliveryId"]==second[1]]
        assert dec(zero["amount"])==0
        estimate = next(row for row in final["inventory"] if row["deliveryId"]==unknown)
        assert estimate["originalItemCost"] is None and estimate["remainingItemCost"] is None
        assert next(row for row in final["invoiceCandidates"] if row["id"]==freight)["residualMinor"]==101
        control = [row for row in final["facts"] if row["basis"]=="allocated" and row["kind"]=="marketplace-fee"]
        assert len(control)==2 and sum(dec(row["amount"]) for row in control)==Decimal("-1.03")
        shares = {row["purchaseId"]:dec(row["amount"]) for row in control}
        assert shares[first[0]] in (Decimal("-0.82"),Decimal("-0.83"))
        assert shares[second[0]] in (Decimal("-0.20"),Decimal("-0.21"))
        assert report(client,yesterday,yesterday)["orderTotals"]==[]
        verify_order_export(client,yesterday,today,final)

        # Race distinct allocations against the same remaining 101 cents. One of
        # two 60-cent commands can fit, leaving 41 cents available for the UI.
        left = {**allocation,"commandId":str(uuid4()),"amountMinor":60,"deliveryId":unknown}
        right = {**left,"commandId":str(uuid4())}
        observer = signed_in(browser_type,instance)
        with ThreadPoolExecutor(max_workers=1) as worker:
            pending = worker.submit(observer.call,ALLOCATIONS,"POST",right,expected=(200,409))
            result = client.call(ALLOCATIONS,"POST",left,expected=(200,409))
            raced = (result,pending.result(20))
        assert sorted(row.get("kind") or row["code"] for row in raced)==[
            "financial-invoice-allocation","financial_invoice_allocation_invalid"]
        pending = {**left,"commandId":str(uuid4()),"amountMinor":1}
        client.call(ALLOCATIONS+"/"+pending["commandId"],expected=404)
        closure = dict(commandId=pending["commandId"],clientDigest="f"*64,inspectionEvidence="Inspected both fictional receipt records")
        closed = client.call(CLOSURES,"POST",closure)
        assert client.call(CLOSURES,"POST",closure)==closed
        assert client.call(ALLOCATIONS+"/"+pending["commandId"])==closed
        assert client.call(ALLOCATIONS,"POST",pending,expected=409)["code"]=="command_mismatch"

        if run_tests:
            run_tests(instance,"financials")

        # Clear the unattributed supplier amount against the separately marked,
        # unshipped layer to isolate the gross control from basis coverage.
        final = report(client,yesterday,today)
        if run_tests: verify_order_export(client,yesterday,today,final)
        remaining = next(row for row in final["invoiceCandidates"] if row["id"]==freight)
        last_allocation = {**allocation,"commandId":str(uuid4()),"deliveryId":unknown,
                           "expectedPurchaseRevision":remaining["purchaseRevision"],"amountMinor":remaining["residualMinor"],
                           "evidence":"Verified charge for the remaining original carton"}
        client.call(ALLOCATIONS,"POST",last_allocation)
        final = report(client,yesterday,today)
        assert usd_order(final)["missing"]==[]
        original_shares = shares_of(final)
        assert any(key[1]=="discount" for key in original_shares) and any(key[1]=="marketplace-fee" for key in original_shares)
        dated_fee = dict(commandId=str(uuid4()),orderId=ORDER,expectedRevision=revision,kind="other-expense",currency="USD",
                         effectiveDate=yesterday,externalReference="FIN-BACKDATED",evidence="Fictional pre-handoff debit",amount=0.17)
        old_cost = client.call(SETTLEMENT,"POST",dated_fee)
        prior_period = report(client,yesterday,yesterday)
        assert any(row["evidenceId"]==old_cost["entityId"] and row["basis"]=="unallocated" for row in prior_period["facts"])
        assert not shares_of(prior_period)
        place_order(instance,fixture,version=2,quantity=6,subtotal="117.00",shipping="2.25",coupon="0",gross="124.25")
        last_source = source(second[2],1)
        last_pick = custody("pick",**last_source)["entityId"]
        ship(3,[(last_source,last_pick)])
        final = report(client,yesterday,today)
        amended = usd_order(final)
        assert (dec(amended["knownDiscount"]),dec(amended["knownSellerRevenue"]))==(Decimal("0"),Decimal("119.25"))
        revenue_delta, = [row for row in final["facts"] if row["kind"]=="seller-shipping" and row["basis"]=="realized"
                          and row["orderRevision"]==2]
        discount_delta, = [row for row in final["facts"] if row["kind"]=="discount" and row["basis"]=="realized"
                           and row["orderRevision"]==2]
        assert revenue_delta["occurredAt"] == discount_delta["occurredAt"]
        assert (dec(revenue_delta["amount"]),dec(discount_delta["amount"]))==(Decimal("1.00"),Decimal("2.01"))
        tomorrow = (datetime.now(timezone.utc).date()+timedelta(days=1)).isoformat()
        for after in (final,report(client,yesterday,tomorrow)):
            dated_shares = shares_of(after)
            assert {key:dated_shares.get(key) for key in original_shares}==original_shares
            assert not any(key[0]==old_cost["entityId"] for key in dated_shares)
            assert dated_shares[(discount_delta["evidenceId"],"discount",first[0])]==Decimal("1.34")
            assert dated_shares[(discount_delta["evidenceId"],"discount",second[0])]==Decimal("0.67")

        gross_gap, = [row for row in final["facts"] if row["kind"]=="order-gross-reconciliation" and row["orderRevision"]==2]
        assert dec(gross_gap["amount"])==5 and amended["missing"]==["order-gross-reconciliation"]
        verify_order_export(client,yesterday,today,final)
        place_order(instance,fixture,version=3,quantity=6,subtotal="117.0000",shipping="2.2500",
                    coupon="0.0000",gross="124.2500",status="READY")
        pass_through = dict(commandId=str(uuid4()),orderId=ORDER,expectedRevision=3,kind="pass-through",currency="USD",
                            effectiveDate=today,externalReference="FIN-MARKETPLACE-TAX",evidence="Fictional statement confirms marketplace tax",amount=5)
        client.call(SETTLEMENT,"POST",pass_through)
        final = report(client,yesterday,today)
        confirmed = usd_order(final)
        assert confirmed["missing"]==[]
        assert dec(confirmed["knownPassThrough"])==5 and confirmed["knownContribution"]==amended["knownContribution"]
        gross_gap, = [row for row in final["facts"] if row["kind"]=="order-gross-reconciliation" and row["orderRevision"]==2]
        assert dec(gross_gap["amount"])==0 and "documented marketplace-collected pass-through" in gross_gap["evidence"]
        verify_order_export(client,yesterday,today,final)
        verify_receipt_export(client,final)
        if include_recovery:
            from instance import Instance
            from recovery import activate, backup, restore
            from runtime import start, stop
            original_instance = Instance(instance.path)
            archive = lab/"financials-keys"/"financials-checkpoint.age"
            point = backup(original_instance,archive)
            database = "bv_m2_financials_recovered"
            proof = restore(original_instance,archive,archive.parent/(original_instance.config["id"]+".agekey"),database)
            assert proof["facts"]==point["facts"]
            stop(original_instance)
            activate(original_instance,database)
            restored = Instance(original_instance.path)
            try:
                start(restored)
                reader = signed_in(browser_type,restored)
                reopened = report(reader,yesterday,today)
                assert {key:value for key,value in reopened.items() if key!="asOf"}=={
                    key:value for key,value in final.items() if key!="asOf"}
                assert reader.call(ALLOCATIONS,"POST",allocation)==allocation_receipt
                assert reader.call(CLOSURES,"POST",closure)==closed
                for cmd,receipt in receipts: assert reader.call(SETTLEMENT,"POST",cmd)==receipt
                verify_order_export(reader,yesterday,today,reopened)
                verify_receipt_export(reader,reopened)
            finally:
                stop(restored)
        print("Signed-in financial reports, partial and mixed FIFO handoff, original-basis return, landed charges, settlement and CSV passed.",flush=True)

    from verify_supplier_dates import qualify_dated_supplier_cost
    qualify_dated_supplier_cost(lab, port, browser_type)
