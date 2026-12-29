"""Exercise intake station dispatch through private HTTPS with fictional device evidence."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import secrets
import urllib.error
import urllib.request
from uuid import uuid4

from instance import Instance, init
from recovery import activate, backup, restore, signatures
from runtime import start, stop
from verify_focused import isolated_instance


STATIONS = "intake-stations"
AGENT = "intake-station-agent"
CAMERA = "camera_recognition"
TARE = "scale_tare"
SAMPLE = "scale_sample"
LABEL = "minifig_label"


def unique_id():
    return str(uuid4())


def utc_now():
    return datetime.now(timezone.utc).isoformat()


class Agent:
    def __init__(self, instance, token=None):
        from verify import verification_transport

        self.origin = instance.origin
        self.client = urllib.request.build_opener(urllib.request.ProxyHandler({}), verification_transport(instance))
        self.token = token

    def call(self, path, body, *, expected=200, headers=None):
        request_headers = {"Content-Type": "application/json", **(headers or {})}
        if self.token is not None:
            request_headers["Authorization"] = "Bearer " + self.token
        request = urllib.request.Request(self.origin + f"/api/v1/{AGENT}/{path}",
                                         method="POST", data=json.dumps(body).encode(), headers=request_headers)
        try:
            reply = self.client.open(request, timeout=10)
        except urllib.error.HTTPError as error:
            reply = error
        with reply:
            assert reply.status in ((expected,) if isinstance(expected, int) else expected), (
                f"Station {path.split('/')[0]} returned {reply.status}; expected {expected}.")
            return json.load(reply)

    def poll(self, *capabilities, version=1, expected=200):
        result = self.call("poll", {"agentVersion": "simulated-1.0", "protocolVersion": version,
                                    "capabilities": list(capabilities)}, expected=expected)
        return result["job"] if expected == 200 else result

    def result(self, job, outcome="succeeded", evidence=None, *, scale_failure=None, expected=200):
        headers = {"X-BrickVault-Scale-Failure": scale_failure} if scale_failure is not None else None
        return self.call(f"jobs/{job['id']}/result", {"dispatchToken": job["dispatchToken"],
                          "outcome": outcome, "evidence": evidence}, headers=headers, expected=expected)


def enroll(owner, agent, name):
    enrollment = owner.call(STATIONS, "POST", {"name": name})
    assert enrollment["station"]["state"] == "pairing"
    pairing = {"pairingCode": enrollment["pairingCode"], "protocolVersion": 1, "agentVersion": "simulated-1.0"}
    accepted = agent.call("pair", pairing)
    denied = agent.call("pair", pairing, expected=401)
    assert denied["code"] == "station_credential_denied"
    assert accepted["workspaceId"] == owner.lineage and accepted["stationId"] == enrollment["station"]["id"]
    agent.token = accepted["agentToken"]
    return enrollment, accepted["stationId"]


def write(owner, route, revision, **body):
    return owner.call(route, "POST", {"commandId": unique_id(), "expectedRevision": revision, **body})["entityId"]


def receipt(owner, kind, reference):
    catalog = write(owner, "catalog", 0, itemType=kind, itemNumber=reference, variant=None,
                    name=f"Fictional {reference}", colorId=None, colorState="not-applicable", condition="used",
                    completeness="complete", source="Intake station fixture", license="operator-owned", mapping="confirmed")
    purchase = write(owner, "receiving/purchases", 0, reference=reference, source="Fictional receiving",
                     currency="USD", orderedQuantity=2, pendingChargeMinor=None)
    return write(owner, "receiving/deliveries", 1, purchaseId=purchase, reference=reference, quantity=2,
                 catalogId=catalog, itemCostMinor=100)


def advance_job_clock(instance, job_id):
    instance.sql(f"""
        UPDATE brickvault.intake_station_jobs SET created_at=clock_timestamp()-interval '120 seconds',
          dispatched_at=clock_timestamp()-interval '110 seconds',execute_before=clock_timestamp()-interval '65 seconds'
        WHERE id='{job_id}';
        """, role="bv_migrator")


def qualify_device_jobs(owner, station, different_station):
    first, first_id = station
    second, second_id = different_station
    jobs_route = f"{STATIONS}/{first_id}/jobs"
    different_route = f"{STATIONS}/{second_id}/jobs"
    draft = unique_id()
    camera = {"commandId": unique_id(), "kind": CAMERA, "draftId": draft}
    assert owner.call(jobs_route, "POST", camera, expected=409)["code"] == "station_capability_offline"
    assert first.poll(CAMERA, TARE, SAMPLE, LABEL) is None
    assert first.poll(CAMERA, version=2, expected=409)["code"] == "station_protocol_unsupported"
    assert second.poll(CAMERA, TARE, SAMPLE, LABEL) is None
    created = owner.call(jobs_route, "POST", camera)
    assert created["stationId"] == first_id and created["draftId"] == draft and created["state"] == "queued"
    assert owner.call(jobs_route, "POST", camera) == created
    assert owner.call(jobs_route, "POST", {**camera, "draftId": unique_id()}, expected=409)["code"] == "station_command_reused"
    assert second.poll(CAMERA) is None
    owner.call(f"{different_route}/{created['id']}", expected=404)
    with ThreadPoolExecutor(2) as pool:
        attempts = list(pool.map(lambda _: first.poll(CAMERA, TARE, SAMPLE, LABEL), range(2)))
    job, = [attempt for attempt in attempts if attempt is not None]
    assert job["id"] == created["id"] and job["payload"] == {}
    assert second.result(job, "uncertain", expected=404)["code"] == "station_target_missing"
    first.result({**job, "dispatchToken": secrets.token_urlsafe(32)}, "uncertain", expected=401)
    first.result(job, evidence={"capturedAt": utc_now(), "candidates": [], "image": "not allowed"}, expected=400)
    first.result(job, "failed_before_effect", scale_failure="no_reports", expected=400)
    evidence = {"capturedAt": utc_now(), "candidates": [
        {"itemType": "part", "itemNumber": "fiction-303", "name": "Fictional brick", "colorName": "Blue", "confidence": 0.8},
        {"itemType": "part", "itemNumber": "fiction-307", "name": "Fictional slope", "colorName": None, "confidence": 0.2}],
        "colors": [{"name": "Blue", "confidence": 0.7}, {"name": "Red", "confidence": 0.3}]}
    assert first.result(job, evidence=evidence) == {"jobId": job["id"], "state": "succeeded"}
    assert first.result(job, evidence=evidence)["state"] == "succeeded"
    first.result(job, "failed_before_effect", expected=409)
    recorded = owner.call(f"{jobs_route}/{job['id']}")
    assert recorded["evidence"]["candidates"] == evidence["candidates"]
    assert recorded["evidence"]["colors"] == evidence["colors"]
    assert first.poll(CAMERA, TARE, SAMPLE, LABEL) is None

    sample_command = {"kind": SAMPLE, "draftId": draft, "commandId": unique_id()}
    assert owner.call(jobs_route, "POST", sample_command, expected=409)["code"] == "station_tare_mismatch"
    failed_tare = {"kind": TARE, "draftId": draft, "commandId": unique_id()}
    problem = owner.call(jobs_route, "POST", failed_tare)
    claimed = first.poll(CAMERA, TARE, SAMPLE, LABEL)
    assert claimed["id"] == problem["id"]
    diagnostic = {"reason": "no_reports"}
    first.result(claimed, "uncertain", scale_failure="no_reports", expected=400)
    first.result(claimed, "failed_before_effect", scale_failure="arbitrary_device_text", expected=400)
    first.result(claimed, "failed_before_effect", diagnostic, scale_failure="no_reports", expected=400)
    failed = first.result(claimed, "failed_before_effect", scale_failure="no_reports")
    assert failed["state"] == "failed_before_effect"
    assert first.result(claimed, "failed_before_effect", scale_failure="no_reports") == failed
    first.result(claimed, "failed_before_effect", scale_failure="unstable_readings", expected=409)
    opt_in = {"X-BrickVault-Scale-Diagnostics": "1"}
    assert owner.call(f"{jobs_route}/{problem['id']}")["evidence"] is None
    assert owner.call(f"{jobs_route}/{problem['id']}", headers=opt_in)["evidence"] == diagnostic
    assert owner.call(jobs_route, "POST", failed_tare)["evidence"] is None
    assert owner.call(jobs_route, "POST", failed_tare, headers=opt_in)["evidence"] == diagnostic
    for headers, expected_evidence in ((None, None), (opt_in, diagnostic)):
        row = next(row for row in owner.call(jobs_route, headers=headers)["jobs"] if row["id"] == problem["id"])
        assert row["evidence"] == expected_evidence
    assert first.poll(CAMERA, TARE, SAMPLE, LABEL) is None
    assert owner.call(jobs_route, "POST", {**sample_command, "tareJobId": problem["id"]}, expected=409)["code"] == "station_tare_mismatch"

    tare_request = {"kind": TARE, "draftId": draft, "commandId": unique_id()}
    tare = owner.call(jobs_route, "POST", tare_request)
    claimed = first.poll(CAMERA, TARE, SAMPLE, LABEL)
    assert claimed["id"] == tare["id"]
    assert first.result(claimed, evidence={"sampledAt": utc_now()})["state"] == "succeeded"

    sample_command["tareJobId"] = tare["id"]
    assert second.poll(SAMPLE) is None
    assert owner.call(different_route, "POST", sample_command, expected=409)["code"] == "station_tare_mismatch"
    assert first.poll(CAMERA, TARE, SAMPLE, LABEL) is None
    sampled = owner.call(jobs_route, "POST", sample_command)
    claimed = first.poll(CAMERA, TARE, SAMPLE, LABEL)
    assert claimed["id"] == sampled["id"] and claimed["payload"] == {"tareJobId": tare["id"]}
    observations = {"sampledAt": utc_now(), "grams": 120.4, "stable": True, "tareJobId": tare["id"]}
    first.result(claimed, evidence={**observations, "tareJobId": unique_id()}, expected=409)
    assert first.result(claimed, evidence=observations)["state"] == "succeeded"
    assert owner.call(f"{jobs_route}/{claimed['id']}")["evidence"].items() >= observations.items()

    assert first.poll(CAMERA, TARE, SAMPLE, LABEL) is None
    created = owner.call(jobs_route, "POST", {**sample_command, "commandId": unique_id()})
    job = first.poll(CAMERA, TARE, SAMPLE, LABEL)
    assert job["id"] == created["id"]
    old_time = (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat()
    assert first.result(job, evidence={**observations, "sampledAt": old_time})["state"] == "uncertain"
    assert owner.call(f"{jobs_route}/{job['id']}")["evidence"] is None

    queued = owner.call(jobs_route, "POST", {**sample_command, "commandId": unique_id()})
    second_tare = owner.call(jobs_route, "POST", {**tare_request, "commandId": unique_id(), "draftId": unique_id()})
    claimed = first.poll(CAMERA, TARE, SAMPLE, LABEL)
    assert claimed["id"] == second_tare["id"]
    assert first.result(claimed, evidence={"sampledAt": utc_now()})["state"] == "succeeded"
    assert owner.call(f"{jobs_route}/{queued['id']}")["state"] == "cancelled"
    assert owner.call(jobs_route, "POST", {**sample_command, "commandId": unique_id()}, expected=409)["code"] == "station_tare_mismatch"


def qualify_label_jobs(instance, owner, station, different_station):
    first, first_id = station
    second, second_id = different_station
    jobs_route = f"{STATIONS}/{first_id}/jobs"
    different_route = f"{STATIONS}/{second_id}/jobs"
    part = receipt(owner, "part", "FICTION-PART")
    delivery = receipt(owner, "minifigure", "FICTION-913")
    request = {"commandId": unique_id(), "kind": LABEL, "receiptId": delivery}
    queued = {**request, "mode": "queued", "labelNotes": "Fictional stand included", "labelPrice": 12.5, "labelCurrency": "USD"}
    assert owner.call(jobs_route, "POST", {**queued, "receiptId": part}, expected=409)["code"] == "label_receipt_ineligible"
    assert owner.call(jobs_route, "POST", {**queued, "arbitraryBytes": "invalid"}, expected=400)["code"] == "invalid_json"
    owner.call(jobs_route, "POST", {**queued, "labelPrice": 12.543}, expected=400)
    owner.call(jobs_route, "POST", {**queued, "labelCurrency": None}, expected=400)
    setup = owner.call(jobs_route, "POST", queued)
    assert setup["state"] == "held" and setup["releasedAt"] is None
    assert owner.call(jobs_route, "POST", queued) == setup
    assert owner.call(jobs_route, "POST", {**queued, "labelNotes": "Changed after save"}, expected=409)["code"] == "station_command_reused"
    assert first.poll(LABEL) is None
    # Restarting the private server must preserve held state, credentials, and absence of a dispatch.
    stop(instance)
    start(instance)
    assert first.poll(LABEL) is None and owner.call(f"{jobs_route}/{setup['id']}")["state"] == "held"
    release_route = f"{jobs_route}/{setup['id']}/release"
    media = {"confirmedMedia": "2.25x1.25-inch"}
    owner.call(release_route, "POST", {"confirmedMedia": "wrong-size"}, expected=400)
    assert first.poll(LABEL) is None
    released = owner.call(release_route, "POST", media)
    assert released["state"] == "queued" and released["releasedAt"] is not None
    assert owner.call(release_route, "POST", media) == released
    different_job = {**request, "commandId": unique_id(), "mode": "direct", **media}
    assert second.poll(LABEL) is None
    owner.call(different_route, "POST", {**different_job, "confirmedMedia": None}, expected=400)
    assert owner.call(different_route, "POST", different_job, expected=409)["code"] == "label_recovery_required"
    job = first.poll(LABEL)
    assert job["id"] == setup["id"] and job["payload"] == {
        "receiptId": delivery, "itemNumber": "FICTION-913", "itemName": "Fictional FICTION-913", "condition": "used", "quantity": 2,
        "notes": "Fictional stand included", "price": "USD 12.50"}
    assert owner.call(release_route, "POST", media)["state"] == "dispatched"
    assert owner.call(f"{jobs_route}/{job['id']}/cancel", "POST", expected=409)["code"] == "label_queue_state_changed"
    assert first.poll(LABEL) is None, "A lost pull acknowledgement exposed a second dispatch."
    review_route = f"{jobs_route}/{job['id']}/review"
    review = {"outcome": "confirmed_not_printed", "note": "Inspected printer, previous job absent from spool queue."}
    owner.call(review_route, "POST", review, expected=409)
    advance_job_clock(instance, job["id"])
    assert owner.call(f"{jobs_route}/{job['id']}")["state"] == "uncertain"
    assert first.poll(LABEL) is None
    assert second.poll(LABEL) is None
    owner.call(different_route, "POST", {**different_job, "replacesJobId": job["id"]}, expected=409)
    assert owner.call(review_route, "POST", review)["state"] == "confirmed_not_printed"
    assert owner.call(review_route, "POST", review)["reviewNote"] == review["note"]
    first.result(job, "uncertain", expected=409)
    assert second.poll(LABEL) is None
    owner.call(different_route, "POST", {**different_job, "replacesJobId": job["id"], "labelNotes": "Changed copy"}, expected=400)
    retried = owner.call(different_route, "POST", {**different_job, "replacesJobId": job["id"]})
    assert retried["replacesJobId"] == job["id"] and first.poll(LABEL) is None
    reprint = second.poll(LABEL)
    assert reprint["id"] == retried["id"] and reprint["payload"] == job["payload"]
    submitted = {"spoolJobId": "fictional-spool-1", "submittedAt": utc_now()}
    assert second.result(reprint, evidence=submitted)["state"] == "submitted"
    assert second.result(reprint, evidence=submitted)["state"] == "submitted"
    owner.call(jobs_route, "POST", {**request, "commandId": unique_id(), "mode": "queued", "replacesJobId": reprint["id"]}, expected=409)
    outcome = owner.call(f"{different_route}/{reprint['id']}/review", "POST", {
        "outcome": "confirmed_printed", "note": "Inspected the physical label and matching receipt."})
    assert outcome["state"] == "confirmed_printed" and outcome["evidence"]["spoolJobId"] == "fictional-spool-1"
    assert [item["id"] for item in owner.call(f"{STATIONS}/jobs?receiptId={delivery}")["jobs"]] == [reprint["id"], job["id"]]
    assert [item["id"] for item in owner.call(f"{jobs_route}?receiptId={delivery}")["jobs"]] == [job["id"]]

    held = owner.call(jobs_route, "POST", {"commandId": unique_id(), "kind": LABEL, "mode": "queued",
                                          "receiptId": receipt(owner, "minifigure", "FICTION-CANCEL")})
    instance.sql(f"""
        INSERT INTO brickvault.intake_station_jobs(id,station_id,kind,draft_id,payload,state,queued_until,completed_at)
        SELECT gen_random_uuid(),'{first_id}','camera_recognition',gen_random_uuid(),'{{}}','cancelled',
               clock_timestamp(),clock_timestamp() FROM generate_series(1, 102);
        """, role="bv_migrator")
    snapshot = owner.call(jobs_route)["jobs"]
    assert len(snapshot) == 100 and snapshot[0]["id"] == held["id"], "Recent history hid a held label."
    cancel_route = f"{jobs_route}/{held['id']}/cancel"
    canceled = owner.call(cancel_route, "POST")
    assert canceled["state"] == "cancelled" and owner.call(cancel_route, "POST") == canceled
    owner.call(f"{jobs_route}/{held['id']}/release", "POST", media, expected=409)
    assert first.poll(LABEL) is None


def signed_in(browser, instance):
    client = browser(instance)
    client.login((instance.path / "owner-login.txt").read_text().splitlines()[1])
    return client


def qualify_intake_stations(lab, port, browser, *, include_recovery=False):
    with isolated_instance(lab, "intake-station", port) as instance:
        browser(instance).call(STATIONS, expected=401)
        owner = signed_in(browser, instance)
        owner.call(STATIONS, headers={"X-Workspace-Id": unique_id()}, expected=409)
        owner.call(STATIONS, "POST", {"name": "Invalid CSRF"}, headers={"X-CSRF-Token": "invalid"}, expected=403)
        assert owner.call(f"{AGENT}/poll", "POST", {}, expected=401)["code"] == "station_credential_denied"
        first, second = Agent(instance), Agent(instance)
        first_enrollment, first_id = enroll(owner, first, "Fictional main bench")
        second_enrollment, second_id = enroll(owner, second, "Fictional second bench")
        stored = instance.sql("SELECT credential_digest::text,pairing_digest::text FROM brickvault.intake_stations;", role="bv_migrator")
        for secret in (first.token, second.token, first_enrollment["pairingCode"], second_enrollment["pairingCode"]):
            assert secret not in stored
        qualify_device_jobs(owner, (first, first_id), (second, second_id))
        qualify_label_jobs(instance, owner, (first, first_id), (second, second_id))

        revoked_receipt = receipt(owner, "minifigure", "FICTION-912")
        revoked_job = owner.call(f"{STATIONS}/{second_id}/jobs", "POST", {
            "commandId": unique_id(), "kind": LABEL, "mode": "queued", "receiptId": revoked_receipt})
        assert owner.call(f"{STATIONS}/{second_id}/revoke", "POST")["state"] == "revoked"
        assert second.poll(LABEL, expected=401)["code"] == "station_credential_denied"
        assert owner.call(f"{STATIONS}/{second_id}/jobs/{revoked_job['id']}")["state"] == "cancelled"
        assert instance.sql(f"SELECT count(*) FROM brickvault.intake_station_events WHERE job_id='{revoked_job['id']}'") == "2"

        # A pairing credential is accepted only once and attempts have a bounded server budget.
        unpaired = Agent(instance)
        requests = [{"pairingCode": secrets.token_urlsafe(32), "protocolVersion": 1, "agentVersion": "simulation"}
                    for _ in range(36)]
        with ThreadPoolExecutor(36) as pool:
            codes = list(pool.map(lambda body: unpaired.call("pair", body, expected=(401, 429))["code"], requests))
        assert "station_pairing_rate_limited" in codes, "Private gateway pairing did not limit a burst of attempts."

        if include_recovery:
            restore_receipt = receipt(owner, "minifigure", "FICTION-914")
            pending = owner.call(f"{STATIONS}/{first_id}/jobs", "POST", {
                "commandId": unique_id(), "kind": LABEL, "mode": "queued", "receiptId": restore_receipt})
            archive = lab / "intake-station.age"
            manifest = backup(instance, archive)
            assert manifest["facts"]["intake_station_jobs"]["rows"] >= 1
            credentials = (first_id, first.token, pending["id"])
        print("Intake station private pairing, exact dispatch, fresh evidence, uncertain print recovery and revocation passed.", flush=True)
    if include_recovery:
        qualify_recovered_station(lab, port, browser, archive, credentials, manifest)


def qualify_recovered_station(lab, port, browser, archive, credentials, manifest):
    host = init(lab / "intake-station-restored", lab / "intake-station-restored-keys", port)
    database = "bv_m2_intake_restore"
    host.pg_start()
    try:
        identity, = (lab / "intake-station-keys").glob("*.agekey")
        restore(host, archive, identity, database)
        assert signatures(host, database) == manifest["facts"]
    finally:
        host.pg_stop()
    activate(host, database)
    host = Instance(host.path)
    try:
        start(host)
        owner = signed_in(browser, host)
        station_id, retired_token, job_id = credentials
        listed = owner.call(STATIONS)["stations"]
        assert next(row for row in listed if row["id"] == station_id)["state"] == "recovery_required"
        assert Agent(host, retired_token).poll(LABEL, expected=401)["code"] == "station_credential_denied"
        assert owner.call(f"{STATIONS}/{station_id}/jobs/{job_id}")["state"] == "uncertain"
        print("Intake station encrypted recovery signatures matched and restored dispatch remained fenced.", flush=True)
    finally:
        stop(host)
