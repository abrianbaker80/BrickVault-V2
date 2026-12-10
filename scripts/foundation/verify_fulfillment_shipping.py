"""Qualify private immutable shipping documents using the signed-in HTTPS surface."""
import base64
import hashlib
from uuid import uuid4


def label_pdf():
    """A one-page fictional carrier label with a valid PDF cross-reference table."""
    stream = b"BT /F1 14 Tf 40 100 Td (Training parcel) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 288 432] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
    ]
    data = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(b"%d 0 obj\n%s\nendobj\n" % (number, body))
    xref = len(data)
    data.extend(b"xref\n0 6\n0000000000 65535 f \n")
    for offset in offsets:
        data.extend(b"%010d 00000 n \n" % offset)
    data.extend(b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % xref)
    return bytes(data)


def fetch_document(client, path):
    with client.client.open(client.s.origin + "/api/v1/" + path + "?workspaceId=" + client.lineage, timeout=10) as response:
        return response.read(), response.headers


def prepare_parcel(client, order_id, parcel_id):
    order = str(order_id)
    parcel_id = str(parcel_id)
    route = f"fulfillment/orders/{order}/"
    page = client.call(route + "shipping")
    parcel = next(p for p in page["parcels"] if p["id"] == parcel_id)
    basis = dict(orderId=order, expectedRevision=page["revision"], parcelId=parcel_id,
                 expectedPackVersion=parcel["packVersion"], expectedAddressReviewId=page["addressReviewId"])
    for media in ("A4", "Letter"):
        cmd = dict(**basis, commandId=str(uuid4()), kind="packing", format=media, expectedPickBasis=None)
        receipt = client.call("fulfillment/documents", "POST", cmd)
        assert receipt == client.call("fulfillment/documents", "POST", cmd)
        path = route + "documents/" + receipt["entityId"] + "/print"
        first, headers = fetch_document(client, path)
        assert media.encode() in first and order.encode() in first and parcel["label"].encode() in first
        assert headers.get_content_type() == "text/html" and "sandbox" in headers["Content-Security-Policy"]
        assert first == fetch_document(client, path)[0]
        item = next(d for d in client.call(route + "shipping")["documents"] if d["id"] == receipt["entityId"])
        assert item["digest"] == hashlib.sha256(first).hexdigest()
    pdf = label_pdf()
    tracking = "TRAIN-" + parcel_id
    cmd = dict(**basis, commandId=str(uuid4()), destinationConfirmed=True, existingPostageId=None,
               carrier="Training Carrier", service="Tracked parcel", purchaseReference="RECEIPT-" + parcel_id,
               actualCost=4.875, currency="USD", trackingNumber=tracking, labelPdf=base64.b64encode(pdf).decode())
    for missing in ("", "  ", "Untracked", "N/A", "-"):
        assert client.call("fulfillment/postage", "POST", {**cmd, "trackingNumber": missing}, expected=400)["code"] == "postage_evidence_required"
    client.call("fulfillment/postage", "POST", {**cmd, "expectedPackVersion": parcel["packVersion"]+1}, expected=409)
    receipt = client.call("fulfillment/postage", "POST", cmd)
    assert receipt == client.call("fulfillment/postage", "POST", cmd)
    assert client.call("fulfillment/postage", "POST", {**cmd, "commandId": str(uuid4())}, expected=409)["code"] == "postage_already_recorded"
    path = route + "documents/" + receipt["entityId"] + "/label"
    saved, headers = fetch_document(client, path)
    assert headers.get_content_type() == "application/pdf" and saved == pdf and fetch_document(client, path)[0] == pdf
    return tracking


def qualify_shipping_workbench(lab, port, browser_type, run_tests, *, include_recovery=False):
    from concurrent.futures import ThreadPoolExecutor
    from unittest.mock import patch
    from time import monotonic, sleep
    from publication_simulator import PublicationStore
    from verify_focused import isolated_instance
    from verify_fulfillment_custody import qualify_custody
    from verify_publication import operator, simulator, writes

    class ShipmentStore(PublicationStore):
        def __init__(self):
            super().__init__()
            self.reject_status_once = True

        def write(self, method, path, body, fault):
            if path.endswith("/status") and self.reject_status_once:
                self.reject_status_once = False
                return self.result(422)
            return super().write(method, path, body, fault)

    store = ShipmentStore()
    marker = lab / "shipping-refund-draft.ready"
    with isolated_instance(lab, "fulfillment-shipping", port) as instance, simulator(store) as sim, ThreadPoolExecutor(max_workers=1) as executor:
        tracking = []
        browser_job = None
        def before_pick(client, order):
            route = f"fulfillment/orders/{order}/"
            for secured in [route[:-1],route+"custody",route+"shipping",route+"dispatch",route+"refunds","fulfillment/orders"]:
                error=client.call(secured,headers={"X-Workspace-Id":str(uuid4())},expected=409)
                assert error["code"] == "workspace_mismatch" and "address" not in error
            page = client.call(route + "shipping")
            assert [line["bin"] for line in page["pickLines"]] == ["PICK-A01", "PICK-B01"]
            cmd = dict(commandId=str(uuid4()), orderId=str(order), expectedRevision=page["revision"], kind="pick",
                       format="A4", parcelId=None, expectedPackVersion=None, expectedAddressReviewId=None, expectedPickBasis=page["pickBasis"])
            client.call("fulfillment/documents", "POST", {**cmd, "expectedPickBasis":"outdated"}, expected=409)
            receipt = client.call("fulfillment/documents", "POST", cmd)
            if run_tests:
                for _ in range(22):
                    client.call("fulfillment/documents", "POST", {**cmd, "commandId": str(uuid4())})
            document_path=route + "documents/" + receipt["entityId"] + "/print"
            for query in ("", "?workspaceId="+str(uuid4())):
                assert client.call(document_path+query,expected=409)["code"]=="workspace_mismatch"
            html, _ = fetch_document(client,document_path)
            assert html.index(b"PICK-A01") < html.index(b"PICK-B01") and b"Training Recipient" not in html
            closure = dict(commandId=str(uuid4()), orderId=str(order), originalKind="fulfillment-document", clientDigest="e"*64,
                           reason="Physical inspection found the original paper and no saved receipt")
            headers = {"X-Workspace-Id":client.lineage}
            assert client.call("fulfillment/commands/"+closure["commandId"],headers=headers, expected=404)["code"] == "fulfillment_receipt_missing"
            result = client.call("fulfillment/closures", "POST", closure)
            assert result["kind"] == "fulfillment-closure" and client.call("fulfillment/closures","POST",closure) == result
            assert client.call("fulfillment/documents", "POST", {**cmd,"commandId":closure["commandId"]},expected=409)["code"] == "command_mismatch"
            assert client.call("fulfillment/closures","POST",{**closure,"commandId":receipt["commandId"]}) == receipt

        def browser_qualification():
            with patch.dict("os.environ", {"BV_FULFILLMENT_DRAFT_MARKER": str(marker)}):
                run_tests(instance,"fulfillment-shipping")

        def prepare(client, order, parcel):
            nonlocal browser_job
            tracking.append(prepare_parcel(client, order, parcel))
            if len(tracking) == 1 and run_tests:
                browser_job = executor.submit(browser_qualification)
                deadline = monotonic()+80
                while not marker.exists():
                    if browser_job.done():
                        browser_job.result()
                        raise AssertionError("Browser did not prepare its refund draft.")
                    if monotonic()>deadline:
                        raise AssertionError("Timed out waiting for the browser refund draft.")
                    sleep(.2)

        def wait(client, order, predicate):
            deadline = monotonic() + 65
            while True:
                evidence = client.call(f"fulfillment/orders/{order}/dispatch")
                if predicate(evidence["steps"]):
                    return evidence
                if monotonic() >= deadline:
                    raise AssertionError([(r["kind"],r["state"],r["reason"]) for r in evidence["steps"]])
                sleep(0.3)

        def handed(client, order, parcel, index, amend):
            def tracking_state(rows, number):
                return next(r for r in rows if r["kind"] == "tracking" and r["trackingNumber"] == number)
            def status(rows):
                shared, = [r for r in rows if r["kind"] == "status"]
                return shared
            def decide(row, action, reason="Compared the physical parcel receipts against the simulated store"):
                body = dict(commandId=str(uuid4()),orderId=str(order),stepId=row["id"],expectedVersion=row["version"],expectedBasis=row["reviewBasis"],
                            action=action,reason=reason)
                result = client.call("fulfillment/dispatch-reviews","POST",body)
                assert client.call("fulfillment/dispatch-reviews","POST",body) == result
                return result
            def remote_version(version):
                with store.lock:
                    meta, items = store.shipping_documents[order]
                    meta["simulator_revision"] = items["meta"]["simulator_revision"] = version
            def check_address(revision):
                detail=client.call(f"fulfillment/orders/{order}")
                assert detail["order"]["addressState"]=="changed"
                client.call("fulfillment/address-reviews","POST",dict(commandId=str(uuid4()),orderId=str(order),revision=revision,
                            expectedReviewId=None,action="approve",address=None,reason="Compared the amended fictional destination to carrier evidence"))
            def reject_partial_approval():
                row=tracking_state(client.call(f"fulfillment/orders/{order}/dispatch")["steps"],tracking[0])
                assert not row["canApproveCurrent"] and not row["canRetry"]
                cmd=dict(commandId=str(uuid4()),orderId=str(order),stepId=row["id"],expectedVersion=row["version"],expectedBasis=row["reviewBasis"],
                         action="approve-current",reason="An incompatible handed parcel must remain blocked")
                assert client.call("fulfillment/dispatch-reviews","POST",cmd,expected=409)["code"]=="dispatch_review_required"
                assert not writes(store)
            if index == 0:
                amend(order,2,2,expected=("unchanged",1))
                remote_version(1)
                operator(instance, "configure-publication", "--simulator-port", str(sim))
                result = wait(client,order,lambda rows:tracking_state(rows,tracking[0])["reason"]=="remote_order_changed")
                assert not writes(store)
                remote_version(3)
                decide(tracking_state(result["steps"],tracking[0]),"inspect")
                result = wait(client,order,lambda rows:tracking_state(rows,tracking[0])["reason"]=="remote_order_changed")
                assert not writes(store)
                remote_version(2)
                decide(tracking_state(result["steps"],tracking[0]),"inspect")
                result = wait(client,order,lambda rows:tracking_state(rows,tracking[0])["reason"]=="drained_without_requested_value")
                first=tracking_state(result["steps"],tracking[0])
                assert first["canRetry"] and not first["canApproveCurrent"]
                # The first parcel is with the carrier. The second is packed in the warehouse.
                amend(order,3,2,description="Different used train without original packaging",expected=("accepted",2))
                reject_partial_approval()
                if browser_job:
                    browser_job.result(timeout=75)
                amend(order,4,2,address_text="Different fictional destination",expected=("accepted",3))
                check_address(3)
                reject_partial_approval()
                amend(order,5,2,payment_status="Settled on review",expected=("accepted",4))
                check_address(4)
                current=client.call(f"fulfillment/orders/{order}/dispatch")
                decide(tracking_state(current["steps"],tracking[0]),"inspect")
                result=wait(client,order,lambda rows:tracking_state(rows,tracking[0])["reason"]=="drained_without_requested_value")
                first=tracking_state(result["steps"],tracking[0])
                assert first["canApproveCurrent"] and not first["canRetry"] and first["observedTracking"]==""
                assert status(result["steps"])["state"]=="pending" and not status(result["steps"])["canApproveCurrent"]
                parcels=client.call(f"fulfillment/orders/{order}/custody")["parcels"]
                assert len(parcels)==2 and sum(p["handoffEventId"] is not None for p in parcels)==1 and sum(p["packedQuantity"] for p in parcels)==1
                store.inject("drop")
                partial=decide(first,"approve-current","Verified the handed parcel and its original destination against the amended order")
                result=wait(client,order,lambda rows:tracking_state(rows,tracking[0])["state"]=="confirmed")
                assert tracking_state(result["steps"],tracking[0])["reason"]=="observed_converged"
                assert status(result["steps"])["state"]=="pending" and len(writes(store))==1 and store.shipping_orders[order]["status"]=="PAID"
                assert any(e["approvalCommandId"]==partial["commandId"] and e["approvedOrderRevision"]==4
                           and e["approvedBasis"]==first["reviewBasis"] for e in result["events"])
                return
            result = wait(client,order,lambda rows:tracking_state(rows,tracking[1])["state"] == "review")
            second = tracking_state(result["steps"],tracking[1])
            assert second["reason"] == "existing_order_tracking" and len(writes(store)) == 1
            decide(second,"retain")
            result = wait(client,order,lambda rows:status(rows)["reason"] == "order_requires_review")
            # A legitimate local amendment changed the first parcel’s status authority. A second
            # amendment that the collector has not seen must still block a freshly approved send.
            initial = status(result["steps"])
            assert initial["canApproveCurrent"] and not initial["canRetry"]
            with store.lock:
                address = store.shipping_orders[order]["shipping"]["address"]
                address["full"] = "Changed fictional destination"
            remote_version(6)
            original_approval=decide(initial,"approve-current","Verified both handoffs against the first reviewed manifest")
            result = wait(client,order,lambda rows:status(rows)["reason"] == "remote_order_changed")
            assert len(writes(store)) == 1
            amend(order,6,2,payment_status="Settled on review",address_text="Changed fictional destination",expected=("accepted",5))
            check_address(5)
            result=client.call(f"fulfillment/orders/{order}/dispatch")
            decide(status(result["steps"]),"inspect")
            result = wait(client,order,lambda rows:status(rows)["reason"] == "drained_without_requested_value")
            amended=status(result["steps"])
            assert amended["canApproveCurrent"] and not amended["canRetry"] and amended["reviewBasis"]!=initial["reviewBasis"]
            stale=dict(commandId=str(uuid4()),orderId=str(order),stepId=amended["id"],expectedVersion=amended["version"],action="approve-current",
                       expectedBasis=initial["reviewBasis"],reason="Stale manifest must be rejected")
            assert client.call("fulfillment/dispatch-reviews","POST",stale,expected=409)["code"]=="dispatch_review_stale"
            assert client.call("fulfillment/dispatch-reviews","POST",{**stale,"action":"retry","expectedBasis":amended["reviewBasis"]},
                               expected=409)["code"]=="dispatch_review_required"
            if run_tests:
                run_tests(instance,"fulfillment-dispatch-review")
            else:
                decide(amended,"approve-current","Verified both handoffs against the collected destination amendment")
            result = wait(client,order,lambda rows:status(rows)["state"] == "rejected")
            approvals=sorted((e for e in result["events"] if e["approvalCommandId"] and e["stepId"]==initial["id"]),key=lambda e:e["approvedOrderRevision"])
            assert [(e["approvedOrderRevision"],e["approvedBasis"],e["approvedBy"],e["operatorReason"]) for e in approvals]==[
                (4,initial["reviewBasis"],"operator","Verified both handoffs against the first reviewed manifest"),
                (5,amended["reviewBasis"],"operator","Verified both handoffs against the collected destination amendment")]
            assert approvals[0]["approvalCommandId"]==original_approval["commandId"] and approvals[0]["approvalCommandId"]!=approvals[1]["approvalCommandId"]
            assert tracking_state(result["steps"],tracking[1])["state"] == "retained"
            assert status(result["steps"])["reason"] == "provider_rejected" and len(writes(store)) == 2
            decide(status(result["steps"]),"retry")
            result = wait(client,order,lambda rows:status(rows)["state"] == "confirmed")
            assert status(result["steps"])["notice"] == "provider_delivery_unknown"
            assert [path for _,path,_ in writes(store)] == [f"/api/store/v1/orders/{order}", f"/api/store/v1/orders/{order}/status",
                                                            f"/api/store/v1/orders/{order}/status"]
            assert store.shipping_orders[order]["status"] == "SHIPPED" and store.shipping_orders[order]["shipping"]["tracking_no"] == tracking[0]
            operator(instance, "disable-publication")
        qualify_custody(instance,browser_type,prepare,before_pick=before_pick,after_handoff=handed,restock_store=(store,sim))
        assert instance.sql("""
            SELECT has_table_privilege('bv_api','brickvault.fulfillment_dispatch_approvals','INSERT')
              AND NOT has_any_column_privilege('bv_worker','brickvault.fulfillment_dispatch_approvals','INSERT,UPDATE')
              AND NOT has_table_privilege('bv_worker','brickvault.fulfillment_dispatch_approvals','DELETE,TRUNCATE')
              AND NOT has_column_privilege('bv_worker','brickvault.fulfillment_dispatch_events','command_id','INSERT')
              AND NOT has_column_privilege('bv_worker','brickvault.fulfillment_dispatch_events','operator_reason','INSERT')
              AND NOT has_any_column_privilege('bv_api','brickvault.fulfillment_dispatch_approvals','UPDATE')
              AND NOT has_table_privilege('bv_api','brickvault.fulfillment_dispatch_approvals','DELETE,TRUNCATE')
              AND (SELECT count(*)=3 FROM brickvault.fulfillment_dispatch_approvals)
            """)=="t"
        client = browser_type(instance)
        client.login((instance.path / "owner-login.txt").read_text().splitlines()[1])
        route = "fulfillment/orders/71060/"
        assert client.call(route+"refunds")["reviews"] == []
        order_revision = client.call(route+"shipping")["revision"]
        cmd = dict(commandId=str(uuid4()),orderId="71060",expectedRevision=order_revision,expectedSequence=0,status="observed",
                   evidence="External fictional payment receipt inspected",externalReference="TRAIN-REFUND",amount=3.25,currency="USD")
        receipt = client.call("fulfillment/refund-reviews","POST",cmd)
        assert receipt == client.call("fulfillment/refund-reviews","POST",cmd)
        client.call("fulfillment/refund-reviews","POST",{**cmd,"commandId":str(uuid4())},expected=409)
        duplicate = {**cmd,"expectedSequence":1,"commandId":str(uuid4())}
        assert client.call("fulfillment/refund-reviews","POST",duplicate,expected=409)["code"]=="refund_already_observed"
        record, = client.call(route+"refunds")["reviews"]
        assert record["amount"] == 3.25 and record["externalReference"] == "TRAIN-REFUND"
        assert not writes(store)[-1][1].endswith("refund")
        if include_recovery:
            from instance import Instance
            from recovery import activate, backup, restore
            from runtime import start, stop
            from verify_lot_ownership import signed_in
            from verify_publication_restore import denied
            views = ["shipping","custody","refunds","dispatch"]
            original = {view: client.call(route+view) for view in views}
            archive = lab / "fulfillment-shipping-keys" / "fulfillment-checkpoint.age"
            latest = Instance(instance.path)
            point = backup(latest,archive)
            recovered_db = "bv_m2_fulfillment_recovered"
            proof = restore(latest,archive,archive.parent/(latest.config["id"]+".agekey"),recovered_db)
            assert proof["facts"] == point["facts"]
            stop(latest)
            activate(latest,recovered_db)
            recovered = Instance(latest.path)
            try:
                start(recovered)
                current = signed_in(browser_type,recovered)
                assert {view:current.call(route+view) for view in views} == original
                assert current.call("fulfillment/refund-reviews","POST",cmd) == receipt
                denied(recovered,"publish-simulator","--simulator-port",str(sim))
                confirmed, = [d for d in original["shipping"]["documents"] if d["postageId"] and d["trackingNumber"]==tracking[1]]
                assert fetch_document(current,route+"documents/"+confirmed["id"]+"/label")[0] == label_pdf()
            finally:
                stop(recovered)
        print("Printed documents, parcel postage, partial dispatch, readback, single-step retry and separate refund evidence passed.", flush=True)
