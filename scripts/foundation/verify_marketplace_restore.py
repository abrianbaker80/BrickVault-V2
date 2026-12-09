"""Exercise retained and portable marketplace admission after normal encrypted recovery."""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

from instance import Instance, init
from publication_simulator import PublicationStore
from recovery import activate, backup, signatures
from runtime import start, stop
from verify_lot_ownership import signed_in
from verify_market_observations import observe
from verify_marketplace_admission import USAGE, budget, command, tick
from verify_order_discovery import scan
from verify_publication import simulator


class StoreWithThrottle(PublicationStore):
    throttle = False

    def read(self, path):
        if self.throttle:
            self.throttle = False
            return self.result(429)
        return super().read(path)


def restore_at(instance, archive, identity, target):
    command(instance, "restore", "--file", str(archive), "--identity", str(identity), "--target", target)
    command(instance, "activate", "--target", target)
    return Instance(instance.path)


def requests(store):
    with store.lock:
        return len(store.requests)


def qualify_marketplace_restore(lab, port, browser):
    keys = lab / "marketplace-restore-keys"
    source = init(lab / "marketplace-restore", keys, port)
    archive = keys / "before-recent-activity.age"
    identity = keys / (source.config["id"] + ".agekey")
    store = StoreWithThrottle()
    active = source
    try:
        with simulator(store) as wire:
            start(source)
            budget(source, 30, 4)
            sweep = str(uuid4())
            opening = observe(source, wire, sweep)
            assert opening["status"] == "complete"
            saved = backup(source, archive)

            budget(source, 12, 3)
            for _ in range(2):
                assert observe(source, wire, str(uuid4()))["status"] == "complete"
            assert scan(source, wire, str(uuid4()))["status"] == "complete"
            store.throttle = True
            failed = observe(source, wire, str(uuid4()))
            assert failed["scopes"][0]["reason"] == "throttled"
            # Keep the genuine observed cooldown active while the isolated cluster stops and restores.
            source.sql("""UPDATE brickvault.sim_marketplace_call_outcomes
                          SET cooldown_until=clock_timestamp()+interval '3 minutes'
                          WHERE outcome='throttled';""", role="bv_migrator")
            before = signed_in(browser, source).call(USAGE)
            assert (before["rollingUsed"], before["dailyLimit"], before["orderReserve"]) == (9, 12, 3)
            assert before["cooldownUntil"] and before["recoveryReadRequired"]
            stop(source)

            target = "bv_m2_admission_older"
            command(source, "restore", "--file", str(archive), "--identity", str(identity), "--target", target)
            with patch.object(Instance, "save", side_effect=OSError("fixture interruption before selecting database")):
                try:
                    activate(source, target)
                except OSError as error:
                    assert "fixture interruption" in str(error)
                else:
                    raise AssertionError("Expected interruption before selecting the verified target")
            assert Instance(source.path).database == source.database
            command(source, "activate", "--target", target)
            active = Instance(source.path)
            start(active)
            reader = signed_in(browser, active)
            carried = reader.call(USAGE)
            for field in ("rollingUsed", "dailyLimit", "orderReserve", "cooldownUntil", "recoveryReadRequired"):
                assert carried[field] == before[field], field
            assert carried["orderRemaining"] == 3 and carried["otherRemaining"] == 0
            assert not carried["policyConfirmationRequired"]
            facts = signatures(active, target)
            assert all(facts[name] == saved["facts"][name] for name in facts if not name.startswith("sim_marketplace_"))
            assert facts["sim_marketplace_calls"]["rows"] == 9
            count = requests(store)
            assert tick(active, wire)["discovery"]["attempt"] is None
            assert observe(active, wire, str(uuid4()))["scopes"][0]["reason"] == "admission-cooldown"
            assert requests(store) == count

            # Expiration alone permits reads but cannot clear the read-first write fence.
            active.sql("""UPDATE brickvault.sim_marketplace_call_outcomes
                          SET cooldown_until=clock_timestamp()-interval '1 second'
                          WHERE outcome='throttled';""", role="bv_migrator")
            expired = reader.call(USAGE)
            assert expired["recoveryReadRequired"] and expired["cooldownUntil"] is None
            assert expired["orderRemaining"] == 3 and expired["otherRemaining"] == 0
            assert observe(active, wire, str(uuid4()))["scopes"][0]["reason"] == "admission-budget"
            assert requests(store) == count
            assert scan(active, wire, str(uuid4()))["status"] == "complete"
            assert requests(store) == count + 2 and not reader.call(USAGE)["recoveryReadRequired"]
            durable = backup(active, keys / "after-activation.age")
            assert durable["facts"]["sim_marketplace_calls"]["rows"] == 11
            stop(active)

            portable = init(lab / "portable-marketplace-restore", None, port, recipient=source.config["recipient"])
            active = restore_at(portable, archive, identity, "bv_m2_admission_portable")
            start(active)
            reader = signed_in(browser, active)
            unknown = reader.call(USAGE)
            assert unknown["cooldownUntil"] and unknown["recoveryReadRequired"] and unknown["policyConfirmationRequired"]
            assert (unknown["dailyLimit"], unknown["orderReserve"]) == (30, 4)
            assert unknown["orderRemaining"] == unknown["otherRemaining"] == 0
            count = requests(store)
            assert observe(active, wire, sweep) == opening
            assert tick(active, wire)["discovery"]["attempt"] is None
            assert observe(active, wire, str(uuid4()))["scopes"][0]["reason"] == "admission-cooldown"
            assert requests(store) == count
            stop(active)
            command(active, "activate", "--target", active.database)
            assert Instance(active.path).config["marketplaceRecoveryUntil"] == active.config["marketplaceRecoveryUntil"]
            pending = Instance(active.path)
            policy_generation = pending.config["marketplacePolicyGeneration"]
            # Advance this isolated instance past the recovery deadline without waiting a real day.
            pending.config["marketplaceRecoveryUntil"] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
            pending.save()
            active = pending
            start(active)
            reader = signed_in(browser, active)
            expired = reader.call(USAGE)
            assert expired["cooldownUntil"] is None and expired["policyConfirmationRequired"] and expired["recoveryReadRequired"]
            assert (expired["dailyLimit"], expired["orderReserve"]) == (30, 4)
            assert expired["orderRemaining"] == expired["otherRemaining"] == 0
            budget(active, 30, 4)
            assert reader.call(USAGE)["policyConfirmationRequired"]
            assert tick(active, wire)["discovery"]["attempt"] is None
            assert observe(active, wire, str(uuid4()))["scopes"][0]["reason"] == "admission-policy-review"
            assert requests(store) == count

            command(active, "configure-marketplace-admission", "--daily-limit", "12", "--order-reserve", "3",
                    "--confirm-restored-policy")
            confirmed = reader.call(USAGE)
            assert (confirmed["dailyLimit"], confirmed["orderReserve"]) == (12, 3)
            assert not confirmed["policyConfirmationRequired"] and confirmed["recoveryReadRequired"]
            assert requests(store) == count
            assert scan(active, wire, str(uuid4()))["status"] == "complete"
            assert requests(store) == count + 2 and not reader.call(USAGE)["recoveryReadRequired"]
            portable_point = backup(active, keys / "confirmed-portable-policy.age")
            assert portable_point["marketplacePolicyGeneration"] == policy_generation
            assert portable_point["facts"]["sim_marketplace_policy"]["rows"] == 1
            assert active.sql("SELECT recovery_policy_generation FROM brickvault.sim_marketplace_policy;") == policy_generation
            stop(active)
            start(active)
            reloaded = signed_in(browser, active).call(USAGE)
            assert (reloaded["dailyLimit"], reloaded["orderReserve"]) == (12, 3)
            assert not reloaded["policyConfirmationRequired"] and not reloaded["recoveryReadRequired"]
    finally:
        stop(active)
    print("Retained budget and cooldown, portable policy confirmation, fresh read and persisted recovery verified.", flush=True)
