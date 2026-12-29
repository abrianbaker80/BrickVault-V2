"""Exercise one inspected handoff while another parcel and an in-bin pick remain reserved."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from verify_opening_parcels import (ORDER, command, fresh, isolated_instance, local_port, parcel,
                                    probe_listener, require, sale, setup, submit)
from verify_opening_handoff import handoff, inspection
from verify_opening_shipping import POSTAGE, SHIPPING, confirm_postage, evidence, prepare_parcel
from verify import run_workbench_tests


def workbench(lab):
    owner, path, _, _, pick = setup(lab)
    sale(lab)
    receipt = submit(owner, pick)
    a = parcel(owner, command(pick, receipt))
    b = parcel(owner, fresh(command(pick, receipt, label="BOX-B"), expectedVersion=2))
    run_workbench_tests(lab, "opening-shipping")
    opening = owner.call(path)
    source, = opening["sources"]
    require((source["reserved"], source["pickable"], source["inTote"], source["packed"], source["shipped"]) ==
            (2, 1, 0, 1, 1))
    original, = [row for row in opening["events"] if row["action"] == "pick"]
    require(original["shipped"] == 1 and original["remainingInTote"] == 0)
    shipping = owner.call(ORDER + "/shipping")
    require(shipping["openingStock"] and shipping["shippingEligible"] and len(shipping["documents"]) == 5)
    require(shipping["openingVersion"] == opening["version"])
    require([line["quantity"] for line in shipping["pickLines"]] == [1])
    tracking = {doc["parcelId"]: doc["trackingNumber"] for doc in shipping["documents"] if doc["postageId"]}
    require(tracking == {a["entityId"]: "TRAIN-A", b["entityId"]: "TRAIN-B"})
    parcels = {p["id"]: p for p in shipping["openingParcels"]}
    require(parcels == {p["id"]: p for p in opening["parcels"]})
    handed, waiting = parcels[a["entityId"]], parcels[b["entityId"]]
    require(handed["handoffId"] and handed["trackingNumber"] == "TRAIN-A" and handed["quantity"] == 1)
    require(handed["itemCostUsd"] == "0.001" and handed["evidence"] == "Training collection receipt 501-A")
    require(waiting["handoffId"] is None and waiting["documentId"] is None and waiting["quantity"] == 1)
    current, = [doc for doc in shipping["documents"] if doc["id"] == handed["documentId"]]
    require(current["addressReviewId"] == shipping["addressReviewId"] and current["trackingNumber"] == "TRAIN-A")
    require(lab.sql("""SELECT (SELECT count(*) FROM brickvault.commands WHERE kind='fulfillment-opening-handoff'),
                              (SELECT count(*) FROM brickvault.fulfillment_postage),
                              (SELECT count(*) FROM brickvault.fulfillment_dispatch_steps),
                              (SELECT count(*) FROM brickvault.sim_marketplace_calls WHERE is_read IS NOT TRUE)""",
                    lab.database, "bv_migrator") == "1|2|3|0")

    # Add the final piece to the waiting parcel and verify its new packing and address evidence.
    remaining = submit(owner, fresh(pick, expectedVersion=opening["version"], quantity=1))
    box = b["entityId"]
    parcel(owner, fresh(command(pick, remaining, label="BOX-B"), parcelId=box))
    purchase, = [doc["postageId"] for doc in shipping["documents"] if doc["parcelId"] == box and doc["postageId"]]
    owner.call(POSTAGE, "POST", confirm_postage(evidence(owner.call(SHIPPING), box), purchase))
    handoff(owner, inspection(owner.call(SHIPPING), box))
    sale(lab, 2, status="CANCELLED")
    with patch.dict("os.environ", BV_OPENING_CANCELLED="1"):
        run_workbench_tests(lab, "opening-shipping")
    require(owner.call(path)["sources"][0]["reserved"] == 0)


def shared_number(lab):
    owner, _, _, _, pick = setup(lab)
    sale(lab)
    first = submit(owner, dict(pick, quantity=3))
    a = parcel(owner, command(pick, first, quantity=2))["entityId"]
    b = parcel(owner, fresh(command(pick, first, label="BOX-B"), expectedVersion=2))["entityId"]
    for box in (a, b):
        prepare_parcel(owner, 501, box, tracking_number="TRAIN-SHARED")
        handoff(owner, inspection(owner.call(SHIPPING), box))
    with patch.dict("os.environ", BV_SHARED_TRACKING="1"):
        run_workbench_tests(lab, "opening-shipping")
    require(owner.call(ORDER)["order"]["nextAction"] == "opening-dispatch")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="bv-m8-shipping-ui-") as root:
        with isolated_instance(Path(root), "workbench", local_port(probe_listener)) as instance:
            workbench(instance)
    with TemporaryDirectory(prefix="bv-m8-shared-label-") as root:
        with isolated_instance(Path(root), "workbench", local_port(probe_listener)) as instance:
            shared_number(instance)
    print("Workbench opening documents, recovered carrier handoff and shared tracking labels verified.")
