"""Restore one stopped fictional reservation lab to a separate, uncommissioned V2 cluster."""

from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic_ns
from uuid import UUID

from effect_boundary import GATES, assess, capture
from recovery_exclusion import frozen_source
from rehearsal import local_port
from snapshot import digest
from values import require
from volume_controls import verify_volume_rows


def unchanged(before, after, *, restored):
    # The recovery gate treats anything except 'disabled' as a publisher risk.
    # On the fresh cluster only the stricter, disconnected restore-review state is acceptable.
    expected = dict.fromkeys(GATES, 0)
    expected.update(opening_stock_admissions=1, opening_reservations=1, publisher=int(restored))
    decision = assess(before, after)
    require(decision["branch"] == "preserve" and decision["publish_allowed"] is False)
    require(decision["reasons"] == ["baseline_not_clear", "current_not_clear"])
    require(not decision["changed"] and decision["before"] == decision["after"] == expected)
    for table, count in (("opening_positions", 2000), ("opening_claims", 60), ("sim_order_revisions", 61),
                         ("sim_order_scans", 3), ("sim_inventory_sweeps", 3), ("sim_inventory_lots", 180),
                         ("sim_publication_intents", 0), ("sim_publication_events", 0),
                         ("fulfillment_dispatch_steps", 0), ("fulfillment_dispatch_events", 0), ("fulfillment_events", 0),
                         ("fulfillment_movements", 0), ("fulfillment_shipping_documents", 0)):
        require(before["facts"][table][0] == count)
    return digest(before["facts"])


def _disconnected(lab, *, restored):
    from instance import Instance
    from inventory_reconciliation_worker import inventory_reconciliation_status
    from publication_worker import publication_status
    from runtime import order_discovery_status

    instance = Instance(lab.path)
    require(instance.gateway_bind == "127.0.0.1" and instance.database == lab.database)
    require(instance.config["id"] == lab.config["id"])
    status = "restore-review" if restored else "disabled"
    require(publication_status(instance) == dict(status=status, simulatorPort=None))
    require(inventory_reconciliation_status(instance) == dict(status="disabled", simulatorPort=None))
    schedule = order_discovery_status(instance)
    require(schedule["status"] == "disabled" and schedule["simulatorPort"] is None)
    require(instance.config.get("publicationStoreId") is None)
    if restored:
        recovery = instance.config["publicationRecovery"]
        require(recovery["target"] == instance.database and recovery["commissioningAllowed"] is False)
        require("proof" not in recovery and instance.config["marketplaceRecoveryUntil"])


def _cluster(instance):
    identifier = instance.sql("SELECT system_identifier FROM pg_control_system()", "postgres")
    require(identifier.isdigit() and int(identifier) > 0)
    return identifier


def restore_volume(source, reconcile):
    """Use the disposable instance's own independent key. Never select a database on the source."""
    from instance import init, probe_listener
    from recovery import activate, backup, restore
    from runtime import start, stop

    _disconnected(source, restored=False)
    port = local_port(probe_listener)
    keys = source.path.parent / (source.path.name + "-keys")
    identity = keys / (UUID(source.config["id"]).hex + ".agekey")
    require(identity.is_file())
    target = "bv_m2_restored_volume"
    with TemporaryDirectory(prefix="bv-m8-recovery-volume-") as directory:
        root = Path(directory)
        archive = root / "volume.age"
        begun = monotonic_ns()
        with frozen_source(source) as stopped:
            _disconnected(source, restored=False)
            with stopped.database() as db:
                origin = _cluster(db)
                frozen = capture(db)
                manifest = backup(db, archive)
                source_sha256 = unchanged(frozen, capture(db), restored=False)
            restoring = monotonic_ns()
            rescue = init(root / "rescue", None, port, recipient=source.config["recipient"])
            require(rescue.config["id"] != source.config["id"] and rescue.cluster != source.cluster)
            rescue.pg_start()
            try:
                require(_cluster(rescue) != origin)
                verified = restore(rescue, archive, identity, target)
                require(verified == manifest and verified["sourceInstanceId"] == str(UUID(source.config["id"])))
            finally:
                rescue.pg_stop()

            activate(rescue, target)
            require(rescue.database == target and rescue.config["workspaceId"] == verified["workspaceId"])
            _disconnected(rescue, restored=True)
            # Sample with only PostgreSQL running on either side of signed-in replay.
            rescue.pg_start()
            try:
                before = capture(rescue)
                require(before["lineage"] != frozen["lineage"] and before["facts"] == frozen["facts"])
                verify_volume_rows(rescue, target, later=True)
            finally:
                rescue.pg_stop()
            try:
                start(rescue)
                reconcile(rescue)
            finally:
                stop(rescue)
            _disconnected(rescue, restored=True)
            rescue.pg_start()
            try:
                restored_sha256 = unchanged(before, capture(rescue), restored=True)
                require(restored_sha256 == source_sha256)
            finally:
                rescue.pg_stop()
            _disconnected(source, restored=False)
            require(unchanged(frozen, stopped.sample(), restored=False) == source_sha256)
            finished = monotonic_ns()
    return dict(scope="fictional", outcome="hold", branch="preserve", publish_allowed=False,
                capture_us=(restoring - begun) // 1000, restore_us=(finished - restoring) // 1000,
                source_sha256=source_sha256, restored_sha256=restored_sha256,
                positions=2000, orders=61, original_reserved=120, additional_reserved=3,
                on_hand=31920, remaining_usd="31.920", dispatches=0, writes=0)
