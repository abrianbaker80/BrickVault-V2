"""Signed-in pricing qualification against an isolated, pinned loopback store."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from time import monotonic, sleep
from uuid import uuid4

from instance import Instance
from inventory_simulator import PATH
from marketplace_recovery import retained_state
from publication_simulator import PublicationStore
from recovery import activate, backup, restore
from runtime import start, stop
from verify_customer_demand import write
from verify_focused import isolated_instance
from verify_lot_ownership import LOTS, command, selection, signed_in
from verify_market_observations import observe
from verify_marketplace_admission import USAGE
from verify_pooled_offers import CAPABILITIES, FULL_SET
from verify_publication import PAGE as PUBLICATION, operator, poll, resolve, simulator, submit, writes
from verify_publication_restore import denied


PRICING = "pricing"


class PricingStore(PublicationStore):
    def __init__(self):
        super().__init__()
        self.pause_inventory = None

    def handle(self, method, path, body, peer, expected_store=None, if_match=None, *, body_present=False):
        if method == "PUT" and self.pause_inventory is not None and path == f"{PATH}/{self.pause_inventory}":
            self.pause_inventory = None
            self.inject("delay")
        return super().handle(method, path, body, peer, expected_store, if_match, body_present=body_present)


def wait(check, timeout=35):
    deadline = monotonic() + timeout
    while not (result := check()):
        if monotonic() >= deadline:
            raise AssertionError("Pricing did not reach the expected recorded state.")
        sleep(.2)
    return result


def new_id():
    return str(uuid4())


def seed_lot(client, tag, currency="USD", *, is_set=False):
    catalog = write(client, "catalog", 0, itemType="set" if is_set else "part", itemNumber="LAB-PRICE-" + tag,
                    variant=None, name="Fictional pricing lot " + tag, colorState="not-applicable" if is_set else "known",
                    colorId=None if is_set else 5, condition="used", completeness="complete" if is_set else "not-applicable",
                    source="Pricing qualification fixture", license="operator-owned", mapping="confirmed")["entityId"]
    code = "PRICE-" + tag
    location = write(client, "locations", 0, code=code, name="Fictional pricing shelf " + tag)["entityId"]
    purchase = write(client, "receiving/purchases", 0, reference=code, source="Fictional supplier", currency="USD",
                     orderedQuantity=3, pendingChargeMinor=None)["entityId"]
    contents = {"setContents": FULL_SET} if is_set else {}
    delivery = write(client, "receiving/deliveries", 1, purchaseId=purchase, catalogId=catalog, quantity=3,
                     reference=code, itemCostMinor=50, **contents)["entityId"]
    position = write(client, "receiving/putaway", 2, purchaseId=purchase, catalogId=catalog, deliveryId=delivery,
                     locationId=location, confirmedLocationCode=code, quantity=3, **contents)["entityId"]
    offer = write(client, "receiving/offers", 3, purchaseId=purchase, catalogId=catalog, currency=currency,
                  unitPriceMinor=150, backing=[{"placementId": position, "quantity": 3}], **contents)["entityId"]
    return {"tag": tag, "item": "LAB-PRICE-" + tag, "code": code, "location": location, "purchase": purchase,
            "position": position, "offer": offer, "currency": currency, "is_set": is_set}


def link_listed(client, fixture, intent):
    row = poll(client, intent, {"confirmed", "blocked", "uncertain", "rejected"})
    assert row["state"] == "confirmed", row
    fixture["remote"] = row["observed"]["inventoryId"]
    fixture["binding"] = client.call(f"{PUBLICATION}/preview?offerId={fixture['offer']}")["bindingId"]


def rule(client, currency, expected=0, *, statistic="average", multiplier=10000):
    body = {"commandId": new_id(), "currency": currency, "expectedRevision": expected, "guideType": "sold",
            "statistic": statistic, "multiplierBasisPoints": multiplier, "maxAgeHours": 24,
            "reason": "Fictional six-month sales rule reviewed for this currency"}
    receipt = client.call(PRICING + "/rules", "POST", body)
    assert client.call(PRICING + "/rules", "POST", body) == receipt
    assert client.call(PRICING + "/rules", "POST", {**body, "multiplierBasisPoints": 9999}, expected=409)["code"] == "command_mismatch"
    return receipt


def guide(store, fixture, average="1.0050"):
    key = ("SET" if fixture["is_set"] else "PART", fixture["item"], 0 if fixture["is_set"] else 5, "sold", "U", fixture["currency"])
    store.set_price_guide(*key, min_price="1.0000", max_price="200.0000", avg_price=average,
                         qty_avg_price="2.0150", unit_quantity=5, total_quantity=8)
    return key


def change_controls(client, fixture, expected, *, locked=False, override=None):
    body = {"commandId": new_id(), "expectedRevision": expected, "overrideMinor": override, "locked": locked,
            "reason": "A recorded local decision for this fictional lot"}
    return client.call(f"{PRICING}/lots/{fixture['binding']}/controls", "POST", body)


def history(client, fixture):
    return client.call(f"{PRICING}/lots/{fixture['binding']}")


def refresh(client, fixture, version):
    body = {"commandId": new_id(), "ruleId": version["id"]}
    path = f"{PRICING}/lots/{fixture['binding']}/refresh"
    receipt = client.call(path, "POST", body)
    assert client.call(path, "POST", body) == receipt
    return receipt


def preview(client, *fixtures):
    body = {"commandId": new_id(), "bindingIds": [lot["binding"] for lot in fixtures]}
    receipt = client.call(PRICING + "/batches", "POST", body)
    assert {line["bindingId"] for line in receipt["lines"]} == set(body["bindingIds"])
    assert client.call(PRICING + "/batches", "POST", {**body, "bindingIds": body["bindingIds"][::-1]}) == receipt
    return receipt


def send(client, batch):
    body = {"commandId": new_id(), "token": batch["token"], "reason": "Authorize the exact reviewed fictional price selection"}
    path = f"{PRICING}/batches/{batch['id']}/send"
    receipt = client.call(path, "POST", body)
    replay = client.call(path, "POST", body)
    assert replay["sendCommandId"] == body["commandId"] == receipt["sendCommandId"]
    assert client.call(path, "POST", {**body, "commandId": new_id()}, expected=409)["code"] == "pricing_batch_sent"
    return receipt


def batch_rows(client, batch):
    return {line["bindingId"]: line for line in client.call(f"{PRICING}/batches/{batch['id']}")["lines"]}


def bind_other_currency(instance, client, store, port, fixture, template):
    with store.lock:
        key = store.next_id
        store.next_id += 1
        lot = deepcopy(store.lots[int(template["remote"])])
        lot["item"]["no"] = fixture["item"]
        lot["inventory_id"] = key
        store.lots[key] = lot
    assert observe(instance, port, uuid4())["status"] == "complete"
    candidate = selection(client, str(key), fixture["offer"])
    assert candidate["reasons"] == [], candidate
    receipt = client.call(LOTS + "/bind", "POST", command(candidate, fixture["offer"], None), expected=(200, 201))
    fixture.update(remote=str(key), binding=receipt["entityId"])


def move(client, fixture):
    destination = write(client, "locations", 0, code="PRICE-NEXT", name="Fictional moved lot shelf")["entityId"]
    move_body = {"commandId": new_id(), "purchaseId": fixture["purchase"], "expectedRevision": 4,
                 "sourcePlacementId": fixture["position"], "sourceLocationId": fixture["location"],
                 "confirmedSourceLocationCode": fixture["code"], "destinationLocationId": destination,
                 "confirmedDestinationLocationCode": "PRICE-NEXT", "quantity": 3, "reason": "Move the entire listed lot",
                 "backing": [{"offerId": fixture["offer"], "quantity": 3}]}
    client.call("receiving/transfers", "POST", move_body, headers=CAPABILITIES, expected=(200, 201))


def guide_checks(client, store, first, second, jpy, set_lot):
    assert client.call(PRICING)["rules"] == []
    latest = rule(client, "USD")
    jpy_rule = rule(client, "JPY")
    usd_key = guide(store, first)
    guide(store, second, average="2.0050")
    guide(store, jpy, average="124.5000")
    guide(store, set_lot, average="75.0000")
    initial = refresh(client, first, latest)
    assert initial["status"] == "observed" and initial["evidence"]["average"] == "1.0050"
    assert initial["attemptedAt"] <= initial["finishedAt"]
    store.fail_price_guide_once(*usd_key, status=500)
    failed = refresh(client, first, latest)
    assert failed["status"] == "failed" and failed["evidence"] is None
    row = history(client, first)["lot"]
    assert row["lastGuideAttempt"]["id"] == failed["id"] and row["lastKnownGuide"] == initial
    assert row["recommendation"]["price"] == {"currency": "USD", "scale": 2, "minor": 101}
    assert row["observed"]["price"]["minor"] == 150 and row["confirmed"]["price"]["minor"] == 150
    latest = rule(client, "USD", 1, statistic="quantity-weighted")
    assert client.call(PRICING + "/rules?currency=USD&before=2")[0]["revision"] == 1
    assert history(client, first)["lot"]["recommendation"]["price"]["minor"] == 202
    assert history(client, first)["lot"]["lastKnownGuide"]["id"] == initial["id"]
    assert refresh(client, second, latest)["status"] == "observed"
    assert refresh(client, jpy, jpy_rule)["scope"]["currency"] == "JPY"
    currency = history(client, jpy)["lot"]
    assert currency["recommendation"]["price"] == {"currency": "JPY", "scale": 0, "minor": 125}
    assert currency["observed"]["price"]["currency"] == "USD" and currency["confirmed"] is None
    assert "publication_currency_unsupported" in currency["reasons"]
    contextual = refresh(client, set_lot, latest)
    assert contextual["scope"]["coverage"] == "set-completeness-box-instructions-unspecified"
    assert contextual["status"] == "observed" and history(client, set_lot)["lot"]["recommendation"] is None
    assert client.call(PRICING, headers={"X-Workspace-Id": new_id()}, expected=409)["code"] == "workspace_mismatch"


def restart_partial(instance, client, browser, store, fixtures, batch, port):
    first, second = sorted(fixtures, key=lambda fixture: fixture["binding"])
    store.pause_inventory = second["remote"]
    receipt = send(client, batch)
    assert len([line for line in receipt["lines"] if line["intentId"]]) == 2
    try:
        assert store.entered.wait(25), "The second selected price never reached the simulator."
        partial = batch_rows(client, batch)
        confirmed = partial[first["binding"]]
        interrupted = partial[second["binding"]]
        assert confirmed["state"] == "confirmed" and confirmed["confirmation"]["price"]["minor"] == 202
        assert interrupted["state"] == "dispatching" and interrupted["confirmation"] is None
        assert confirmed["confirmation"]["intentId"] != interrupted["intentId"]
        stop(instance)
    finally:
        store.release.set()
    wait(lambda: store.pending_writes == 0)
    start(instance)
    client = signed_in(browser, instance)
    pending = poll(client, interrupted["intentId"], {"uncertain"})
    assert pending["attemptId"] == interrupted["attemptId"]
    resolve(client, pending, "refresh")
    converged = poll(client, interrupted["intentId"], {"observed-converged"})
    assert converged["fenced"] and converged["observed"]["terms"]["unitPriceMinor"] == 202
    current = batch_rows(client, batch)
    assert current[first["binding"]]["confirmation"] == confirmed["confirmation"]
    assert current[second["binding"]]["confirmation"] is None
    second_evidence = history(client, second)["lot"]
    assert second_evidence["observed"]["price"]["minor"] == 202
    assert second_evidence["confirmed"]["price"]["minor"] == 150
    resolve(client, converged, "inspect-settlement")
    ready = wait(lambda: (row if (row := client.call(f"{PUBLICATION}/{interrupted['intentId']}"))["reason"] == "settlement_evidence_ready" else None))
    resolve(client, ready, "close-settlement")
    closed = wait(lambda: (row if (row := client.call(f"{PUBLICATION}/{interrupted['intentId']}"))["reason"] == "operator_closed_unattributed" else None))
    assert not closed["fenced"] and batch_rows(client, batch)[second["binding"]]["confirmation"] is None
    change_controls(client, second, 0, override=280)
    changed = send(client, preview(client, second))
    blocked = poll(client, changed["lines"][0]["intentId"], {"blocked"})
    assert blocked["reason"] == "remote_lot_changed"
    resolve(client, blocked, "refresh")
    review = wait(lambda: (row if (row := client.call(f"{PUBLICATION}/{blocked['id']}"))["reason"] == "review_observation_recorded" else None))
    assert review["observed"]["terms"]["unitPriceMinor"] == 202
    assert resolve(client, review, "acknowledge")["reason"] == "accepted_remote_observation"
    fresh = send(client, preview(client, second))
    replacement = poll(client, fresh["lines"][0]["intentId"], {"confirmed"})
    assert replacement["observed"]["terms"]["unitPriceMinor"] == 280
    recovered = batch_rows(client, fresh)[second["binding"]]
    assert recovered["confirmation"]["intentId"] != interrupted["intentId"]
    change_controls(client, second, 1)
    return client


def activate_pricing_point(instance, archive):
    manifest = backup(instance, archive)
    identity = archive.parent / (instance.config["id"] + ".agekey")
    target = "bv_m2_restored_pricing"
    restored = restore(instance, archive, identity, target)
    assert restored["facts"] == manifest["facts"]
    stop(instance)
    activate(instance, target)
    return Instance(instance.path)


def check_interrupted_restore(instance, client, browser, store, port, lab, first, locked, batch):
    operator(instance, "disable-publication")
    instance = Instance(instance.path)
    control = history(client, locked)["lot"]["control"]
    assert control["locked"]
    evidence = history(client, first)["events"]
    rules = client.call(PRICING + "/rules?currency=USD")
    override = history(client, first)["lot"]["control"]
    change_controls(client, first, override["revision"] if override else 0, override=325)
    reserve = preview(client, first)
    prior = preview(client, locked)
    queued = send(client, reserve)
    interruption = datetime.fromisoformat(json.loads(retained_state(instance))["latestUnsettled"])
    hold_until = interruption + timedelta(hours=24)
    prior_rows = batch_rows(client, batch)
    before_requests = len(store.requests)
    recovered = activate_pricing_point(instance, lab / "pricing-keys" / "pricing-point.age")
    try:
        start(recovered)
        signed = signed_in(browser, recovered)
        assert history(signed, locked)["lot"]["control"] == control
        assert json.loads(operator(recovered, "status"))["publication"]["status"] == "restore-review"
        assert signed.call(PRICING + "/rules?currency=USD") == rules
        by_id = {record["id"]: record for record in history(signed, first)["events"]}
        assert all(by_id.get(record["id"]) == record for record in evidence)
        assert batch_rows(signed, batch) == prior_rows
        assert batch_rows(signed, reserve)[first["binding"]]["state"] == "queued"
        denied(recovered, "configure-publication", "--simulator-port", str(port))
        body = {"commandId": new_id(), "token": prior["token"], "reason": "Check restored batch authority"}
        assert signed.call(f"{PRICING}/batches/{prior['id']}/send", "POST", body, expected=409)["code"] == "pricing_selection_changed"
        usage = signed.call(USAGE)
        assert datetime.fromisoformat(usage["cooldownUntil"]) == hold_until > datetime.now(timezone.utc)
        assert usage["recoveryReadRequired"] and not usage["policyConfirmationRequired"]
        denied(recovered, "qualify-restored-publisher", "--simulator-port", str(port),
               "--prior-publisher-stopped", "--reason", "Review the carried interrupted simulator request")
        row = batch_rows(signed, reserve)[first["binding"]]
        assert row["intentId"] == queued["lines"][0]["intentId"] and row["state"] == "queued"
        assert row["confirmation"] is None
        assert len(store.requests) == before_requests
        assert json.loads(operator(recovered, "status"))["publication"]["status"] == "restore-review"
    finally:
        stop(recovered)
    print("Pricing restore carried the interrupted-call hold and kept the original queue fenced.", flush=True)


def check_clear_admission_restore(lab, port, browser):
    # Exercise retirement on an independent recovery point with a fully settled admission ledger.
    store = PricingStore()
    label = "pricing-clear-admission"
    with simulator(store) as local, isolated_instance(lab, label, port) as instance:
        client = signed_in(browser, instance)
        lot = seed_lot(client, "RESTORE")
        creation, _ = submit(client, lot["offer"], "create", targetQuantity=2, terms={"description": "Inspected fictional stock"})
        operator(instance, "configure-publication", "--simulator-port", str(local))
        link_listed(client, lot, creation)
        operator(instance, "disable-publication")
        instance = Instance(instance.path)
        assert json.loads(retained_state(instance))["latestUnsettled"] is None
        change_controls(client, lot, 0, override=325)
        reserve = preview(client, lot)
        queued = send(client, reserve)
        before_count = len(writes(store))
        recovered = activate_pricing_point(instance, lab / (label + "-keys") / "pricing-point.age")
        try:
            start(recovered)
            signed = signed_in(browser, recovered)
            usage = signed.call(USAGE)
            assert usage["cooldownUntil"] is None and not usage["policyConfirmationRequired"]
            assert batch_rows(signed, reserve)[lot["binding"]]["state"] == "queued"
            denied(recovered, "configure-publication", "--simulator-port", str(local))
            operator(recovered, "qualify-restored-publisher", "--simulator-port", str(local),
                     "--prior-publisher-stopped", "--reason", "Inspected fictional store and drained its prior publisher")
            row = batch_rows(signed, reserve)[lot["binding"]]
            assert row["intentId"] == queued["lines"][0]["intentId"] and row["state"] == "superseded"
            assert row["reason"] == "retired_after_restore" and row["confirmation"] is None
            proof = Instance(recovered.path).config["publicationRecovery"]["proof"]
            assert proof["retired"] == 1 and proof["receivedWrites"] == before_count and proof["storeId"] == store.store_id
            assert len(writes(store)) == before_count
            assert json.loads(operator(recovered, "status"))["publication"]["status"] == "disabled"
        finally:
            stop(recovered)
    print("Pricing restore with a settled admission ledger retired its old authorization without a store write.", flush=True)


def verify_confirmed_export(client, rows, fixtures):
    from verify_management_exports import download

    expected, = (line["confirmation"] for line in rows.values() if line["confirmation"])
    binding, = (line["bindingId"] for line in rows.values() if line["confirmation"])
    fixture, = (lot for lot in fixtures if lot["binding"] == binding)
    row, = (line for line in download(client, "offers") if line["binding_id"] == binding)
    assert row["offer_id"] == fixture["offer"] and row["simulator_lot_id"] == fixture["remote"]
    assert row["confirmed_unit_price_minor"] == str(expected["price"]["minor"])
    assert row["confirmed_currency"] == expected["price"]["currency"]
    assert row["confirmation_intent_id"] == expected["intentId"]
    assert row["confirmation_attempt_id"] == expected["attemptId"]
    assert row["draft_unit_price_minor"] == "150"


def qualify_pricing(lab, port, browser, run_tests, *, include_recovery=False, include_exports=True):
    store = PricingStore()
    with simulator(store) as local, isolated_instance(lab, "pricing", port) as instance:
        browser(instance).call(PRICING, expected=401)
        client = signed_in(browser, instance)
        assert client.call(PRICING)["lots"] == []
        first, second, moved, locked, omitted = (seed_lot(client, tag) for tag in ("A", "B", "MOVED", "LOCKED", "OMITTED"))
        jpy = seed_lot(client, "JPY", "JPY")
        set_lot = seed_lot(client, "SET", is_set=True)
        listed = (first, second, moved, locked, omitted, set_lot)
        intents = [submit(client, lot["offer"], "create", targetQuantity=2, terms={"description": "Reviewed fictional stock"})[0]
                   for lot in listed]
        operator(instance, "configure-publication", "--simulator-port", str(local))
        for fixture, intent in zip(listed, intents, strict=True):
            link_listed(client, fixture, intent)
        bind_other_currency(instance, client, store, local, jpy, first)
        guide_checks(client, store, first, second, jpy, set_lot)
        change_controls(client, moved, 0, override=299)
        change_controls(client, locked, 0, locked=True, override=399)
        change_controls(client, omitted, 0, override=499)
        publication = client.call(f"{PUBLICATION}/preview?offerId={locked['offer']}")
        manual = {"commandId": new_id(), "offerId": locked["offer"], "token": publication["token"],
                  "operation": "terms", "terms": {"unitPriceMinor": 399}, "reason": "Verify lot lock"}
        assert client.call(PUBLICATION + "/intents", "POST", manual, expected=409)["code"] == "price_locked"
        selected = preview(client, first, second, moved, locked, jpy)
        assert len(writes(store)) == len(listed)
        move(client, moved)
        client = restart_partial(instance, client, browser, store, (first, second), selected, local)
        rows = batch_rows(client, selected)
        if include_exports:
            verify_confirmed_export(client, rows, (first, second))
        assert rows[moved["binding"]]["reason"] == "pricing_snapshot_changed"
        assert rows[locked["binding"]]["reason"] == "price_locked"
        assert rows[jpy["binding"]]["reason"] == "publication_currency_unsupported"
        assert all(rows[fixture["binding"]]["intentId"] is None for fixture in (moved, locked, jpy))
        assert omitted["binding"] not in rows
        assert history(client, moved)["lot"]["locations"] == ["PRICE-NEXT"]
        expected_ids = {first["remote"], second["remote"]}
        price_writes = [(path.rsplit("/", 1)[1], set(body), body["unit_price"]) for method, path, body in writes(store) if method == "PUT"]
        assert {row[0] for row in price_writes} == expected_ids and len(price_writes) == 3
        assert all(row[1] == {"unit_price"} for row in price_writes)
        assert {row[2] for row in price_writes} == {"2.02", "2.80"}
        page = client.call(PRICING + "?limit=2")
        assert len(page["lots"]) == 2 and page["nextAfter"]
        assert not {lot["lot"]["bindingId"] for lot in page["lots"]}.intersection(
            lot["lot"]["bindingId"] for lot in client.call(PRICING + "?after=" + page["nextAfter"])["lots"])
        if run_tests:
            run_tests(instance, "pricing")
        if include_recovery:
            check_interrupted_restore(instance, client, browser, store, local, lab, first, locked, selected)
    if include_recovery:
        check_clear_admission_restore(lab, port, browser)
    print("Pricing verified over signed-in HTTPS, pinned guide/readback, exact selection, locked and moved lots, partial restart and currency scaling.", flush=True)
