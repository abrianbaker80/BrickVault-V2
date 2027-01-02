"""Qualify private immutable shipping documents using the signed-in HTTPS surface."""
import base64
import hashlib
from uuid import UUID, uuid4

from publication_simulator import PublicationStore


class ShippingQualificationStore(PublicationStore):
    def __init__(self):
        super().__init__()
        self.stale_notice_order = None
        self.stale_header_token = None
        self.stale_pair_read = False
        self.stale_checkpoint_read = False
        self.clear_notice_on_items = None

    def omit_notice_after_stale_checkpoint(self, order):
        with self.lock:
            self.stale_notice_order = order
            self.stale_header_token = None
            self.stale_pair_read = False
            self.stale_checkpoint_read = False

    def clear_notice_during_items_read(self, order):
        with self.lock:
            self.clear_notice_on_items = order

    def read(self, path):
        # PublicationStore handles a GET under its lock. Model explicit network
        # boundaries here, independently of when the qualification client polls.
        if self.clear_notice_on_items is not None and path == f"/api/store/v1/orders/{self.clear_notice_on_items}/items":
            order = self.clear_notice_on_items
            self.shipping_readbacks.pop(order, None)
            self.unsettled_shipping.discard(order)
            self.clear_notice_on_items = None
        status, response = super().read(path)
        order = self.stale_notice_order
        if status != 200 or order not in self.unsettled_shipping:
            return status, response
        if path == f"/api/store/v1/orders/{order}" and response["data"].get("sent_drive_thru") is False:
            self.stale_header_token = response["meta"]["simulator_order_token"]
        elif path == f"/api/store/v1/orders/{order}/items" and self.stale_header_token is not None:
            self.stale_pair_read = response["meta"]["simulator_order_token"] == self.stale_header_token
        elif path == "/api/store/v1/simulator/checkpoint" and self.stale_pair_read:
            assert response["data"]["pendingWrites"] > 0
            # The response just captured the outstanding attempt. The next
            # preflight sees a consistently missing marker on both resources.
            self.shipping_readbacks[order] = {"sent_drive_thru": None}
            self.stale_notice_order = None
            self.stale_checkpoint_read = True
        return status, response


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


def handoff_labels(client, order, parcel):
    state = client.call(f"fulfillment/orders/{order}/custody", headers={"X-BrickVault-Handoff-Labels": "1"})
    row, = [row for row in state["parcels"] if row["id"] == parcel]
    return row["packVersion"], row["handoffLabels"]


def handoff_confirmation(client, order, parcel, tracking):
    version, labels = handoff_labels(client, order, parcel)
    label, = [label for label in labels if label["trackingNumber"] == tracking]
    return dict(postageDocumentId=label["documentId"], expectedPackVersion=version)


def prepare_parcel(client, order_id, parcel_id, *, long_tracking=False, tracking_number=None):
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
    tracking = tracking_number or ("TRAIN-" + parcel_id + ("-TRAINING" * 9 if long_tracking else ""))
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


def assert_drive_thru_wire(store, order_id, expected_tracking, *, lost_response=False):
    with store.lock:
        events = [event.copy() for event in store.shipping_wire if event["orderId"] == order_id]
    posted, = [event for event in events if event["method"] == "POST"]
    assert posted["path"] == f"/api/store/v1/orders/{order_id}/drive_thru"
    assert posted["ifMatch"] and posted["body"] is None and not posted["bodyPresent"]
    assert (posted["httpStatus"], posted["metaCode"]) == ((None, None) if lost_response else (200, 200))
    prior = [row for row in events[:events.index(posted)] if row["action"] == "read" and row["httpStatus"] == 200]
    assert prior and (prior[-1]["tracking"], prior[-1]["orderStatus"], prior[-1]["sentDriveThru"]) == (
        expected_tracking, "SHIPPED", False)
    after = [row for row in events[events.index(posted)+1:] if row["action"] == "read" and row["httpStatus"] == 200]
    assert any((row["tracking"], row["orderStatus"], row["sentDriveThru"]) == (expected_tracking,"SHIPPED",True)
               for row in after)


def qualify_shipping_workbench(lab, port, browser_type, run_tests, *, include_recovery=False, additional_only=False):
    from concurrent.futures import ThreadPoolExecutor
    from unittest.mock import patch
    from time import monotonic, sleep
    from verify_focused import isolated_instance
    from verify_fulfillment_custody import qualify_custody
    from verify_publication import operator, simulator, writes

    store = ShippingQualificationStore()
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
            tracking.append(prepare_parcel(client, order, parcel, long_tracking=True))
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

        def wait(client, order, predicate, *, journal_matches=None):
            deadline = monotonic() + 65
            while True:
                evidence = client.call(f"fulfillment/orders/{order}/dispatch")
                if predicate(evidence["steps"]) and (journal_matches is None or journal_matches(evidence["events"])):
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
            def drive_thru(rows):
                shared, = [r for r in rows if r["kind"] == "drive-thru"]
                return shared

            prefix = f"/api/store/v1/orders/{order}"
            def order_writes():
                return [row for row in writes(store) if row[1].startswith(prefix)]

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
            def recover_and_repack():
                # The incompatible description invalidated the second parcel's pick. Even after
                # the accepted terms match again, its stock needs a physical return and fresh verification.
                path=f"fulfillment/orders/{order}/custody"
                def move(action, **fields):
                    state=client.call(path)
                    return client.call(path+"/commands","POST",dict(commandId=str(uuid4()),expectedOrderRevision=state["orderRevision"],
                                expectedVersion=state["version"],action=action,**fields),expected=(200,201))
                held,=[b for b in client.call(path)["balances"] if b["state"]=="recovery"]
                identity=("inventoryId","positionId","binCode","itemNumber","colorId","condition")
                move("recover",**{k:held[k] for k in (*identity,"pickId","parcelId","parcelLabel","toteCode","quantity")},
                     sourceState="recovery",inspection="sellable",reason="Restored original fictional order line",
                     evidence="Inspected the exact boxed train and physically returned it to its source bin")
                source,=client.call(path)["sources"]
                selected={k:source[k] for k in identity}
                pick=move("pick",**selected,quantity=1,toteCode=held["toteCode"])
                move("pack",**selected,quantity=1,toteCode=held["toteCode"],pickId=pick["entityId"],
                     parcelId=held["parcelId"],parcelLabel=held["parcelLabel"])
            if index == 0:
                amend(order,2,2,expected=("unchanged",1))
                remote_version(1)
                with store.lock:
                    store.shipping_orders[order]["shipping"]["tracking_no"] = None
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
                recover_and_repack()
                current=client.call(f"fulfillment/orders/{order}/dispatch")
                decide(tracking_state(current["steps"],tracking[0]),"inspect")
                result=wait(client,order,lambda rows:tracking_state(rows,tracking[0])["reason"]=="drained_without_requested_value")
                first=tracking_state(result["steps"],tracking[0])
                assert first["canApproveCurrent"] and not first["canRetry"] and first["observedTracking"]==""
                assert status(result["steps"])["state"]=="pending" and not status(result["steps"])["canApproveCurrent"]
                parcels=client.call(f"fulfillment/orders/{order}/custody")["parcels"]
                assert len(parcels)==2 and sum(p["handoffEventId"] is not None for p in parcels)==1
                assert sum(p["packedQuantity"] for p in parcels if p["handoffEventId"] is None)==1
                store.inject("drop")
                partial=decide(first,"approve-current","Verified the handed parcel and its original destination against the amended order")
                result=wait(client,order,lambda rows:tracking_state(rows,tracking[0])["state"]=="confirmed")
                assert tracking_state(result["steps"],tracking[0])["reason"]=="observed_converged"
                assert status(result["steps"])["state"]=="pending" and len(writes(store))==1 and store.shipping_orders[order]["status"]=="PAID"
                assert any(e["approvalCommandId"]==partial["commandId"] and e["approvedOrderRevision"]==4
                           and e["approvedBasis"]==first["reviewBasis"] for e in result["events"])
                # The second handoff must not overwrite an unrelated value returned by the provider.
                store.override_shipping_readback(order, tracking_no="FOREIGN-TRACKING")
                return
            combined = ", ".join(tracking)
            assert len(combined)>150 and all(len(value)<=150 for value in tracking)
            result = wait(client,order,lambda rows:tracking_state(rows,tracking[1])["state"] == "review")
            second = tracking_state(result["steps"],tracking[1])
            assert second["reason"] == "tracking_changed" and len(order_writes()) == 1
            assert not second["canRetry"] and second["expectedTracking"] == combined
            store.override_shipping_readback(order,tracking_no="FOREIGN-" + "X"*65536)
            before_version=second["version"]
            decide(second,"inspect")
            result=wait(client,order,lambda rows:tracking_state(rows,tracking[1])["version"]>before_version
                        and tracking_state(rows,tracking[1])["state"]=="review")
            second=tracking_state(result["steps"],tracking[1])
            assert not second["canRetry"] and len(order_writes())==1
            for malformed in ({"tracking_missing":True},{"tracking_no":42}):
                store.override_shipping_readback(order,**malformed)
                previous_version=second["version"]
                decide(second,"inspect")
                result=wait(client,order,lambda rows:tracking_state(rows,tracking[1])["version"]>previous_version
                            and tracking_state(rows,tracking[1])["reason"]=="remote_order_unreadable")
                second=tracking_state(result["steps"],tracking[1])
                assert second["state"]=="review" and not second["canRetry"] and len(order_writes())==1
            store.override_shipping_readback(order)
            decide(second,"inspect")
            result = wait(client,order,lambda rows:tracking_state(rows,tracking[1])["canRetry"])
            second = tracking_state(result["steps"],tracking[1])
            store.inject_shipping(order,"tracking","truncate-tracking-readback")
            decide(second,"retry")
            result = wait(client,order,lambda rows:tracking_state(rows,tracking[1])["state"] == "review")
            second = tracking_state(result["steps"],tracking[1])
            assert second["observedTracking"] == combined[:-1] and not second["canRetry"]
            assert store.shipping_orders[order]["status"] == "PAID"
            assert order_writes() == [
                ("PUT",prefix,{"shipping":{"tracking_no":tracking[0]}}),
                ("PUT",prefix,{"shipping":{"tracking_no":combined}}),
            ]
            store.override_shipping_readback(order)
            decide(second,"inspect")
            result = wait(client,order,lambda rows:tracking_state(rows,tracking[1])["state"] == "confirmed"
                          and status(rows)["reason"] == "order_requires_review")
            # A legitimate local amendment changed the first parcelÃ¢â‚¬â„¢s status authority. A second
            # amendment that the collector has not seen must still block a freshly approved send.
            initial = status(result["steps"])
            assert initial["canApproveCurrent"] and not initial["canRetry"]
            with store.lock:
                address = store.shipping_orders[order]["shipping"]["address"]
                address["full"] = "Changed fictional destination"
            remote_version(6)
            original_approval=decide(initial,"approve-current","Verified both handoffs against the first reviewed manifest")
            result = wait(client,order,lambda rows:status(rows)["reason"] == "remote_order_changed")
            assert len(order_writes()) == 2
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
            store.inject_shipping(order,"status","reject")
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
            assert tracking_state(result["steps"],tracking[1])["state"] == "confirmed"
            assert status(result["steps"])["reason"] == "provider_rejected"
            status_body = {"field":"status","value":"SHIPPED"}
            assert order_writes()[2:] == [("PUT",prefix+"/status",status_body)]
            store.omit_notice_after_stale_checkpoint(order)
            store.inject_shipping(order,"drive-thru","drop-drive-thru-with-stale-readback")
            decide(status(result["steps"]),"retry")
            expected_writes = [
                ("PUT",prefix,{"shipping":{"tracking_no":tracking[0]}}),
                ("PUT",prefix,{"shipping":{"tracking_no":combined}}),
                ("PUT",prefix+"/status",status_body),
                ("PUT",prefix+"/status",status_body),
                ("POST",prefix+"/drive_thru",None),
            ]
            # The checkpoint proves a complete stale read remained unsettled.
            # Neither a stale false marker nor a missing one permits another send.
            result = wait(client,order,lambda rows:status(rows)["state"] == "confirmed"
                          and drive_thru(rows)["state"] == "review"
                          and drive_thru(rows)["reason"] == "drive_thru_flag_unknown"
                          and drive_thru(rows)["observedDriveThru"] is None)
            notice = drive_thru(result["steps"])
            assert any(e["stepId"] == notice["id"] and e["state"] == "verify"
                       and e["reason"] == "write_outcome_unknown" and e["notice"] == "outcome_unknown"
                       for e in result["events"])
            with store.lock:
                assert store.stale_checkpoint_read and order in store.unsettled_shipping
                assert store.shipping_orders[order]["status"] == "SHIPPED"
                assert store.shipping_orders[order]["shipping"]["tracking_no"] == combined
                assert store.shipping_orders[order]["sent_drive_thru"] is True
            assert not notice["canRetry"] and order_writes() == expected_writes
            from runtime import start, stop
            stop(instance)
            start(instance)
            assert order_writes() == expected_writes
            # Deliberately advance the remote view between the header and item
            # reads. The changed token must fence this inspection as well.
            store.clear_notice_during_items_read(order)
            decide(notice,"inspect")
            result = wait(client,order,lambda rows:drive_thru(rows)["state"] == "review"
                          and drive_thru(rows)["reason"] == "remote_order_changed")
            split = drive_thru(result["steps"])
            assert split["observedDriveThru"] is None and not split["canRetry"] and order_writes() == expected_writes
            decide(split,"inspect")
            result = wait(client,order,lambda rows:drive_thru(rows)["state"] == "confirmed")
            assert drive_thru(result["steps"])["observedDriveThru"] is True
            assert drive_thru(result["steps"])["notice"] == "provider_marked_sent" and order_writes() == expected_writes
            assert_drive_thru_wire(store, order, combined, lost_response=True)
            if run_tests:
                run_tests(instance,"fulfillment-dispatch-complete")
                assert order_writes() == expected_writes
            operator(instance, "disable-publication")
        def additional_shipments(client, ship_one, submit):
            operator(instance, "configure-publication", "--simulator-port", str(sim))
            def complete_for(parcels):
                return lambda rows: len(rows) == parcels+2 and all(row["state"]=="confirmed" for row in rows)
            def shared(result, kind):
                step,=[row for row in result["steps"] if row["kind"]==kind]
                return step
            def assert_queue(order, provider_status, action, queue):
                identifier=str(order)
                row=client.call(f"fulfillment/orders/{order}")["order"]
                assert (row["providerStatus"],row["nextAction"])==(provider_status,action),row
                for choice in ("ready","review","closed"):
                    entries=client.call(f"fulfillment/orders?filter={choice}")["orders"]
                    assert (identifier in [entry["orderId"] for entry in entries])==(choice==queue)
            def remote_writes(order):
                return [row for row in writes(store) if row[1].startswith(f"/api/store/v1/orders/{order}")]
            def approve(step, order):
                body=dict(commandId=str(uuid4()),orderId=str(order),stepId=step["id"],expectedVersion=step["version"],
                          expectedBasis=step["reviewBasis"],action="approve-current",
                          reason="I verified the new physical handoff against every parcel in the amended fictional order")
                assert client.call("fulfillment/dispatch-reviews","POST",body)==client.call("fulfillment/dispatch-reviews","POST",body)

            def assert_lost_status(order,result):
                status_step=shared(result,"status")
                assert status_step["reason"]=="observed_converged" and status_step["observedStatus"]=="SHIPPED"
                unknown,=[e for e in result["events"] if e["stepId"]==status_step["id"] and e["reason"]=="write_outcome_unknown"]
                assert unknown["httpStatus"] is None
                with store.lock:
                    lost,=[e for e in store.shipping_wire if e["orderId"]==order and e["method"]=="PUT" and e["action"]=="status"]
                assert lost["httpStatus"] is None and lost["body"]=={"field":"status","value":"SHIPPED"}
            store.inject_shipping(71062,"status","drop-status-and-hold-confirmation" if additional_only else "drop")
            single=ship_one(71062,prepare_parcel)
            if additional_only:
                blind=wait(client,71062,lambda rows:any(r["kind"]=="status" and r["reason"]=="write_outcome_unknown" for r in rows))
                assert shared(blind,"drive-thru")["state"]=="pending"
                assert not any(r["kind"]=="status" and r["state"]=="confirmed" for r in blind["steps"])
                submit(71062,2,1,"SHIPPED",shipped_evidence="commissioned")
                assert instance.sql("""
                    SELECT count(*)=1 AND bool_and(s.confirmed_event_id IS NULL AND e.reason='write_outcome_unknown')
                    FROM brickvault.fulfillment_shipped_revisions s
                    JOIN brickvault.fulfillment_dispatch_events e ON e.event_id=s.status_event_id
                    WHERE s.order_id=71062 AND s.revision=2
                """)=="t"
                assert len(remote_writes(71062))==2
                store.release_shipping_confirmation(71062)
            result=wait(client,71062,complete_for(1))
            assert_lost_status(71062,result)
            notice,=[row for row in result["steps"] if row["kind"]=="drive-thru"]
            assert notice["notice"]=="provider_marked_sent" and notice["observedDriveThru"] is True
            accepted,=[e for e in result["events"] if e["stepId"]==notice["id"] and e["notice"]=="provider_accepted"]
            assert accepted["httpStatus"]==200 and accepted["observedDriveThru"] is None
            assert_drive_thru_wire(store,71062,single)
            single_prefix="/api/store/v1/orders/71062"
            original_writes=remote_writes(71062)
            assert [path for _,path,_ in original_writes]==[single_prefix,single_prefix+"/status",single_prefix+"/drive_thru"]
            original_status=shared(result,"status")
            original_status_event=next(e for e in result["events"] if e["stepId"]==original_status["id"] and e["state"]=="confirmed")
            original_notice_event=next(e for e in result["events"] if e["stepId"]==notice["id"] and e["state"]=="confirmed")
            assert original_status_event["evidenceOrderRevision"]==(2 if additional_only else 1)

            if not additional_only:
                submit(71062,2,1,"SHIPPED",shipped_evidence="commissioned")
                recollected=wait(client,71062,complete_for(1),journal_matches=lambda events:any(
                    e["stepId"]==original_status["id"] and e["state"]=="confirmed" and e["evidenceOrderRevision"]==2
                    for e in events))
                assert shared(recollected,"status")["id"]==original_status["id"]
            assert remote_writes(71062)==original_writes
            assert_queue(71062,"SHIPPED","closed","closed")

            foreign_paid=submit(71062,3,2,"PAID",shipped_evidence="different-store",expected=("review",2))
            assert (foreign_paid["reason"],foreign_paid["stage"])==("shipment-store-unverified","coherence")
            assert_queue(71062,"SHIPPED","review-contents","review")
            assert client.call("fulfillment/orders/71062/custody")["sources"]==[]
            assert remote_writes(71062)==original_writes
            submit(71062,3,2,"PAID",shipped_evidence="commissioned")
            assert_queue(71062,"PAID","pick","ready")
            sources=client.call("fulfillment/orders/71062/custody")["sources"]
            assert sources and sum(source["quantity"] for source in sources)==1
            reopening=client.call("fulfillment/orders/71062/dispatch")
            waiting=shared(reopening,"status")
            assert waiting["id"]==original_status["id"] and waiting["state"]=="pending"
            assert waiting["reason"]=="shipment_manifest_changed" and remote_writes(71062)==original_writes
            appended=ship_one(71062,prepare_parcel,new_quantity=None)
            amended=f"{single}, {appended}"
            ready=wait(client,71062,lambda rows:any(r["kind"]=="status" and r["state"]=="review" and r["canApproveCurrent"] for r in rows))
            status=shared(ready,"status")
            assert status["expectedTracking"]==amended
            assert remote_writes(71062)==original_writes+[("PUT",single_prefix,{"shipping":{"tracking_no":amended}})]
            approve(status,71062)
            completed=wait(client,71062,complete_for(2))
            final_status=shared(completed,"status")
            assert final_status["id"]==original_status["id"]
            final_event=next(e for e in completed["events"] if e["stepId"]==final_status["id"] and e["state"]=="confirmed")
            assert final_event["evidenceOrderRevision"]==3 and final_event["evidenceBasis"]!=original_status_event["evidenceBasis"]
            assert original_status_event in completed["events"] and original_notice_event in completed["events"]
            assert shared(completed,"drive-thru")["id"]==notice["id"]
            assert remote_writes(71062)==original_writes+[
                ("PUT",single_prefix,{"shipping":{"tracking_no":amended}}),
                ("PUT",single_prefix+"/status",{"field":"status","value":"SHIPPED"})]
            reopened_writes=remote_writes(71062)
            submit(71062,4,2,"SHIPPED",shipped_evidence="commissioned")
            wait(client,71062,complete_for(2),journal_matches=lambda events:any(
                e["stepId"]==final_status["id"] and e["state"]=="confirmed" and e["evidenceOrderRevision"]==4
                for e in events))
            assert_queue(71062,"SHIPPED","closed","closed")
            assert remote_writes(71062)==reopened_writes

            common="SHARED-TRAINING-TRACK"
            def same_tracking(station,order,parcel):
                return prepare_parcel(station,order,parcel,tracking_number=common)
            ship_one(71064,same_tracking,new_quantity=2)
            partial=wait(client,71064,lambda rows:any(row["kind"]=="tracking" and row["state"]=="confirmed" for row in rows))
            assert shared(partial,"status")["state"]=="pending" and shared(partial,"drive-thru")["state"]=="pending"
            shared_prefix="/api/store/v1/orders/71064"
            assert remote_writes(71064)==[("PUT",shared_prefix,{"shipping":{"tracking_no":common}})]
            store.inject_shipping(71064,"status","drop")
            ship_one(71064,same_tracking,new_quantity=None)
            shared_order=wait(client,71064,complete_for(2))
            assert_lost_status(71064,shared_order)
            a,b=[r for r in shared_order["steps"] if r["kind"]=="tracking"]
            assert a["parcelId"]!=b["parcelId"] and a["handoffId"]!=b["handoffId"]
            assert all((r["trackingNumber"],r["expectedTracking"],r["observedTracking"])==(common,common,common) for r in (a,b))
            assert b["reason"]=="observed_converged"
            labels=[d for d in client.call("fulfillment/orders/71064/shipping")["documents"] if d["postageId"]]
            assert len(labels)==2 and len({d["postageId"] for d in labels})==2
            assert {d["parcelId"] for d in labels}=={a["parcelId"],b["parcelId"]}
            assert all(d["trackingNumber"]==common for d in labels)
            assert [path for _,path,_ in remote_writes(71064)]==[shared_prefix,shared_prefix+"/status",shared_prefix+"/drive_thru"]
            assert_drive_thru_wire(store,71064,common)
            before_foreign=remote_writes(71064)
            submit(71064,2,2,"SHIPPED",shipped_evidence="different-store")
            submit(71064,3,3,"PAID")
            foreign_order=client.call("fulfillment/orders/71064")["order"]
            assert foreign_order["review"] and foreign_order["nextAction"] not in ("pick","closed")
            assert client.call("fulfillment/orders/71064/custody")["sources"]==[]
            assert remote_writes(71064)==before_foreign

            def externally_marked(tracking_number):
                # This represents an authoritative provider state that pre-dates the station handoff.
                with store.lock:
                    order=store.shipping_orders[71063]
                    order["shipping"]["tracking_no"]=tracking_number
                    order["status"]="SHIPPED"
                    order["sent_drive_thru"]=True
            ship_one(71063,prepare_parcel,externally_marked)
            already=wait(client,71063,complete_for(1))
            notice,=[row for row in already["steps"] if row["kind"]=="drive-thru"]
            assert notice["notice"]=="provider_marked_sent" and notice["observedDriveThru"] is True
            assert not remote_writes(71063)
            assert remote_writes(71064)==before_foreign

            submit(71065,1,1,"SHIPPED",notified=True)
            assert_queue(71065,"SHIPPED","review-handoff","review")
            assert client.call("fulfillment/orders/71065/dispatch")["steps"]==[]
            assert client.call("fulfillment/orders/71065/custody")["sources"]==[]
            assert not remote_writes(71065)
            order_id=71066
            applied,release=store.defer_status_reply(order_id)
            tracking_number=ship_one(order_id,prepare_parcel)
            request_id=str(uuid4())
            try:
                assert applied.wait(45), "The provider never applied the deferred status PUT."
                with store.lock:
                    assert store.shipping_orders[order_id]["status"]=="SHIPPED"
                # The collector must wait on the real status-outcome fence.  Its
                # intake cannot publish a permanent unverified successor mid-ACK.
                collected=executor.submit(submit,order_id,2,1,"SHIPPED",
                                          shipped_evidence="commissioned",request_id=request_id)
                until=monotonic()+7
                while monotonic()<until:
                    if instance.sql("SELECT EXISTS(SELECT FROM pg_locks WHERE locktype='advisory' AND classid=471139 AND objid=65 AND NOT granted)")=="t":
                        break
                    assert not collected.done(), "Collection completed before the status reply."
                    sleep(0.1)
                else:
                    raise AssertionError("No collector waited for the status outcome.")
                assert instance.sql(f"SELECT NOT EXISTS(SELECT FROM brickvault.sim_order_read_requests WHERE id='{request_id}')")=="t"
                assert len(remote_writes(order_id))==2
            finally:
                release.set()
            accepted_request_id=str(UUID(collected.result(timeout=45)["id"]))
            settled=wait(client,order_id,complete_for(1))
            assert shared(settled,"drive-thru")["notice"]=="provider_marked_sent"
            assert_queue(order_id,"SHIPPED","closed","closed")
            assert_drive_thru_wire(store,order_id,tracking_number)
            assert instance.sql(f"""
                SELECT count(*)=1 AND bool_and(e.reason='write_acknowledged' AND e.recorded_at<q.started_at)
                FROM brickvault.fulfillment_shipped_revisions r
                JOIN brickvault.fulfillment_dispatch_events e ON e.event_id=r.status_event_id
                JOIN brickvault.sim_order_revisions o USING(order_id,revision)
                JOIN brickvault.sim_order_read_requests q ON q.id=o.request_id
                WHERE q.id='{accepted_request_id}' AND r.order_id={order_id} AND r.revision=2
            """)=="t"
            operator(instance,"disable-publication")

        qualify_custody(instance,browser_type,prepare,before_pick=before_pick,after_handoff=handed,
                        restock_store=(store,sim),qualify_additional_shipments=additional_shipments,
                        additional_only=additional_only)
        if additional_only:
            print("Commissioned intake-first SHIPPED, reopened work, shared tracking and foreign dispatch holds passed.", flush=True)
            return
        assert instance.sql("""
            SELECT has_table_privilege('bv_api','brickvault.fulfillment_dispatch_approvals','INSERT')
              AND NOT has_any_column_privilege('bv_worker','brickvault.fulfillment_dispatch_approvals','INSERT,UPDATE')
              AND NOT has_table_privilege('bv_worker','brickvault.fulfillment_dispatch_approvals','DELETE,TRUNCATE')
              AND NOT has_column_privilege('bv_worker','brickvault.fulfillment_dispatch_events','command_id','INSERT')
              AND NOT has_column_privilege('bv_worker','brickvault.fulfillment_dispatch_events','operator_reason','INSERT')
              AND NOT has_any_column_privilege('bv_api','brickvault.fulfillment_dispatch_approvals','UPDATE')
              AND NOT has_table_privilege('bv_api','brickvault.fulfillment_dispatch_approvals','DELETE,TRUNCATE')
              AND (SELECT count(*)=3 FROM brickvault.fulfillment_dispatch_approvals WHERE order_id=71060)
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
            second_orders = {number: client.call(f"fulfillment/orders/{number}/dispatch") for number in (71062,71063,71064,71065)}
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
                assert {number: current.call(f"fulfillment/orders/{number}/dispatch") for number in second_orders} == second_orders
                assert current.call("fulfillment/refund-reviews","POST",cmd) == receipt
                denied(recovered,"publish-simulator","--simulator-port",str(sim))
                confirmed, = [d for d in original["shipping"]["documents"] if d["postageId"] and d["trackingNumber"]==tracking[1]]
                assert fetch_document(current,route+"documents/"+confirmed["id"]+"/label")[0] == label_pdf()
            finally:
                stop(recovered)
        print("Printed documents, tracked parcels, authoritative Drive Thru readback, single-step retry and separate refund evidence passed.", flush=True)
