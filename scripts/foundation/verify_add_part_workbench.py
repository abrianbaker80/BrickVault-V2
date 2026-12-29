"""Exercise the Add Part bench, with real receipt writes and fictional station input."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

from verify_add_part import bin_with_capacity
from verify_focused import isolated_instance
from verify_intake_receiving import EVIDENCE, MINIFIG, PART, WEIGHTS, item, purchase, respond, signed_in
from verify_intake_stations import Agent, enroll, unique_id, write


def qualify_add_part_workbench(lab, port, browser, run_tests):
    with isolated_instance(lab, "add-part-workbench", port) as instance:
        owner = signed_in(browser, instance)
        part = item(owner, "part", PART, "Long training plate with an extended descriptive catalog name and several distinguishing details", 7)
        item(owner, "part", PART, "Alternative catalog variant of the training plate", 12)
        for number in range(1, 14):
            item(owner, "part", "TRAINING-COLOR-PAGER", f"Training color variant {number:02}", 100 + number)
        write(owner, "catalog", 0, itemType="part", itemNumber=PART, variant=None, name="New training plate", colorId=7,
            colorState="known", condition="new", completeness="complete", source="Fictional bench catalog",
            license="operator-owned", mapping="confirmed")
        batch = purchase(owner, "December workbench batch", 14)
        figure = item(owner, "minifigure", MINIFIG, "Training figure with accessories")
        figure_batch = purchase(owner, "Add Part label batch", 3)
        preferred = bin_with_capacity(owner, "AP-OLD", 40)
        existing = owner.call("locations/lookup?label=AP-OLD")["bin"]["location"]
        write(owner, "locations", existing["revision"], id=preferred, code="AP-A01", name="Renamed fictional Add Part bin")
        other = bin_with_capacity(owner, "AP-B01", 80)
        owner.call(WEIGHTS, "POST", {"commandId": unique_id(), "expectedRevision": 0, "catalogId": part,
            "catalogRevision": 1, "gramsPerPiece": 3.125, "source": "Fictional bench reference"})
        agent = Agent(instance)
        enroll(owner, agent, "Training intake bench")
        stop = Event()
        labels = []
        with ThreadPoolExecutor(1) as pool:
            thread = pool.submit(respond, agent, stop, labels, lab / "unused-station-restart", initial_tare_failure="no_reports")
            try:
                run_tests(instance, "add-part-workbench")
            finally:
                stop.set()
                thread.result()

        assert len(labels) == 2 and labels[0] == labels[1]
        label = labels[0]
        assert label["itemNumber"] == MINIFIG and label["quantity"] == 1
        assert label["notes"] == "Fictional accessories inspected" and label["price"] == "USD 12.50"
        saved_figure = next(row for row in owner.call("receiving/current")['purchases'] if row["id"] == figure_batch)
        assert saved_figure["revision"] == 3 and len(saved_figure["deliveries"]) == 1
        assert saved_figure["deliveries"][0]["id"] == label["receiptId"] and saved_figure["deliveries"][0]["catalogId"] == figure
        assert len(saved_figure["deliveries"][0]["placements"]) == 1
        assert instance.sql("SELECT count(*) FROM brickvault.intake_station_jobs WHERE kind='camera_recognition'").strip() == "3"
        rows = instance.sql(f"""
            SELECT d.id,p.location_id,p.quantity,d.item_cost_minor,(o.id IS NOT NULL),o.unit_price_minor
            FROM brickvault.deliveries d JOIN brickvault.placements p ON p.delivery_id=d.id
            LEFT JOIN brickvault.offer_backing b ON b.placement_id=p.id
            LEFT JOIN brickvault.offers o ON o.id=b.offer_id
            WHERE d.purchase_id='{batch}' ORDER BY o.id NULLS LAST,p.quantity DESC,d.item_cost_minor NULLS LAST
        """).splitlines()
        assert len(rows) == 4
        first, second, third, fourth = (row.split("|") for row in rows)
        assert first[1:] == [preferred, "2", "1", "t", "215"]
        assert second[1:] == [preferred, "2", "0.6", "f", ""]
        assert third[1:] == [other, "1", "0", "f", ""]
        assert fourth[1:] == [other, "1", "", "f", ""]
        evidence = owner.call(f"{EVIDENCE}/{first[0]}")
        assert evidence["camera"]["confirmedColorId"] == 7 and evidence["scale"]["confirmedQuantity"] == 2
        repeated = owner.call(f"{EVIDENCE}/{second[0]}")
        assert repeated["camera"] is None and repeated["scale"]["confirmedQuantity"] == 2
        assert repeated["scale"]["tareJobId"] == evidence["scale"]["tareJobId"]
        assert repeated["scale"]["sampleJobId"] != evidence["scale"]["sampleJobId"]
