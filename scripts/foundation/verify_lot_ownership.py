"""Qualify dated simulator lot ownership through the installed collectors and signed-in Workbench."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from inventory_simulator import BOXED, LOOSE, SimulatedStore, running_simulator
from order_simulator import SimulatedOrders, store_sale
from recovery import activate, backup, restore, row_signatures
from runtime import start, stop
from verify_market_observations import observe
from verify_order_discovery import scan
from verify_order_revisions import collect
from verify_pooled_offers import CAPABILITIES, FULL_SET, checked_purchases, record_examples


LOTS = "marketplace/lot-ownership"
STOCK = ("offers", "offer_backing", "purchases", "deliveries", "placements", "current_offer_backing",
         "current_placement_stock", "current_build_holds", "stock_build_hold_releases", "draft_backing_withdrawals")


def signed_in(browser, instance):
    client = browser(instance)
    client.login((instance.path / "owner-login.txt").read_text().splitlines()[1])
    return client


def selection(client, lot, offer):
    return client.call(f"{LOTS}?inventoryId={lot}&offerId={offer}")


def command(page, offer, contents):
    return {"commandId": str(uuid4()), "sweepId": page["sweepId"], "inventoryId": page["inventoryId"],
            "offerId": offer, "selectionToken": page["selectionToken"], "setContents": contents,
            "reason": "Compared this observed lot with the inspected training set."}


def order_lines(client, order, revision=1):
    page = client.call(f"marketplace/orders/{order}/revisions/{revision}/lot-ownership")
    return {row["inventoryId"]: row for row in page["lines"]}


def resolve(client, order, row):
    body = {"commandId": str(uuid4()), "orderId": str(order), "revision": 1,
            "inventoryId": row["inventoryId"], "selectionToken": row["selectionToken"]}
    receipt = client.call(LOTS + "/resolve", "POST", body, expected=(200, 201))
    assert client.call(LOTS + "/resolve", "POST", body) == receipt
    return body, receipt


def stock_signatures(instance):
    return row_signatures(instance, instance.database, STOCK)


def check_draft_authority(client, binding, purchase):
    share = next(row for row in binding["offer"]["backing"] if row["purchaseId"] == purchase["id"])
    attempt = {"commandId": str(uuid4()), "purchaseId": purchase["id"], "expectedRevision": purchase["revision"],
               "offerId": binding["offerId"], "positionId": share["positionId"], "locationId": share["locationId"],
               "confirmedLocationCode": share["locationCode"], "quantity": 1,
               "expectedTotalOfferBackedQuantity": binding["offer"]["backedQuantity"], "reason": "Check draft authority"}
    refused = client.call("inventory/draft-backing-withdrawals", "POST", attempt, headers=CAPABILITIES, expected=409)
    assert refused["code"] == "draft_backing_authority_unverified", refused


def bind_boxed(instance, client, observer, full, loose):
    store = SimulatedStore()
    with running_simulator(store) as port:
        assert observe(instance, port, str(uuid4()))["status"] == "complete"
        listed = selection(client, "41001", full)
        assert listed["lot"]["description"] == BOXED and listed["offer"]["setContents"] == FULL_SET
        assert listed["offer"]["unitPriceMinor"] == 4900 and listed["offer"]["priceScaleVerified"]
        stale = command(listed, full, FULL_SET)
        store.change("S", available=False)
        assert observe(instance, port, str(uuid4()))["status"] == "incomplete"
        assert client.call(LOTS + "/bind", "POST", stale, expected=409)["code"] == "lot_ownership_stale"
        store.change("S", available=True)
        assert observe(instance, port, str(uuid4()))["status"] == "complete"
        assert client.call(LOTS + "/bind", "POST", stale, expected=409)["code"] == "lot_ownership_stale"

    wrong = selection(client, "41001", loose)
    refused = client.call(LOTS + "/bind", "POST", command(wrong, loose, FULL_SET), expected=409)
    assert refused["code"] == "lot_set_contents_mismatch"
    chosen = selection(client, "41001", full)
    body = command(chosen, full, FULL_SET)
    other = {**body, "commandId": str(uuid4())}
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda args: args[0].call(LOTS + "/bind", "POST", args[1], expected=(200, 201, 409)),
                                  [(client, body), (observer, other)]))
    successful = [(sent, reply) for sent, reply in zip((body, other), responses) if "entityId" in reply]
    (winning, receipt), = successful
    assert any(reply.get("code") in ("lot_ownership_blocked", "lot_ownership_stale") for reply in responses)
    assert client.call(LOTS + "/bind", "POST", winning) == receipt
    conflict = client.call(LOTS + "/bind", "POST", {**winning, "reason": "Different evidence"}, expected=409)
    assert conflict["code"] == "command_mismatch"
    binding, = selection(client, "41001", full)["bindings"]
    assert binding["id"] == receipt["entityId"] and binding["effectiveAt"] and binding["retiredAt"] is None
    assert sorted(row["quantity"] for row in binding["offer"]["backing"]) == [1, 2]
    return winning, receipt, binding


def accept_sale(instance, store, order, *, template=None, sale_time=None, change_description=False,
                boxed_quantity=None, revision=1, status="PAID"):
    header, items = store_sale(template or order, sale_time or datetime.now(timezone.utc))
    for doc in (header, items):
        doc["meta"].update(simulator_order_id=order, simulator_revision=revision)
    if boxed_quantity is not None:
        for batch in items["data"]:
            for line in batch:
                if line["inventory_id"] == 41001:
                    line["quantity"] = boxed_quantity
        items["data"] = [[line for line in batch if line["quantity"]] for batch in items["data"]]
        items["data"] = [batch for batch in items["data"] if batch]
    for doc in (header, items):
        doc["meta"]["simulator_batch_count"] = len(items["data"])
    header["data"].update(status=status, total_count=sum(line["quantity"] for b in items["data"] for line in b),
                          unique_count=sum(map(len, items["data"])))
    header["data"]["order_id"] = order
    if change_description:
        for batch in items["data"]:
            for line in batch:
                if line["inventory_id"] == 41001:
                    line["description"] = "Contents differ from the observed offer"
    store.record(order, filed=False)
    store.set_documents(order, header, items)
    with running_simulator(store) as port:
        scan(instance, port, str(uuid4()))
        return collect(instance, port, order_id=order)


def check_demand(client, order, lot, quantity, *, cancelled=False):
    page = client.call(f"marketplace/orders/{order}/customer-demand")
    line, = [line for line in page["lines"] if line["inventoryId"] == lot]
    assert line["status"] == ("cancelled" if cancelled else "active"), line
    assert (line["quantity"], line["backedQuantity"], line["shortfallQuantity"]) == (quantity, quantity, 0), line
    assert sum(source["buyerReservedQuantity"] for source in line["positions"]) == quantity
    return line


def cancel_sale(instance, client, store, order, lot):
    # Preserve original sale time, line terms and other lots on the accepted cancellation.
    header, items = deepcopy(store.documents[order])
    revision = header["meta"]["simulator_revision"] + 1
    for doc in (header, items):
        doc["meta"]["simulator_revision"] = revision
    header["data"]["status"] = "CANCELLED"
    store.set_documents(order, header, items)
    with running_simulator(store) as port:
        assert collect(instance, port, order_id=order)["status"] == "accepted"
    return check_demand(client, order, lot, 0, cancelled=True)


def exercise(instance, client, observer, run_tests):
    examples = record_examples(client, observer)
    _, full_receipt, _, loose = examples
    full = full_receipt["entityId"]
    first, second, _ = checked_purchases(client, examples)
    before = stock_signatures(instance)
    assert before["current_build_holds"]["rows"] and before["current_offer_backing"]["rows"] == 3
    type(client)(instance).call(f"{LOTS}?inventoryId=41001", expected=401)
    winning, receipt, binding = bind_boxed(instance, client, observer, full, loose)
    check_draft_authority(client, binding, first)

    orders = SimulatedOrders()
    with running_simulator(orders) as port:
        scan(instance, port, str(uuid4()))
        collect(instance, port, order_id=71001)
    old = order_lines(client, 71001)["41001"]
    assert old["state"] == "review" and old["reason"] == "no_historical_binding"
    resolve(client, 71001, old)
    assert accept_sale(instance, orders, 71011)["status"] == "accepted"
    new = order_lines(client, 71011)
    assert new["41001"]["state"] == "ready" and new["41003"]["state"] == "review"
    assert new["41001"]["binding"]["id"] == binding["id"]
    active_boxed = check_demand(client, 71011, "41001", 2)
    assert active_boxed["offerId"] == full and active_boxed["bindingId"] == binding["id"]
    assert accept_sale(instance, orders, 71013, template=71011, change_description=True)["status"] == "accepted"
    changed_terms = order_lines(client, 71013)["41001"]
    assert changed_terms["state"] == "review" and changed_terms["reason"] == "order_lot_mismatch"
    assert accept_sale(instance, orders, 71014, template=71011,
                       sale_time=datetime.now(timezone.utc) + timedelta(days=1))["status"] == "accepted"
    assert order_lines(client, 71014)["41001"]["reason"] == "order_time_unverified"
    initial_sale_time = datetime.now(timezone.utc)
    for order, quantity in ((71015, 0), (71017, 1)):
        assert accept_sale(instance, orders, order, template=71011, sale_time=initial_sale_time,
                           boxed_quantity=quantity)["status"] == "accepted"
    assert "41001" not in order_lines(client, 71015)
    assert order_lines(client, 71017)["41001"]["state"] == "ready"
    check_demand(client, 71017, "41001", 1)
    cancel_sale(instance, client, orders, 71017, "41001")
    assert check_demand(client, 71011, "41001", 2)["eventId"] == active_boxed["eventId"]
    before_ownership = stock_signatures(instance)
    run_tests(instance, "lot-ownership")
    assert stock_signatures(instance) == before_ownership
    full_history, = selection(client, "41001", full)["bindings"]
    loose_history, = selection(client, "41002", loose)["bindings"]
    assert full_history["id"] == binding["id"] and full_history["retiredAt"] is not None
    assert loose_history["lot"]["description"] == LOOSE and loose_history["retiredAt"] is None

    # A new or increased line after retirement cannot borrow the original order date.
    for order, quantity in ((71015, 1), (71017, 2)):
        first_change = 3 if order == 71017 else 2
        for revision, status in ((first_change, "PAID"), (first_change + 1, "SHIPPED")):
            assert accept_sale(instance, orders, order, template=71011, sale_time=initial_sale_time,
                               boxed_quantity=quantity, revision=revision, status=status)["status"] == "accepted"
            changed = order_lines(client, order, revision)["41001"]
            assert (changed["state"], changed["reason"]) == ("review", "amendment_time_unverified"), changed
    assert order_lines(client, 71017)["41001"]["state"] == "ready"
    assert client.call("receiving/pooled-offers", "POST", examples[0], headers=CAPABILITIES) == full_receipt

    saved = order_lines(client, 71011)
    matched = saved["41001"]
    assert matched["state"] == "resolved" and matched["resolution"]["bindingId"] == binding["id"]
    assert sorted((row["locationCode"], row["quantity"]) for row in matched["resolution"]["backing"]) == [
        ("TRAIN-A", 1), ("TRAIN-B", 2)]
    assert len({row["purchaseId"] for row in matched["resolution"]["backing"]}) == 2
    assert all(row["deliveryId"] and row["positionId"] for row in matched["resolution"]["backing"])
    assert saved["41003"]["state"] == "review" and saved["41003"]["resolution"]["state"] == "review"
    wrong_history = selection(client, "41001", loose)
    assert "lot_has_other_owner" in wrong_history["reasons"]

    # A later sale of the loose set belongs to its own offer. The retired boxed offer covers no new sale.
    assert accept_sale(instance, orders, 71012)["status"] == "accepted"
    twins = order_lines(client, 71012)
    assert twins["41001"]["state"] == "review" and twins["41002"]["state"] == "ready"
    assert twins["41002"]["binding"]["offerId"] == loose
    active_loose = check_demand(client, 71012, "41002", 1)
    assert active_loose["offerId"] == loose and [p["locationCode"] for p in active_loose["positions"]] == ["TRAIN-C"]
    resolved_body, resolved_receipt = resolve(client, 71012, twins["41002"])
    linked = order_lines(client, 71012)["41002"]["resolution"]
    assert [(share["locationCode"], share["quantity"]) for share in linked["backing"]] == [("TRAIN-C", 1)]
    cancel_sale(instance, client, orders, 71012, "41002")
    cancel_sale(instance, client, orders, 71011, "41001")
    assert order_lines(client, 71011)["41001"]["resolution"] == matched["resolution"]
    assert order_lines(client, 71012)["41002"]["resolution"] == linked
    assert stock_signatures(instance) == before
    check_draft_authority(client, full_history, first)

    # Move real fixture backing afterwards. The saved resolution must retain its original bin positions.
    shares = {row["locationCode"]: row for row in binding["offer"]["backing"]}
    source, dest = shares["TRAIN-A"], shares["TRAIN-B"]
    move = {"commandId": str(uuid4()), "purchaseId": first["id"], "expectedRevision": first["revision"],
            "sourcePlacementId": source["positionId"], "sourceLocationId": source["locationId"],
            "confirmedSourceLocationCode": "TRAIN-A", "destinationLocationId": dest["locationId"],
            "confirmedDestinationLocationCode": "TRAIN-B", "quantity": 1, "reason": "Move the witnessed training set",
            "backing": [{"offerId": full, "quantity": 1}]}
    client.call("receiving/transfers", "POST", move, headers=CAPABILITIES, expected=(200, 201))
    after_move = stock_signatures(instance)
    assert after_move["current_offer_backing"] != before["current_offer_backing"]
    assert after_move["current_build_holds"] == before["current_build_holds"]
    assert order_lines(client, 71011)["41001"]["resolution"] == matched["resolution"]

    # Confirm a witnessed shortage cannot reduce an offer through the draft-only loss path.
    ctx = dict(purchaseId=second["id"], positionId=dest["positionId"], locationId=dest["locationId"],
               confirmedLocationCode=dest["locationCode"])
    def witness(path, revision, **fields):
        body = dict(commandId=str(uuid4()), expectedRevision=revision, **fields)
        return client.call(path, "POST", body, headers=CAPABILITIES, expected=(200, 201))
    count = witness("receiving/counts", second["revision"], **ctx, countedQuantity=1, reason="One training set counted")
    loc, pos, obs = dest["locationId"], dest["positionId"], count["entityId"]
    case = client.call(f"receiving/bins/{loc}/counts?observationId={obs}")["shortages"][0]["id"]
    review_path = f"receiving/bins/{loc}/positions/{pos}/shortages/{case}/adjustment-review"
    assert client.call(review_path, expected=426)["code"] == "draft_reduction_client_upgrade_required"
    review = client.call(review_path + "?draftEligibility=true")
    assert review["minimumOfferBackingReduction"] == 1 and not review["offers"][0]["draftReductionEligible"]
    loss = dict(expectedRevision=count["revision"], **ctx, caseId=case,
                expectedObservationId=obs,
                reason="Confirm witnessed shortage")
    audit_tables = STOCK + ("stock_loss_postings", "stock_loss_offer_reductions", "commands", "audit")
    before_loss = row_signatures(instance, instance.database, audit_tables)
    for offer, quantity, error in ((str(uuid4()), 1, "stock_loss_offer_reduction_mismatch"),
                                   (full, 2, "stock_loss_offer_reduction_mismatch"),
                                   (full, 1, "offer_reduction_requires_draft")):
        attempt = {**loss, "commandId": str(uuid4()), "offerReductions": [{"offerId": offer, "quantity": quantity}]}
        refused = client.call("receiving/stock-losses", "POST", attempt, headers=CAPABILITIES, expected=409)
        assert refused["code"] == error, refused
    assert row_signatures(instance, instance.database, audit_tables) == before_loss

    # Updating the catalog invalidates fresh matches while frozen evidence remains readable.
    assert accept_sale(instance, orders, 71016, template=71012)["status"] == "accepted"
    assert order_lines(client, 71016)["41002"]["state"] == "ready"
    check_demand(client, 71016, "41002", 1)
    cancel_sale(instance, client, orders, 71016, "41002")
    catalog_id = examples[0]["catalogId"]
    current = next(row for row in client.call("workspace")["catalog"] if row["id"] == catalog_id)
    fields = {k: current[k] for k in ("id", "itemType", "itemNumber", "variant", "colorState", "colorId",
                                       "condition", "completeness", "source", "license", "mapping")}
    witness("catalog", current["revision"], **fields, name="Rechecked training train")
    stale_offer = order_lines(client, 71016)["41002"]
    assert (stale_offer["state"], stale_offer["reason"]) == ("review", "catalog_unverified"), stale_offer
    final_stock = stock_signatures(instance)

    def verify_readback(reader):
        assert order_lines(reader, 71011) == saved
        assert order_lines(reader, 71012)["41002"]["resolution"] == linked
        assert order_lines(reader, 71001)["41001"]["resolution"]["state"] == "review"
        assert reader.call(LOTS + "/bind", "POST", winning) == receipt
        assert reader.call(LOTS + "/resolve", "POST", resolved_body) == resolved_receipt

    return verify_readback, final_stock


def qualify_lot_workspace(lab, port, init, browser, run_tests, *, include_recovery=False):
    source = init(lab / "lot-ownership", lab / "ownership-keys", port)
    archive = lab / "ownership-keys" / "lot-ownership.age"
    try:
        start(source)
        verify_readback, original = exercise(source, signed_in(browser, source), signed_in(browser, source), run_tests)
        stop(source)
        start(source)
        verify_readback(signed_in(browser, source))
        assert stock_signatures(source) == original
        if not include_recovery:
            print("Dated lot ownership, receipt backing, draft eligibility and exact replay after restart passed.", flush=True)
            return
        proof = backup(source, archive)
    finally:
        stop(source)

    restored = init(lab / "restored-ownership", None, port, recipient=source.config["recipient"])
    target = "bv_m2_restored_ownership"
    restored.pg_start()
    try:
        evidence = restore(restored, archive, lab / "ownership-keys" / (source.config["id"] + ".agekey"), target)
        assert evidence["facts"] == proof["facts"]
    finally:
        restored.pg_stop()
    activate(restored, target)
    try:
        start(restored)
        verify_readback(signed_in(browser, restored))
        assert stock_signatures(restored) == original
    finally:
        stop(restored)
    print("Dated lot ownership, receipt backing, draft eligibility, restart and restored replay passed.", flush=True)
