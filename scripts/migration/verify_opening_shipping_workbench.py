"""Exercise the shipping screen with two fictional opening parcels and a remaining pick."""

from pathlib import Path
from tempfile import TemporaryDirectory

from verify_opening_parcels import (ORDER, command, fresh, isolated_instance, local_port, parcel,
                                    probe_listener, require, sale, setup, submit)
from verify import run_workbench_tests


def workbench(lab):
    owner, path, _, _, pick = setup(lab)
    sale(lab)
    receipt = submit(owner, pick)
    a = parcel(owner, command(pick, receipt))
    b = parcel(owner, fresh(command(pick, receipt, label="BOX-B"), expectedVersion=2))
    before = owner.call(path)
    run_workbench_tests(lab, "opening-shipping")
    require(owner.call(path) == before)
    shipping = owner.call(ORDER + "/shipping")
    require(shipping["openingStock"] and len(shipping["documents"]) == 4)
    require([line["quantity"] for line in shipping["pickLines"]] == [1])
    tracking = {doc["parcelId"]: doc["trackingNumber"] for doc in shipping["documents"] if doc["postageId"]}
    require(tracking == {a["entityId"]: "TRAIN-A", b["entityId"]: "TRAIN-B"})
    require(lab.sql("SELECT count(*) FROM brickvault.fulfillment_dispatch_steps", lab.database, "bv_migrator") == "0")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="bv-m8-shipping-ui-") as root:
        with isolated_instance(Path(root), "workbench", local_port(probe_listener)) as instance:
            workbench(instance)
    print("Workbench opening pick list, packing slip and two tracked postage records verified.")
