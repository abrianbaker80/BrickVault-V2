"""Check atomic receipt provenance and signed-in local station controls with fictional readings."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import patch

from verify_focused import isolated_instance
from verify_intake_stations import Agent, CAMERA, LABEL, SAMPLE, STATIONS, TARE, enroll, unique_id, utc_now, write
from verify_lot_ownership import signed_in


WEIGHTS = "receiving/intake/weights"
EVIDENCE = "receiving/intake/receipts"
CAPABILITIES = (CAMERA, TARE, SAMPLE, LABEL)
PART = "TRAINING-INTAKE-PART"
MINIFIG = "TRAINING-INTAKE-FIG"


def item(owner, item_type, number, name, color=None):
    return write(owner, "catalog", 0, itemType=item_type, itemNumber=number, variant=None, name=name,
        colorId=color, colorState="known" if color is not None else "not-applicable", condition="used",
        completeness="complete", source="Fictional intake catalog", license="operator-owned", mapping="confirmed")


def purchase(owner, reference, quantity):
    return write(owner, "receiving/purchases", 0, reference=reference, source="Fictional intake purchase",
        currency="USD", orderedQuantity=quantity, pendingChargeMinor=None)


def camera_reading():
    return {"capturedAt": utc_now(),
        "candidates": [{"itemType": "part", "itemNumber": PART, "name": "Training plate", "colorName": "Blue", "confidence": 0.8},
                       {"itemType": "part", "itemNumber": "TRAINING-UNREGISTERED", "name": "Unregistered training piece"}],
        "colors": [{"name": "Blue", "confidence": 0.8}, {"name": "Red", "confidence": 0.1}]}


def emit_device(owner, agent, station, draft, kind, evidence, *, tare=None):
    route = f"{STATIONS}/{station}/jobs"
    agent.poll(*CAPABILITIES)
    fields = {"commandId": unique_id(), "kind": kind, "draftId": draft}
    if tare:
        fields["tareJobId"] = tare
    job = owner.call(route, "POST", fields)
    claimed = agent.poll(*CAPABILITIES)
    assert claimed["id"] == job["id"]
    if tare:
        assert claimed["payload"] == {"tareJobId": tare}
    assert agent.result(claimed, evidence=evidence())["state"] == "succeeded"
    return job["id"]


def exercise_receipt(owner, agent, station, part):
    purchase_id = purchase(owner, "Intake evidence API control", 5)
    weight_fields = {"commandId": unique_id(), "expectedRevision": 0, "catalogId": part, "catalogRevision": 1,
        "gramsPerPiece": 2, "source": "Counted control sample"}
    weight_one = owner.call(WEIGHTS, "POST", weight_fields)
    assert owner.call(WEIGHTS, "POST", weight_fields) == weight_one
    assert owner.call(f"{WEIGHTS}/{part}")["weight"]["id"] == weight_one["entityId"]
    assert owner.call(WEIGHTS, "POST", {**weight_fields, "commandId": unique_id()}, expected=409)["code"] == "intake_weight_stale"

    draft = unique_id()
    camera = emit_device(owner, agent, station, draft, CAMERA, camera_reading)
    older = emit_device(owner, agent, station, draft, TARE, lambda: {"sampledAt": utc_now()})
    tare = emit_device(owner, agent, station, draft, TARE, lambda: {"sampledAt": utc_now()})
    sample = emit_device(owner, agent, station, draft, SAMPLE,
        lambda: {"sampledAt": utc_now(), "grams": 5, "stable": True, "tareJobId": tare}, tare=tare)
    proof = {"draftId": draft, "catalogId": part, "catalogRevision": 1,
        "camera": {"stationId": station, "jobId": camera, "candidateIndex": 0},
        "scale": {"stationId": station, "sampleJobId": sample, "tareJobId": tare, "weightId": weight_one["entityId"]}}
    delivery = {"commandId": unique_id(), "purchaseId": purchase_id, "expectedRevision": 1,
        "reference": "Exact receiving evidence", "catalogId": part, "quantity": 3, "itemCostMinor": 150,
        "intakeConfirmation": proof}

    for invalid in (
        {**delivery, "quantity": 2},
        {**delivery, "intakeConfirmation": {**proof, "scale": {**proof["scale"], "tareJobId": older}}},
    ):
        assert owner.call("receiving/deliveries", "POST", invalid, expected=409)["code"] == "intake_evidence_mismatch"
    wrong = {**delivery, "intakeConfirmation": {**proof, "draftId": unique_id()}}
    assert owner.call("receiving/deliveries", "POST", wrong, expected=409)["code"] == "station_evidence_unavailable"

    saved = owner.call("receiving/deliveries", "POST", delivery)
    assert saved["revision"] == 2 and owner.call("receiving/deliveries", "POST", delivery) == saved
    use_twice = {**delivery, "commandId": unique_id(), "expectedRevision": 2, "reference": "Repeated evidence", "quantity": 3}
    # Use a purchase with room for another three units so the receipt evidence fence decides the outcome.
    use_twice.update(purchaseId=purchase(owner, "Second intake attempt", 3), expectedRevision=1)
    assert owner.call("receiving/deliveries", "POST", use_twice, expected=409)["code"] == "intake_evidence_used"
    route = EVIDENCE + "/" + saved["entityId"]
    trace = owner.call(route)
    assert trace["camera"]["confirmedColorId"] == 7 and trace["camera"]["jobId"] == camera
    assert trace["scale"]["tareJobId"] == tare and trace["scale"]["sampleJobId"] == sample
    assert trace["scale"]["confirmedQuantity"] == 3 and trace["scale"]["unitWeight"]["source"] == weight_fields["source"]
    weight_two = owner.call(WEIGHTS, "POST", {**weight_fields, "commandId": unique_id(), "expectedRevision": 1,
        "gramsPerPiece": 2.5, "source": "Updated control sample"})
    assert weight_two["revision"] == 2 and owner.call(route) == trace
    manual = write(owner, "receiving/deliveries", 2, purchaseId=purchase_id, reference="Typed count", catalogId=part,
        quantity=2, itemCostMinor=None)
    assert owner.call(EVIDENCE + "/" + manual) == {"deliveryId": manual, "camera": None, "scale": None, "labelIntent": None}


def exercise_offline_label(instance, owner, mini):
    offline_agent = Agent(instance)
    _, station = enroll(owner, offline_agent, "Disconnected label control")
    purchase_id = purchase(owner, "Offline label API control", 1)
    command = {"commandId": unique_id(), "purchaseId": purchase_id, "expectedRevision": 1, "reference": "Offline label receipt",
        "catalogId": mini, "quantity": 1, "itemCostMinor": None, "intakeLabel": {"catalogId": mini, "catalogRevision": 1,
            "stationId": station, "mode": "direct",
            "confirmedMedia": "2.25x1.25-inch", "labelNotes": "Checked fixture figure", "labelPrice": 2.5, "labelCurrency": "USD"}}
    delivery = owner.call("receiving/deliveries", "POST", command)
    receipt_id = delivery["entityId"]
    receipt = EVIDENCE + "/" + receipt_id
    saved = owner.call(receipt)["labelIntent"]
    assert saved["stationId"] == station and saved["labelNotes"] == "Checked fixture figure"
    opts = {"confirmedMedia": "2.25x1.25-inch"}
    assert owner.call(receipt + "/label", "POST", opts, expected=409)["code"] == "station_capability_offline"
    assert owner.call("receiving/deliveries", "POST", command) == delivery
    assert owner.call(f"{STATIONS}/jobs?receiptId={receipt_id}") == {"jobs": []}
    offline_agent.poll(LABEL)
    assert owner.call(receipt + "/label", "POST", {}, expected=400)["code"] == "invalid_station_request"
    job = owner.call(receipt + "/label", "POST", opts)
    assert job["id"] == saved["jobId"]
    assert owner.call(receipt + "/label", "POST", opts) == job
    claimed = offline_agent.poll(LABEL)
    assert claimed["id"] == saved["jobId"]
    assert claimed["payload"]["notes"] == "Checked fixture figure" and claimed["payload"]["price"] == "USD 2.50"
    assert offline_agent.result(claimed, evidence={"submittedAt": utc_now(), "spoolJobId": "offline-control"})["state"] == "submitted"
    assert owner.call(receipt + "/label", "POST", opts)["state"] == "submitted"
    assert len(owner.call(f"{STATIONS}/jobs?receiptId={receipt_id}")["jobs"]) == 1


def exercise_reassignment(instance, owner, agent, station):
    old = Agent(instance)
    _, previous = enroll(owner, old, "Revoked assignment control")
    catalog = item(owner, "minifigure", "FROZEN-FIG", "Original bag name")
    purchase_id = purchase(owner, "Reassigned label API control", 1)
    receipt = write(owner, "receiving/deliveries", 1, purchaseId=purchase_id, reference="Frozen bag label", catalogId=catalog,
        quantity=1, itemCostMinor=None, intakeLabel={"catalogId": catalog, "catalogRevision": 1, "stationId": previous,
            "mode": "queued", "labelNotes": "Frozen bag notes"})
    owner.call(f"{STATIONS}/{previous}/revoke", "POST")
    write(owner, "catalog", 1, id=catalog, itemType="minifigure", itemNumber="CHANGED-FIG", variant=None,
        name="Renamed catalog figure", colorId=None, colorState="not-applicable", condition="new", completeness="complete",
        source="Fictional intake catalog", license="operator-owned", mapping="confirmed")
    path = EVIDENCE + "/" + receipt
    saved = owner.call(path)["labelIntent"]
    body = {"expectedJobId": saved["jobId"], "stationId": station, "confirmedNoSubmission": True}
    agent.poll(*CAPABILITIES)
    assert owner.call(f"{STATIONS}/{station}/jobs", "POST",
        {"commandId": unique_id(), "kind": LABEL, "receiptId": receipt, "mode": "queued"}, expected=409)["code"] == "intake_label_assignment_changed"
    assert owner.call(path + "/label-reassignment", "POST", {**body, "confirmedNoSubmission": False}, expected=400)["code"] == "invalid_station_request"
    changed = owner.call(path + "/label-reassignment", "POST", body)
    assert changed["stationId"] == station and changed["jobId"] != saved["jobId"]
    assert owner.call(path + "/label-reassignment", "POST", body, expected=409)["code"] == "intake_label_assignment_changed"
    held = owner.call(path + "/label", "POST", {})
    assert held["id"] == changed["jobId"] and held["state"] == "held"
    agent.poll(*CAPABILITIES)
    owner.call(f"{STATIONS}/{station}/jobs/{held['id']}/release", "POST", {"confirmedMedia": "2.25x1.25-inch"})
    claimed = agent.poll(*CAPABILITIES)
    payload = claimed["payload"]
    assert payload["itemNumber"] == "FROZEN-FIG" and payload["itemName"] == "Original bag name"
    assert payload["condition"] == "used" and payload["notes"] == "Frozen bag notes"
    assert agent.result(claimed, evidence={"submittedAt": utc_now(), "spoolJobId": "reassign-control"})["state"] == "submitted"
    assert len(owner.call(f"{STATIONS}/jobs?receiptId={receipt}")["jobs"]) == 1


def respond(agent, stop, labels, restart, *, initial_tare_failure=None):
    tare = None
    restarted = False
    while not stop.is_set():
        if not restarted and restart.exists():
            restarted = True
            tare = None
        capabilities = (CAMERA, TARE, LABEL) if tare is None else CAPABILITIES
        job = agent.poll(*capabilities)
        if job is None:
            stop.wait(.35)
            continue
        kind = job["kind"]
        if kind == CAMERA:
            result = camera_reading()
        elif kind == TARE:
            if initial_tare_failure:
                failed = agent.result(job, "failed_before_effect", scale_failure=initial_tare_failure)
                assert failed["state"] == "failed_before_effect"
                initial_tare_failure = None
                continue
            result = {"sampledAt": utc_now()}
        elif kind == SAMPLE:
            assert job["payload"]["tareJobId"] == tare
            result = {"sampledAt": utc_now(), "grams": 6.25, "stable": True, "tareJobId": job["payload"]["tareJobId"]}
        else:
            labels.append(job["payload"])
            result = {"submittedAt": utc_now(), "spoolJobId": "fictional-spool-" + str(len(labels))}
        assert agent.result(job, evidence=result)["state"] in ("succeeded", "submitted")
        if kind == TARE:
            tare = job["id"]


def qualify_intake_receiving(lab, port, browser, run_tests):
    with isolated_instance(lab, "intake-receiving", port) as instance:
        owner = signed_in(browser, instance)
        agent = Agent(instance)
        _, station = enroll(owner, agent, "Fictional intake station")
        part = item(owner, "part", PART, "Training plate", 7)
        mini = item(owner, "minifigure", MINIFIG, "Training minifigure")
        exercise_receipt(owner, agent, station, part)
        exercise_offline_label(instance, owner, mini)
        exercise_reassignment(instance, owner, agent, station)
        second_agent = Agent(instance)
        enroll(owner, second_agent, "Fictional replacement printer")
        browser_purchase = purchase(owner, "Intake browser purchase", 8)
        labels = []
        stop = Event()
        restart = lab / "restart-intake-agent"
        with ThreadPoolExecutor(2) as pool:
            thread = pool.submit(respond, agent, stop, labels, restart)
            second = pool.submit(respond, second_agent, stop, labels, restart)
            try:
                with patch.dict("os.environ", {"BV_INTAKE_RESTART_MARKER": str(restart)}):
                    run_tests(instance, "intake-receiving")
            finally:
                stop.set()
                thread.result()
                second.result()
        assert len(labels) == 2 and labels[0] == labels[1]
        assert labels[0]["itemNumber"] == MINIFIG and labels[0]["quantity"] == 1
        assert labels[0]["notes"] == "Accessories inspected" and labels[0]["price"] == "USD 12.50"
        receipt = labels[0]["receiptId"]
        current = owner.call("receiving/current?holds=true&losses=true")["purchases"]
        saved = next(row for row in current if row["id"] == browser_purchase)
        assert saved["revision"] == 3 and len(saved["deliveries"]) == 2
        batch = next(row for row in saved["deliveries"] if row["catalogId"] == part)
        assert batch["quantity"] == 3 and batch["itemCostMinor"] == 0.5
        # The documented total is five thousandths. All three shares reconcile.
        assert instance.sql(f"""
            SELECT array_agg(brickvault.basis_slot_amount(int4multirange(int4range(i,i+1)),
                d.quantity,d.item_cost_minor,d.item_cost_extra_digits) ORDER BY i) = ARRAY[0.1,0.2,0.2]
            FROM brickvault.deliveries d CROSS JOIN LATERAL generate_series(0,d.quantity-1) i
            WHERE d.id='{batch["id"]}'
        """) == "t"
        assert any(row["id"] == receipt and row["catalogId"] == mini and row["quantity"] == 1 for row in saved["deliveries"])
