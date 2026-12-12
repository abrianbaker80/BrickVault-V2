"""Check camera review and manual fallback with a camera-only fictional station."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

from verify_add_part import bin_with_capacity
from verify_focused import isolated_instance
from verify_intake_receiving import EVIDENCE, item, purchase, signed_in
from verify_intake_stations import Agent, CAMERA, enroll, utc_now


def respond_to_captures(agent, stop, jobs):
    plate = {"itemType": "part", "itemNumber": "EX-31", "name": "Training plate", "colorName": "Blue", "confidence": .96}
    slope = {"itemType": "part", "itemNumber": "EX-42", "name": "Training slope", "colorName": "Red", "confidence": .47}
    unknown = {"itemType": "part", "itemNumber": "EX-98", "name": "Unlisted training tile", "confidence": .02}
    figure = {"itemType": "minifig", "itemNumber": "MECH-1", "name": "Training mechanic", "confidence": .98}
    tile = {"itemType": "part", "itemNumber": "EX-310", "name": "Long training plate", "confidence": .95}
    frames = iter(([plate, unknown], [{**plate, "confidence": .49}, slope], [],
                   "failed_before_effect", "uncertain", [plate], [unknown], [plate], [figure], [tile]))
    while not stop.wait(.2):
        job = agent.poll(CAMERA)
        if not job:
            continue
        assert job["kind"] == CAMERA and job["id"] not in jobs
        jobs.append(job["id"])
        candidates = next(frames)
        if isinstance(candidates, str):
            assert agent.result(job, candidates)["state"] == candidates
            continue
        evidence = {"capturedAt": utc_now(), "candidates": candidates,
                    "colors": [{"name": "Blue", "confidence": .6}, {"name": "Red", "confidence": .35}]}
        assert agent.result(job, evidence=evidence)["state"] == "succeeded"


def qualify_add_part_camera(lab, port, browser, run_tests):
    with isolated_instance(lab, "add-part-camera", port) as instance:
        owner = signed_in(browser, instance)
        item(owner, "part", "EX-31", "Training plate", 7)
        manual = item(owner, "part", "EX-310", "Long training plate", 15)
        item(owner, "part", "EX-42", "Training slope", 7)
        slope = item(owner, "part", "EX-42", "Training slope", 12)
        item(owner, "part", "EX-420", "Long training slope", 12)
        item(owner, "minifigure", "MECH-1", "Training mechanic")
        figures = purchase(owner, "Mechanics", 1)
        batch = purchase(owner, "Camera practice", 16)
        bin_with_capacity(owner, "CAM-01", 40)
        agent = Agent(instance)
        enroll(owner, agent, "Camera bench")
        assert agent.poll(CAMERA) is None
        stop, jobs = Event(), []
        with ThreadPoolExecutor(1) as pool:
            thread = pool.submit(respond_to_captures, agent, stop, jobs)
            try:
                run_tests(instance, "add-part-camera")
            finally:
                stop.set()
                thread.result()

        assert len(jobs) == 10
        queued, = owner.call("receiving/intake/figures")["bags"]
        assert queued["purchaseId"] == figures and queued["completed"] is None
        proof = owner.call(f"{EVIDENCE}/{queued['deliveryId']}")["camera"]
        assert proof["jobId"] == jobs[-2] and proof["itemNumber"] == "MECH-1"
        saved = next(row for row in owner.call("receiving/current")["purchases"] if row["id"] == batch)
        rows = saved["deliveries"]
        assert len(rows) == 5 and all(len(row["placements"]) == 1 for row in rows)
        receipts = {row["quantity"]: row for row in rows}
        assert set(receipts) == {1, 2, 3, 4, 5}
        cameras = {n: owner.call(f"{EVIDENCE}/{row['id']}")["camera"] for n, row in receipts.items()}
        assert cameras[1]["jobId"] == jobs[0] and cameras[1]["confirmedColorId"] == 19
        assert cameras[1]["itemNumber"] == "EX-31" and cameras[1]["suggestedColors"] == ["Blue", "Red"]
        assert receipts[2]["catalogId"] == slope and cameras[2]["jobId"] == jobs[1]
        assert cameras[2]["itemNumber"] == "EX-42" and cameras[2]["confirmedColorId"] == 12
        assert receipts[3]["catalogId"] == manual and cameras[3] is None
        assert cameras[4] is None and cameras[5] is None
