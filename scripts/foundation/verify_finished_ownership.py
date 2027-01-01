"""Qualify finished listing ownership against a built release and disposable simulator."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Barrier
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from inventory_simulator import provider_lot, running_simulator
from order_simulator import SimulatedOrders, order_documents
from publication_simulator import PublicationStore
from recovery import row_signatures
from verify_customer_demand import write
from verify_finished_comparison import (BIN, CONTENTS, FACTS, HEADERS as DRAFT_HEADERS, ITEM, LOT, PRICE,
                                        build_draft, make_id, receive, show_lot)
from verify_focused import isolated_instance
from verify_lot_ownership import LOTS, command as bind_command, signed_in
from verify_market_observations import observe
from verify_management_exports import download
from verify_order_discovery import scan
from verify_order_revisions import collect
from verify_publication import simulator


OWNERSHIP = "finished-drafts/ownership"
OWNERSHIP_HEADER = "X-BrickVault-Finished-Ownership"
HEADERS = {**DRAFT_HEADERS, OWNERSHIP_HEADER: "1", "X-BrickVault-Finished-Dispositions": "1"}
DESCRIPTION = "Original box included. Printed instructions missing."
OTHER_DESCRIPTION = "Box inspected after moving to the stockroom."
ALTERNATE = LOT + 1
RECEIPT_LOT = LOT + 2
STABLE = (*(table for table in FACTS if table != "commands"),
          "project_output_dispositions", "project_output_transfers")


def facts(instance):
    return (row_signatures(instance, instance.database, STABLE),
            instance.sql("SELECT command_id FROM brickvault.jobs ORDER BY command_id"))


def sweep(instance, port):
    result = observe(instance, port, make_id())
    assert result["status"] == "complete" and [s["status"] for s in result["scopes"]] == ["read", "read"], result
    return result["id"]


def decision(draft, sweep_id, *, action="bind", inventory_id=LOT, version=0, description=DESCRIPTION):
    return dict(draft, commandId=make_id(), action=action, expectedDraftVersion=1, expectedOwnershipVersion=version,
                sweepId=sweep_id, inventoryId=str(inventory_id), description=description,
                reason="Inspected exact unit and compared the training listing")


def save(owner, command, expected=(200, 201), *, headers=HEADERS):
    receipt = owner.call(OWNERSHIP, "POST", command, headers=headers, expected=expected)
    if expected == (200, 201):
        assert receipt["kind"] == "finished-ownership" and receipt["entityId"] == command["positionId"], receipt
        assert receipt["revision"] == command["expectedOwnershipVersion"] + 1, receipt
        assert receipt["commandId"] == command["commandId"] and receipt["correlationId"], receipt
    return receipt


def compare(owner, draft, inventory_id=LOT, *, headers=HEADERS, expected=200):
    position, offer = draft["positionId"], draft["offerId"]
    return owner.call(f"finished-drafts/{position}/comparison?offerId={offer}&inventoryId={inventory_id}",
                      headers=headers, expected=expected)


def no_writes(store):
    with store.lock:
        assert store.received_writes == store.pending_writes == 0
        assert store.requests and all(method == "GET" and peer == "127.0.0.1" for method, _, _, peer in store.requests)


def verify_lifecycle(instance, owner, store, port):
    _, draft = build_draft(owner)
    position = draft["positionId"]
    history_url = f"finished-drafts/{position}/ownership"
    show_lot(store, description=DESCRIPTION)
    with store.lock:
        for inventory_id in (ALTERNATE, RECEIPT_LOT):
            store.lots[inventory_id] = dict(provider_lot(inventory_id, ITEM, "Fictional train", DESCRIPTION,
                                                         1, "19.5000", "Y"), provider_scope="Y")
    pre_draft = sweep(instance, port)
    owner.call("finished-drafts", "POST", draft, headers=HEADERS, expected=(200, 201))
    owner.call(history_url, headers=DRAFT_HEADERS, expected=426)
    without_draft = {key: value for key, value in HEADERS.items() if key != "X-BrickVault-Finished-Drafts"}
    owner.call(history_url, headers=without_draft, expected=426)
    empty = owner.call(history_url, headers=HEADERS)
    assert (empty["positionId"], empty["ownershipVersion"], empty["rows"]) == (position, 0, []), empty
    save(owner, decision(draft, pre_draft), 409)

    # A different offer retains identity even after its ordinary ownership is retired.
    contents = dict(setContents=CONTENTS)
    _, purchase, placement = receive(owner, draft["catalogId"], "RECEIPT-OWNERSHIP-1", **contents)
    other_offer = write(owner, "receiving/offers", placement["revision"], purchaseId=purchase,
                        catalogId=draft["catalogId"], currency="USD", unitPriceMinor=PRICE,
                        backing=[dict(placementId=placement["entityId"], quantity=1)], **contents)["entityId"]

    def receipt_candidate(inventory_id):
        return owner.call(f"{LOTS}?inventoryId={inventory_id}&offerId={other_offer}", headers=HEADERS)

    superseded = sweep(instance, port)
    current = sweep(instance, port)
    candidate = receipt_candidate(RECEIPT_LOT)
    assert candidate["reasons"] == [], candidate
    ordinary = owner.call(LOTS + "/bind", "POST", bind_command(candidate, other_offer, CONTENTS),
                          headers=HEADERS, expected=(200, 201))
    save(owner, decision(draft, current, inventory_id=RECEIPT_LOT), 409)
    owner.call(LOTS + "/retire", "POST", dict(commandId=make_id(), bindingId=ordinary["entityId"],
               reason="Retire receipt lot from fictional ownership"), headers=HEADERS, expected=(200, 201))
    save(owner, decision(draft, current, inventory_id=RECEIPT_LOT), 409)

    stable = facts(instance)
    bind = decision(draft, current)
    save(owner, bind, 426, headers=DRAFT_HEADERS)
    save(owner, bind, 426, headers=without_draft)
    for change in (dict(sweepId=superseded), dict(description=OTHER_DESCRIPTION),
                   dict(setContents=dict(includesBox=False, includesInstructions=False)),
                   dict(confirmedLocationCode="WRONG-SHELF"), dict(expectedInspectionVersion=1)):
        save(owner, dict(bind, **change), 409)
    assert owner.call(history_url, headers=HEADERS) == empty
    assert compare(owner, draft, headers=DRAFT_HEADERS)["lot"]["inventoryId"] == str(LOT)
    peer = signed_in(type(owner), instance)
    gate = Barrier(2, timeout=10)

    def duplicate(client):
        gate.wait()
        return save(client, bind)

    with ThreadPoolExecutor(max_workers=2) as pool:
        receipt, replay = pool.map(duplicate, (owner, peer))
    assert replay == receipt == save(owner, bind)
    compare(owner, draft, headers=DRAFT_HEADERS, expected=426)
    compare(owner, draft, ALTERNATE, headers=DRAFT_HEADERS, expected=426)
    save(owner, dict(bind, reason="Changed reason on an already posted ID"), 409)
    active = owner.call(history_url, headers=HEADERS)
    bind_event, = active["rows"]
    assert active["ownershipVersion"] == bind_event["version"] == 1, active
    assert bind_event["command"] == bind and bind_event["correlationId"] == receipt["correlationId"], bind_event
    exported, = [row for row in download(owner, "offers") if row["offer_id"] == draft["offerId"]]
    source, = [row for row in download(owner, "offer-backing") if row["offer_id"] == draft["offerId"]]
    assert exported["simulator_lot_id"] == source["simulator_lot_id"] == str(LOT)
    assert exported["binding_id"] == bind["commandId"] and not exported["origin_purchase_id"]
    assert source["position_id"] == position and source["backed_units"] == "1" and not source["purchase_id"]
    linked = compare(owner, draft)
    assert "offer_already_bound" not in linked["issues"], linked
    active_owner, = linked["owners"]
    assert active_owner["offerId"] == draft["offerId"] and active_owner.get("retiredAt") is None, linked
    alternate = compare(owner, draft, ALTERNATE)
    assert "offer_already_bound" in alternate["issues"], alternate
    save(owner, decision(draft, current, inventory_id=ALTERNATE, version=1), 409)
    owner.call("finished-drafts", "POST", dict(draft, commandId=make_id(), action="withdraw", expectedDraftVersion=1),
               headers=HEADERS, expected=409)

    def refuse_receipt_claim():
        # The publisher must be able to test both IDs after a confirmed create,
        # without reading private project notes or the opening-stock ledger.
        assert instance.sql(f"""
            SELECT brickvault.non_receipt_listing({LOT}) AND NOT brickvault.non_receipt_listing({RECEIPT_LOT})
                AND NOT has_table_privilege(current_user,'brickvault.finished_ownership_events','SELECT')
                AND NOT has_table_privilege(current_user,'brickvault.opening_stock_scopes','SELECT')
        """, role="bv_worker").strip() == "t"
        candidate = receipt_candidate(LOT)
        assert "lot_has_other_owner" in candidate["reasons"], candidate
        assert candidate["selectionToken"], candidate
        owner.call(LOTS + "/bind", "POST", bind_command(candidate, other_offer, CONTENTS), headers=HEADERS, expected=409)

    refuse_receipt_claim()
    save(owner, decision(draft, sweep(instance, port), action="retire", version=1), 409)  # Still public.
    show_lot(store, "S", description=OTHER_DESCRIPTION)
    save(owner, decision(draft, sweep(instance, port), action="retire", version=1, description=OTHER_DESCRIPTION), 409)
    show_lot(store, "S", description=DESCRIPTION)
    retire = decision(draft, sweep(instance, port), action="retire", version=1)
    for change in (dict(inventoryId=str(ALTERNATE)), dict(description=OTHER_DESCRIPTION),
                   dict(setContents=dict(includesBox=True, includesInstructions=True))):
        save(owner, dict(retire, **change), 409)
    retired_receipt = save(owner, retire)
    assert save(owner, retire) == retired_receipt and save(owner, bind) == receipt
    final = owner.call(history_url, headers=HEADERS)
    retired_event, earlier = final["rows"]
    assert final["ownershipVersion"] == 2 and earlier == bind_event, final
    assert retired_event["command"] == retire and retired_event["version"] == 2, retired_event
    assert retired_event["correlationId"] == retired_receipt["correlationId"] and retired_event["recordedAt"], retired_event
    assert owner.call(history_url + "?before=2", headers=HEADERS)["rows"] == [bind_event]
    exported, = [row for row in download(owner, "offers") if row["offer_id"] == draft["offerId"]]
    assert not exported["simulator_lot_id"] and not exported["binding_id"] and exported["backed_units"] == "1"
    inactive = compare(owner, draft)
    retired_owner, = inactive["owners"]
    assert retired_owner["offerId"] == draft["offerId"] and retired_owner["retiredAt"], inactive
    stale = compare(owner, draft, ALTERNATE)
    assert "sweep_predates_item" in stale["issues"] and not stale.get("lot"), stale
    save(owner, decision(draft, retire["sweepId"], inventory_id=ALTERNATE, version=2), 409)
    sweep(instance, port)
    fresh = compare(owner, draft, ALTERNATE)
    assert set(fresh["issues"]) == {"set_contents_unverified", "description_review_required"}, fresh
    assert fresh["lot"]["inventoryId"] == str(ALTERNATE)
    refuse_receipt_claim()
    assert facts(instance) == stable
    owner.call("finished-drafts", "POST", dict(draft, commandId=make_id(), action="withdraw", expectedDraftVersion=1),
               headers=HEADERS, expected=(200, 201))
    assert owner.call(history_url, headers=HEADERS) == final
    no_writes(store)


def verify_rename(instance, owner, store, port):
    _, draft = build_draft(owner)
    owner.call("finished-drafts", "POST", draft, headers=HEADERS, expected=(200, 201))
    show_lot(store, description=DESCRIPTION)
    save(owner, decision(draft, sweep(instance, port)))
    write(owner, "catalog", 1, id=draft["catalogId"], itemType="set", itemNumber=ITEM,
          name="Revised training train", variant=None, colorId=None, colorState="not-applicable",
          condition="used", completeness="complete", source="Training catalog", license="operator-owned",
          mapping="confirmed")
    stable = facts(instance)
    show_lot(store, "S", description=DESCRIPTION)
    current = sweep(instance, port)
    compare(owner, draft, ALTERNATE, expected=409)
    owner.call(f"finished-drafts/{draft['positionId']}/estimate?offerId={draft['offerId']}", headers=HEADERS, expected=409)
    comparison = compare(owner, draft)
    assert comparison["catalogRevision"] == 1 and "stockroom_only" in comparison["issues"], comparison
    save(owner, decision(draft, current, action="retire", version=1))
    show_lot(store, description=DESCRIPTION)
    save(owner, decision(draft, sweep(instance, port), version=2), 409)
    assert facts(instance) == stable
    owner.call("finished-drafts", "POST", dict(draft, commandId=make_id(), action="withdraw", expectedDraftVersion=1),
               headers=HEADERS, expected=(200, 201))
    no_writes(store)


def verify_buyer_and_loss(instance, owner, store, port):
    _, draft = build_draft(owner)
    position, offer, location = draft["positionId"], draft["offerId"], draft["locationId"]
    owner.call("finished-drafts", "POST", draft, headers=HEADERS, expected=(200, 201))
    show_lot(store, description=DESCRIPTION)
    save(owner, decision(draft, sweep(instance, port)))

    missing = dict(commandId=make_id(), positionId=position, locationId=location, confirmedLocationCode=BIN,
                   expectedRevision=1, expectedInspectionVersion=0, countedQuantity=0, assessment="missing",
                   reason="Observed an empty training bin", closeReview=False)
    owner.call("finished-inspections", "POST", missing, headers=HEADERS, expected=(200, 201))
    rejected_loss = dict(commandId=make_id(), positionId=position, expectedRevision=1, expectedInspectionVersion=1,
                         action="loss", referenceId=missing["commandId"], sourceLocationId=location,
                         confirmedSourceLocationCode=BIN, destinationLocationId=location, confirmedDestinationLocationCode=BIN,
                         assessment="missing", reason="Attempt to reduce the listed unit", confirmed=True,
                         reducedOfferId=offer, reducedDraftVersion=1)
    stable = facts(instance)
    owner.call("finished-dispositions", "POST", rejected_loss, headers=HEADERS, expected=409)
    assert facts(instance) == stable
    ownership = owner.call(f"finished-drafts/{position}/ownership", headers=HEADERS)
    assert ownership["ownershipVersion"] == 1 and ownership["rows"][0]["command"]["action"] == "bind", ownership

    recheck = dict(missing, commandId=make_id(), expectedInspectionVersion=1, countedQuantity=1,
                   assessment="match", observedContents=CONTENTS, reason="Inspected the recovered training set",
                   closeReview=True)
    owner.call("finished-inspections", "POST", recheck, headers=HEADERS, expected=(200, 201))

    order = 71001
    header, items = order_documents(order)
    line = items["data"][0][0]
    line.update(inventory_id=LOT, description=DESCRIPTION, unit_price="19.5000")
    line["item"]["no"] = ITEM
    items["data"] = [[line]]
    header["data"].update(date_ordered=datetime.now(timezone.utc).isoformat(), unique_count=1, total_count=1)
    for document in (header, items):
        document["meta"]["simulator_batch_count"] = 1
    orders = SimulatedOrders()
    orders.set_documents(order, header, items)
    with running_simulator(orders) as order_port:
        assert scan(instance, order_port, make_id())["status"] == "complete"
        assert collect(instance, order_port, order_id=order)["status"] == "accepted"
    assert orders.requests and all(method == "GET" for method, _, _ in orders.requests)
    show_lot(store, "S", description=DESCRIPTION)
    current = sweep(instance, port)
    view = compare(owner, draft)
    assert "buyer_review_required" in view["issues"], view
    stable = facts(instance)
    retire = dict(decision(draft, current, action="retire", version=1), expectedInspectionVersion=2)
    save(owner, retire, 409)
    assert facts(instance) == stable
    no_writes(store)


def verify_race(instance, owner, store, port):
    second = signed_in(type(owner), instance)
    _, draft = build_draft(owner)
    owner.call("finished-drafts", "POST", draft, headers=HEADERS, expected=(200, 201))
    _, purchase, placement = receive(owner, draft["catalogId"], "RACE-1", setContents=CONTENTS)
    offer = write(owner, "receiving/offers", placement["revision"], purchaseId=purchase,
                  catalogId=draft["catalogId"], currency="USD", unitPriceMinor=PRICE,
                  backing=[dict(placementId=placement["entityId"], quantity=1)], setContents=CONTENTS)["entityId"]
    show_lot(store, description=DESCRIPTION)
    bind = decision(draft, sweep(instance, port))
    selection = second.call(f"{LOTS}?inventoryId={LOT}&offerId={offer}", headers=HEADERS)
    assert not selection["reasons"] and selection["selectionToken"]
    regular = bind_command(selection, offer, CONTENTS)
    barrier = Barrier(2, timeout=10)

    def compete(client, path, command):
        barrier.wait()
        return client.call(path, "POST", command, headers=HEADERS, expected=(200, 201, 409))

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(compete, owner, OWNERSHIP, bind), pool.submit(compete, second, LOTS + "/bind", regular)]
        finished, received = (task.result() for task in results)
    assert ("commandId" in finished) != ("commandId" in received), (finished, received)
    evidence, = compare(owner, draft)["owners"]
    assert evidence["offerId"] == (draft["offerId"] if "commandId" in finished else offer)
    assert not evidence.get("retiredAt")
    assert instance.sql("SELECT count(*) FROM brickvault.sim_listing_ownership WHERE retired_at IS NULL").strip() == "1"
    no_writes(store)


def qualify_finished_ownership(lab, port, browser):
    for name, exercise in (("finished-ownership", verify_lifecycle), ("finished-buyer", verify_buyer_and_loss),
                           ("finished-rename", verify_rename), ("finished-race", verify_race)):
        store = PublicationStore()
        with simulator(store) as simulator_port, isolated_instance(lab, name, port) as instance:
            exercise(instance, signed_in(browser, instance), store, simulator_port)
    print("Verified exact finished ownership, protected stock, buyer review and append-only simulator links.")


if __name__ == "__main__":
    from instance import probe_listener
    from verify import Browser
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "migration"))
    from rehearsal import local_port

    with TemporaryDirectory(prefix="bv-finished-ownership-") as root:
        qualify_finished_ownership(Path(root), local_port(probe_listener), Browser)
