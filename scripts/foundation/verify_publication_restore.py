"""Verify publication fencing across activation of an older encrypted recovery point."""

import json
import subprocess
import sys
from uuid import uuid4

from instance import Instance, NO_WINDOW, init
from publication_simulator import PublicationStore
from recovery import activate, backup, restore
from runtime import start, stop
from verify_focused import isolated_instance
from verify_lot_ownership import signed_in
from verify_market_observations import MANAGE
from verify_marketplace_admission import command
from verify_publication import PAGE, operator, poll, seed, simulator, submit, writes


def denied(instance, action, *args):
    result = subprocess.run([sys.executable, str(MANAGE), action, "--state", str(instance.path), *args],
                            capture_output=True, text=True, timeout=60, creationflags=NO_WINDOW)
    assert result.returncode != 0, action


def qualify_publication_restore(lab, port, browser):
    store = PublicationStore()
    with simulator(store) as sim, isolated_instance(lab, "publication-restore", port) as source:
        old = signed_in(browser, source)
        offer, other, *_ = seed(old)
        prior_preview = old.call(f"{PAGE}/preview?offerId={other}")
        intent, _ = submit(old, offer, "create", targetQuantity=1, terms={"description": "Inspected set with box and manual"})
        archive = lab / "publication-restore-keys" / "before-send.age"
        saved = backup(source, archive)
        operator(source, "configure-publication", "--simulator-port", str(sim))
        assert poll(old, intent, {"confirmed"})["observed"]["quantity"] == 1
        assert len(writes(store)) == 1
        target = "bv_m2_recovered_publication"
        identity = archive.parent / (source.config["id"] + ".agekey")
        verified = restore(source, archive, identity, target)
        assert verified["facts"] == saved["facts"]
        stop(source)
        activate(source, target)
        recovered = Instance(source.path)
        try:
            start(recovered)
            current = signed_in(browser, recovered)
            assert current.call(f"{PAGE}/{intent}")["state"] == "queued"
            assert json.loads(operator(recovered, "status"))["publication"]["status"] == "restore-review"
            denied(recovered, "configure-publication", "--simulator-port", str(sim))
            denied(recovered, "publish-simulator", "--simulator-port", str(sim))
            stale = {"commandId": str(uuid4()), "offerId": other, "token": prior_preview["token"], "operation": "create",
                     "reason": "Verify the pre-restore preview expired", "targetQuantity": 1, "terms": {"description": "Another inspected set"}}
            assert current.call(PAGE + "/intents", "POST", stale, expected=409)["code"] == "publication_stale"
            args = ("--simulator-port", str(sim), "--prior-publisher-stopped", "--reason", "Original publisher drained and store inspected")
            replacement = PublicationStore()
            with simulator(replacement) as wrong_port:
                before_wrong = current.call("marketplace/order-discovery")
                denied(recovered, "qualify-restored-publisher", args[0], str(wrong_port), *args[2:])
                assert current.call(f"{PAGE}/{intent}")["state"] == "queued"
                assert current.call("marketplace/order-discovery") == before_wrong
                assert [request[1] for request in replacement.requests] == ["/api/store/v1/simulator/checkpoint"]
                assert not writes(replacement)
            with store.lock:
                store.pending_writes += 1
            denied(recovered, "qualify-restored-publisher", *args)
            with store.lock:
                store.pending_writes -= 1
            assert current.call(f"{PAGE}/{intent}")["state"] == "queued"
            operator(recovered, "qualify-restored-publisher", *args)
            row = current.call(f"{PAGE}/{intent}")
            assert row["state"] == "superseded" and row["reason"] == "retired_after_restore"
            proof = Instance(source.path).config["publicationRecovery"]["proof"]
            assert proof["retired"] == 1 and proof["receivedWrites"] == 1 and proof["storeId"] == store.store_id
            with simulator(replacement) as wrong_port:
                # A legacy proof is insufficient authority even if it labels the candidate as qualified.
                wrong_proof = Instance(source.path)
                wrong_proof.config["publicationRecovery"]["proof"].update(storeId=replacement.store_id, simulatorPort=wrong_port)
                wrong_proof.save()
                try:
                    denied(recovered, "configure-publication", "--simulator-port", str(wrong_port))
                    assert json.loads(operator(recovered, "status"))["publication"]["status"] == "disabled"
                finally:
                    wrong_proof.config["publicationRecovery"]["proof"] = proof
                    wrong_proof.save()
            operator(recovered, "configure-publication", "--simulator-port", str(sim))
            operator(recovered, "publish-simulator", "--simulator-port", str(sim), "--intent-id", intent)
            assert len(writes(store)) == 1
            fresh, _ = submit(current, other, "create", targetQuantity=2, terms={"description": "No box or instructions"})
            assert poll(current, fresh, {"confirmed"})["observed"]["quantity"] == 2
            assert [entry[0] for entry in writes(store)] == ["POST", "POST"]
            portable_point = archive.with_name("known-commissioning.age")
            manifest = backup(Instance(recovered.path), portable_point)
            assert manifest["publicationStoreId"] == store.store_id
        finally:
            stop(recovered)

        rescue = init(lab / "portable-publisher-identity", None, port, recipient=source.config["recipient"])
        portable_target = "bv_m2_portable_publisher"
        command(rescue, "restore", "--file", str(portable_point), "--identity", str(identity), "--target", portable_target)
        command(rescue, "activate", "--target", portable_target)
        portable = Instance(rescue.path)
        assert portable.config["publicationStoreId"] == store.store_id
        assert not portable.config["publicationRecovery"]["commissioningAllowed"]
        assert json.loads(operator(portable, "status"))["publication"]["status"] == "restore-review"
    qualify_first_commission(lab, port, browser)
    print("Wrong stores neither scanned orders nor retired the old queue; retained, portable, and first-time store identity verified.", flush=True)


def qualify_first_commission(lab, port, browser):
    with isolated_instance(lab, "publisher-first-restore", port) as source:
        owner = signed_in(browser, source)
        offer, *_ = seed(owner, configurations=((True, True),))
        intent, _ = submit(owner, offer, "create", targetQuantity=1, terms={"description": "First fictional lot"})
        archive = lab / "publisher-first-restore-keys" / "before-first-commission.age"
        manifest = backup(source, archive)
        assert manifest["publicationStoreId"] is None and manifest["publicationCommissioningAllowed"]
        identity = archive.parent / (source.config["id"] + ".agekey")
        target = "bv_m2_first_publisher"
        restore(source, archive, identity, target)
        stop(source)
        activate(source, target)
        recovered = Instance(source.path)
        try:
            start(recovered)
            current = signed_in(browser, recovered)
            assert recovered.config["publicationRecovery"]["commissioningAllowed"]
            used = PublicationStore()
            used.received_writes = 1
            virgin = PublicationStore()
            args = ("--prior-publisher-stopped", "--reason", "Verified first commissioning after recovery")
            with simulator(used) as used_port:
                unqualified = Instance(recovered.path)
                unqualified.config["publicationRecovery"]["proof"] = {"storeId": used.store_id, "simulatorPort": used_port}
                unqualified.save()
                denied(recovered, "configure-publication", "--simulator-port", str(used_port))
                assert not used.requests
                del unqualified.config["publicationRecovery"]["proof"]
                unqualified.save()
                denied(recovered, "qualify-restored-publisher", "--simulator-port", str(used_port), *args)
                assert current.call(f"{PAGE}/{intent}")["state"] == "queued"
            with simulator(virgin) as fresh_port:
                operator(recovered, "qualify-restored-publisher", "--simulator-port", str(fresh_port), *args)
            assert current.call(f"{PAGE}/{intent}")["reason"] == "retired_after_restore"
            assert Instance(source.path).config["publicationStoreId"] == virgin.store_id
        finally:
            stop(recovered)
