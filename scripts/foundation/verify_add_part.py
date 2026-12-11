"""Exercise the single-request Add Part write and advisory reads in disposable PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from uuid import UUID

from verify_focused import isolated_instance
from verify_intake_receiving import EVIDENCE, PART, WEIGHTS, camera_reading, emit_device, item, purchase, signed_in
from verify_intake_stations import Agent, CAMERA, SAMPLE, STATIONS, TARE, enroll, unique_id, utc_now, write
from verify_pooled_offers import FULL_SET


ADD_PART = "receiving/intake/add-part"
CAPACITY = {"X-BV-Location-Contract": "2"}


def save(client, body, *, expected=200, price_scale=True):
    return client.call(ADD_PART, "POST", body, headers=CAPACITY, expected=expected, price_scale=price_scale)


def bin_with_capacity(client, code, limit):
    location = write(client, "locations", 0, code=code, name="Fictional Add Part bin " + code)
    if limit is not None:
        client.call("locations/capacities", "POST", {"commandId": unique_id(), "expectedRevision": 1,
            "locationId": location, "pieceLimit": limit, "reason": "Capacity measured for the isolated fixture"})
    return location


def base_request(catalog_id, purchase_id, bin_id, code):
    return {"commandId": unique_id(), "purchaseId": purchase_id, "expectedRevision": 1,
        "catalogId": catalog_id, "catalogRevision": 1, "locationId": bin_id, "confirmedLocationCode": code,
        "quantity": 3, "itemCostMinor": None}


def accepted_evidence(client, agent, station, catalog_id):
    draft = unique_id()
    weight = client.call(WEIGHTS, "POST", {"commandId": unique_id(), "expectedRevision": 0,
        "catalogId": catalog_id, "catalogRevision": 1, "gramsPerPiece": 2, "source": "Witnessed reference sample"})
    camera = emit_device(client, agent, station, draft, CAMERA, camera_reading)
    tare = emit_device(client, agent, station, draft, TARE, lambda: {"sampledAt": utc_now()})
    sample = emit_device(client, agent, station, draft, SAMPLE,
        lambda: {"sampledAt": utc_now(), "grams": 6, "stable": True, "tareJobId": tare}, tare=tare)
    return {"draftId": draft, "catalogId": catalog_id, "catalogRevision": 1,
        "camera": {"stationId": station, "jobId": camera, "candidateIndex": 0},
        "scale": {"stationId": station, "tareJobId": tare, "sampleJobId": sample, "weightId": weight["entityId"]}}


def exercise_atomic_receiving(instance, owner, peer, catalog, guide_station, preferred, small):
    first_purchase = purchase(owner, "Atomic intake test", 7)
    request = base_request(catalog, first_purchase, preferred, "INTAKE-MATCH")
    request["intakeConfirmation"] = accepted_evidence(owner, *guide_station, catalog)
    request["draftPrice"] = {"currency": "IQD", "unitPriceMinor": 1234}
    receipt_route = f"{ADD_PART}/{request['commandId']}"
    assert owner.call(receipt_route, expected=404)["code"] == "add_part_receipt_missing"

    wrong_bin = {**request, "locationId": small, "confirmedLocationCode": "INTAKE-SMALL"}
    rejected = save(owner, wrong_bin, expected=409)
    assert rejected["code"] == "location_capacity_exceeded" and rejected["capacity"]["requestedNetQuantity"] == 3
    assert save(owner, request, expected=426, price_scale=False)["code"] == "offer_price_client_upgrade_required"
    assert owner.call(receipt_route, expected=404)["code"] == "add_part_receipt_missing"
    assert instance.sql(f"""
        SELECT revision,(SELECT count(*) FROM brickvault.deliveries d WHERE d.purchase_id=p.id)
        FROM brickvault.purchases p WHERE p.id='{first_purchase}'
        """) == "1|0", "Capacity rejection retained part of the combined write."

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda client: save(client, request), (owner, peer)))
    stored = results[0]
    assert stored == results[1] == owner.call(receipt_route)
    assert stored["purchaseRevision"] == 4 and stored["purchaseId"] == first_purchase and stored["offerId"] is not None
    assert save(owner, {**request, "draftPrice": {"currency": "IQD", "unitPriceMinor": 1235}}, expected=409)["code"] == "command_mismatch"

    delivery = stored["deliveryId"]
    position = stored["placementId"]
    offer = stored["offerId"]
    evidence = owner.call(f"{EVIDENCE}/{delivery}")
    assert evidence["camera"]["confirmedColorId"] == 7 and evidence["scale"]["confirmedQuantity"] == 3
    assert evidence["camera"]["jobId"] == request["intakeConfirmation"]["camera"]["jobId"]
    assert evidence["scale"]["sampleJobId"] == request["intakeConfirmation"]["scale"]["sampleJobId"]
    assert instance.sql(f"""
        SELECT d.item_cost_minor IS NULL,p.location_code,o.currency,o.unit_price_minor,o.price_scale_verified,
            s.quantity,b.quantity,NOT EXISTS(SELECT FROM brickvault.sim_publication_intents WHERE offer_id=o.id)
        FROM brickvault.deliveries d JOIN brickvault.placements p ON p.delivery_id=d.id
        JOIN brickvault.current_placement_stock s ON s.id=p.id JOIN brickvault.offer_backing b ON b.placement_id=p.id
        JOIN brickvault.offers o ON o.id=b.offer_id WHERE d.id='{delivery}' AND p.id='{position}' AND o.id='{offer}'
        """) == "t|INTAKE-MATCH|IQD|1234|t|3|3|t"

    putaway_id = instance.sql(f"SELECT command_id FROM brickvault.placements WHERE id='{position}'")
    offer_id = instance.sql(f"SELECT command_id FROM brickvault.offers WHERE id='{offer}'")
    putaway = {"commandId": putaway_id, "purchaseId": first_purchase, "expectedRevision": 2, "deliveryId": delivery,
        "catalogId": catalog, "confirmedCatalogRevision": 1, "locationId": preferred,
        "confirmedLocationCode": "INTAKE-MATCH", "quantity": 3}
    draft = {"commandId": offer_id, "purchaseId": first_purchase, "expectedRevision": 3, "catalogId": catalog,
        "unitPriceMinor": 1234, "currency": "IQD", "backing": [{"placementId": position, "quantity": 3}]}
    for path, body in (("receiving/putaway", putaway), ("receiving/offers", draft)):
        assert owner.call(path, "POST", body, expected=409)["code"] == "command_mismatch"
    assert owner.call("receiving/deliveries", "POST", {"commandId": request["commandId"], "purchaseId": first_purchase,
        "expectedRevision": 1, "reference": "Different public shape", "catalogId": catalog,
        "quantity": 3, "itemCostMinor": None}, expected=409)["code"] == "command_mismatch"

    agent, station = guide_station
    retained = request["intakeConfirmation"]["scale"]
    draft_id = unique_id()
    next_camera = emit_device(owner, agent, station, draft_id, CAMERA, camera_reading)
    next_sample = emit_device(owner, agent, station, draft_id, SAMPLE,
        lambda: {"sampledAt": utc_now(), "grams": 6, "stable": True, "tareJobId": retained["tareJobId"]}, tare=retained["tareJobId"])
    next_proof = {**request["intakeConfirmation"], "draftId": draft_id,
        "camera": {"stationId": station, "jobId": next_camera, "candidateIndex": 0},
        "scale": {**retained, "sampleJobId": next_sample}}
    later = {**request, "commandId": unique_id(), "expectedRevision": 4, "intakeConfirmation": next_proof, "draftPrice": None}
    saved_later = save(owner, later)
    assert saved_later["offerId"] is None and saved_later["purchaseRevision"] == 6
    next_trace = owner.call(f"{EVIDENCE}/{saved_later['deliveryId']}")
    assert next_trace["camera"]["jobId"] == next_camera != evidence["camera"]["jobId"]
    assert next_trace["scale"]["tareJobId"] == evidence["scale"]["tareJobId"]
    assert next_trace["scale"]["sampleJobId"] == next_sample != evidence["scale"]["sampleJobId"]
    assert owner.call(receipt_route) == stored and save(owner, request) == stored
    assert instance.sql(f"SELECT count(*) FROM brickvault.offers WHERE purchase_id='{first_purchase}'") == "1"
    # Even an explicitly chosen standalone ID in a missing child slot cannot alter the original result.
    hashed = bytearray(sha256(f"brickvault/receiving/add-part/{saved_later['correlationId']}/offer".encode()).digest()[:16])
    hashed[6] = (hashed[6] & 0x0F) | 0x80
    hashed[8] = (hashed[8] & 0x3F) | 0x80
    independent = owner.call("receiving/offers", "POST", {"commandId": str(UUID(bytes=bytes(hashed))), "purchaseId": first_purchase,
        "expectedRevision": 6, "catalogId": catalog, "unitPriceMinor": 100, "currency": "USD",
        "backing": [{"placementId": saved_later["placementId"], "quantity": 1}]})
    assert independent["revision"] == 7
    assert owner.call(f"{ADD_PART}/{later['commandId']}") == saved_later and save(owner, later) == saved_later
    exercise_tare_invalidation(instance, owner, agent, station, catalog, preferred, retained)
    return offer


def exercise_tare_invalidation(instance, owner, agent, station, catalog, preferred, previous):
    purchase_id = purchase(owner, "Tare invalidation test", 3)
    request = base_request(catalog, purchase_id, preferred, "INTAKE-MATCH")
    draft = unique_id()
    old_tare = previous["tareJobId"]
    older_sample = emit_device(owner, agent, station, draft, SAMPLE,
        lambda: {"sampledAt": utc_now(), "grams": 6, "stable": True, "tareJobId": old_tare}, tare=old_tare)
    current_tare = emit_device(owner, agent, station, unique_id(), TARE, lambda: {"sampledAt": utc_now()})
    proof = {"draftId": draft, "catalogId": catalog, "catalogRevision": 1, "camera": None,
        "scale": {**previous, "sampleJobId": older_sample}}
    assert save(owner, {**request, "intakeConfirmation": proof}, expected=409)["code"] == "station_tare_mismatch"

    fresh_sample = emit_device(owner, agent, station, draft, SAMPLE,
        lambda: {"sampledAt": utc_now(), "grams": 6, "stable": True, "tareJobId": current_tare}, tare=current_tare)
    fresh_scale = {**previous, "sampleJobId": fresh_sample, "tareJobId": current_tare}
    other = Agent(instance)
    _, other_station = enroll(owner, other, "Fictional unrelated scale station")
    other.poll(TARE, SAMPLE)
    queue = {"commandId": unique_id(), "kind": SAMPLE, "draftId": draft, "tareJobId": current_tare}
    assert owner.call(f"{STATIONS}/{other_station}/jobs", "POST", queue, expected=409)["code"] == "station_tare_mismatch"
    assert save(owner, {**request, "intakeConfirmation": {**proof, "scale": {**fresh_scale, "stationId": other_station}}},
        expected=409)["code"] == "station_evidence_unavailable"
    assert save(owner, {**request, "intakeConfirmation": {**proof, "draftId": unique_id(), "scale": fresh_scale}},
        expected=409)["code"] == "station_evidence_unavailable"

    # Age the measurement without aging its server receipt, so both sources of freshness are checked.
    def age(job):
        instance.sql(f"""
            UPDATE brickvault.intake_station_jobs SET evidence=jsonb_set(evidence,'{{sampledAt}}',
                to_jsonb(clock_timestamp()-interval '11 minutes')) WHERE id='{job}';
            """, role="bv_migrator")

    age(fresh_sample)
    assert save(owner, {**request, "intakeConfirmation": {**proof, "scale": fresh_scale}},
        expected=409)["code"] == "station_evidence_unavailable"
    age(current_tare)
    agent.poll(TARE, SAMPLE)
    assert owner.call(f"{STATIONS}/{station}/jobs", "POST", queue, expected=409)["code"] == "station_tare_mismatch"
    assert instance.sql(f"SELECT revision FROM brickvault.purchases WHERE id='{purchase_id}'") == "1"


def exercise_contents_and_label(instance, owner, active_bin):
    set_id = item(owner, "set", "FICTIONAL-BOXED-SET", "Fictional boxed set")
    purchase_id = purchase(owner, "Combined boxed set receipt", 3)
    request = {**base_request(set_id, purchase_id, active_bin, "INTAKE-ROOM"), "itemCostMinor": 175, "amountScaleVersion": 1,
        "draftPrice": {"currency": "USD", "unitPriceMinor": 600}, "setContents": FULL_SET}
    boxed = save(owner, request)
    assert instance.sql(f"""
        SELECT d.set_contents,p.set_contents,o.set_contents,d.item_cost_minor,d.item_cost_scale_verified
        FROM brickvault.deliveries d JOIN brickvault.placements p ON p.delivery_id=d.id
        JOIN brickvault.offers o ON o.id='{boxed['offerId']}' WHERE d.id='{boxed['deliveryId']}'
        """) == "3|3|3|175|t"

    dinar_purchase = write(owner, "receiving/purchases", 0, reference="Fictional IQD cost precision",
        source="Fictional supplier", currency="IQD", orderedQuantity=3, pendingChargeMinor=None)
    dinar = {**base_request(set_id, dinar_purchase, active_bin, "INTAKE-ROOM"), "itemCostMinor": 175,
        "setContents": FULL_SET}
    assert save(owner, dinar, expected=400)["code"] == "invalid_receiving"
    assert instance.sql(f"SELECT count(*) FROM brickvault.deliveries WHERE purchase_id='{dinar_purchase}'") == "0"
    precise = save(owner, {**dinar, "amountScaleVersion": 1})
    assert instance.sql(f"""
        SELECT p.currency,d.item_cost_minor,d.item_cost_scale_verified FROM brickvault.deliveries d
        JOIN brickvault.purchases p ON p.id=d.purchase_id WHERE d.id='{precise['deliveryId']}'
        """) == "IQD|175|t"

    disconnected = Agent(instance)
    _, station = enroll(owner, disconnected, "Fictional disconnected minifigure printer")
    figure = item(owner, "minifigure", "FICTIONAL-COMBINED-MINI", "Fictional bagged figure")
    purchase_id = purchase(owner, "Combined minifigure receipt", 1)
    request = {**base_request(figure, purchase_id, active_bin, "INTAKE-ROOM"), "quantity": 1,
        "draftPrice": {"currency": "USD", "unitPriceMinor": 325},
        "intakeLabel": {"catalogId": figure, "catalogRevision": 1, "stationId": station, "mode": "direct",
            "confirmedMedia": "2.25x1.25-inch", "labelNotes": "Fictional accessory", "labelPrice": 3.25, "labelCurrency": "USD"}}
    saved = save(owner, request)
    receipt = f"{EVIDENCE}/{saved['deliveryId']}"
    label = owner.call(receipt)["labelIntent"]
    assert label["stationId"] == station and label["labelNotes"] == "Fictional accessory" and label["labelPrice"] == 3.25
    assert owner.call(receipt + "/label", "POST", {"confirmedMedia": "2.25x1.25-inch"}, expected=409)["code"] == "station_capability_offline"
    assert owner.call(f"{ADD_PART}/{request['commandId']}") == saved and saved["placementId"] is not None
    return figure, saved["offerId"]


def seed_cached_guide(instance, offer, rule_id, *, number=PART, kind="PART", color=7, inventory_id=55001):
    sweep, binding, bind_command, attempt, wrong = [unique_id() for _ in range(5)]
    scope = {"source": "bricklink-simulator", "itemType": kind, "itemNumber": number, "condition": "U", "colorId": color,
        "guideType": "sold", "currency": "USD", "coverage": "item-condition-color"}
    result = {"minimum": "1.00", "maximum": "2.00", "average": "1.005", "quantityWeighted": "1.20", "sampleCount": 5, "quantity": 8}
    instance.sql(f"""
        BEGIN;
        INSERT INTO brickvault.sim_inventory_sweeps(id,sequence_no)
        SELECT '{sweep}',COALESCE(MAX(sequence_no),0)+1 FROM brickvault.sim_inventory_sweeps;
        INSERT INTO brickvault.sim_inventory_scopes(sweep_id,scope,status) VALUES ('{sweep}','Y','read');
        INSERT INTO brickvault.sim_inventory_lots(sweep_id,scope,inventory_id,item_number,item_type,condition,color_id,quantity,description)
        VALUES ('{sweep}','Y',{inventory_id},'{number}','{kind}','U',{color},3,'Fictional cached price source');
        INSERT INTO brickvault.commands(command_id,kind,digest,entity_id,revision,correlation_id)
        VALUES ('{bind_command}','sim-lot-bind',decode(repeat('ff',32),'hex'),'{binding}',1,gen_random_uuid());
        INSERT INTO brickvault.sim_lot_bindings(id,command_id,sweep_id,inventory_id,offer_id,reason,offer_evidence)
        VALUES ('{binding}','{bind_command}','{sweep}',{inventory_id},'{offer}','Fictional cached price evidence','{{}}');
        INSERT INTO brickvault.pricing_commands(id,kind,digest) VALUES
        ('{attempt}','refresh',repeat('a',64)),('{wrong}','refresh',repeat('b',64));
        INSERT INTO brickvault.pricing_guide_attempts(id,binding_id,rule_id,scope) VALUES
        ('{attempt}','{binding}','{rule_id}','{json.dumps(scope)}'),
        ('{wrong}','{binding}','{rule_id}','{json.dumps({**scope, 'colorId': 4})}');
        INSERT INTO brickvault.pricing_guide_results(attempt_id,status,evidence) VALUES
        ('{attempt}','observed','{json.dumps(result)}'),('{wrong}','observed','{json.dumps({**result, 'average': '1.80'})}');
        COMMIT;
        """, role="bv_migrator")
    return attempt


def exercise_guide(instance, owner, catalog, offer, figure, figure_offer):
    path = f"{ADD_PART}/price-guide?catalogId={catalog}&catalogRevision=1&currency=USD"
    assert owner.call(path)["reason"] == "rule_required"
    rule = owner.call("pricing/rules", "POST", {"commandId": unique_id(), "currency": "USD", "expectedRevision": 0,
        "guideType": "sold", "statistic": "average", "multiplierBasisPoints": 10000, "maxAgeHours": 24,
        "reason": "Fictional cached guide configuration"})
    assert owner.call(path)["reason"] == "guide_unavailable"
    attempt = seed_cached_guide(instance, offer, rule["id"])
    guide = owner.call(path)
    assert guide["reason"] is None and guide["rule"]["id"] == rule["id"] and guide["observation"]["id"] == attempt
    assert guide["recommendation"]["price"] == {"currency": "USD", "scale": 2, "minor": 101}
    assert guide["recommendation"]["guideAttemptId"] == attempt
    instance.sql(f"""
        UPDATE brickvault.pricing_guide_results SET recorded_at=clock_timestamp()-interval '2 days' WHERE attempt_id='{attempt}';
        """, role="bv_migrator")
    aged = owner.call(path)
    assert aged["reason"] == "guide_expired" and aged["recommendation"] is None and aged["observation"]["id"] == attempt
    figure_path = f"{ADD_PART}/price-guide?catalogId={figure}&catalogRevision=1&currency=USD"
    assert owner.call(figure_path)["reason"] == "guide_unavailable"
    attempt = seed_cached_guide(instance, figure_offer, rule["id"], number="FICTIONAL-COMBINED-MINI", kind="MINIFIG", color=0,
        inventory_id=55002)
    figure_guide = owner.call(figure_path)
    assert figure_guide["observation"]["id"] == attempt and figure_guide["observation"]["scope"]["colorId"] == 0
    assert figure_guide["recommendation"]["price"]["minor"] == 101


def qualify_add_part(lab, port, browser):
    with isolated_instance(lab, "add-part", port) as instance:
        owner = signed_in(browser, instance)
        peer = signed_in(browser, instance)
        catalog = item(owner, "part", PART, "Fictional plate", 7)
        exact = bin_with_capacity(owner, "INTAKE-MATCH", 12)
        spare = bin_with_capacity(owner, "INTAKE-ROOM", 100)
        small = bin_with_capacity(owner, "INTAKE-SMALL", 2)
        bin_with_capacity(owner, "INTAKE-OPEN", None)
        archived = bin_with_capacity(owner, "INTAKE-ARCHIVED", None)
        owner.call("locations/archives", "POST", {"commandId": unique_id(), "locationId": archived, "expectedRevision": 1,
            "confirmedLabel": "INTAKE-ARCHIVED", "reason": "Fictional bin withdrawn", "expectedPhysicalQuantity": 0,
            "expectedPositionCount": 0})
        opening = base_request(catalog, purchase(owner, "Opening matched stock", 2), exact, "INTAKE-MATCH")
        seed = save(owner, {**opening, "quantity": 2})
        assert seed["offerId"] is None
        bins = owner.call(f"{ADD_PART}/bins?catalogId={catalog}&catalogRevision=1&quantity=3")["bins"]
        assert [row["location"]["id"] for row in bins][:2] == [exact, spare]
        assert bins[0]["matchingQuantity"] == 2 and bins[0]["remainingQuantity"] == 10
        assert bins[-1]["remainingQuantity"] is None
        assert {small, archived}.isdisjoint(row["location"]["id"] for row in bins)
        owner.call(f"{ADD_PART}/bins?catalogId={catalog}&catalogRevision=2&quantity=3", expected=409)
        agent = Agent(instance)
        _, station = enroll(owner, agent, "Fictional confirmed intake station")
        offer = exercise_atomic_receiving(instance, owner, peer, catalog, (agent, station), exact, small)
        figure, figure_offer = exercise_contents_and_label(instance, owner, spare)
        exercise_guide(instance, owner, catalog, offer, figure, figure_offer)
        print("Single Add Part save, exact retry/readback, capacity rollback, recorded station evidence, unsubmitted label intent and cached guidance passed.", flush=True)
