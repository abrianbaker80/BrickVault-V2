"""Verify publication fencing across activation of an older encrypted recovery point."""

import json
import subprocess
import sys
from uuid import uuid4

from instance import Instance, NO_WINDOW
from publication_simulator import PublicationStore
from recovery import activate, backup, restore
from runtime import start, stop
from verify_focused import isolated_instance
from verify_lot_ownership import signed_in
from verify_market_observations import MANAGE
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
            operator(recovered, "configure-publication", "--simulator-port", str(sim))
            operator(recovered, "publish-simulator", "--simulator-port", str(sim), "--intent-id", intent)
            assert len(writes(store)) == 1
            fresh, _ = submit(current, other, "create", targetQuantity=2, terms={"description": "No box or instructions"})
            assert poll(current, fresh, {"confirmed"})["observed"]["quantity"] == 2
            assert [entry[0] for entry in writes(store)] == ["POST", "POST"]
        finally:
            stop(recovered)
    print("Older queued snapshot recovered with zero duplicate sends; a fresh authorization reached the qualified store.", flush=True)
