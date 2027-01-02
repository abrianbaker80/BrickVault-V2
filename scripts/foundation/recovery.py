"""Consistent encrypted logical backups and restore into a new database."""

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile
import uuid

from instance import BIN, EXT, PG_BIN, NO_WINDOW, execute, label, write_private

FACTS = (
    "schema_version",
    "catalog",
    "locations",
    "commands",
    "audit",
    "jobs",
    "job_effects",
)

RECEIVING_FACTS = ("purchases", "deliveries", "placements", "offers", "offer_backing")


TRANSFER_FACTS = ("placement_positions", "placement_transfers", "placement_transfer_backing")
COUNT_FACTS = ("stock_count_observations", "stock_shortage_cases")
HOLD_FACTS = ("stock_build_holds", "stock_build_hold_releases")
LOSS_FACTS = ("stock_loss_postings", "stock_loss_offer_reductions")
RECOUNT_FACTS = ("recount_previews", "recount_preview_targets", "recount_batches", "recount_results")
WITHDRAWAL_FACTS = ("draft_backing_withdrawals",)
QUARANTINE_FACTS = (
    "stock_quarantines", "stock_quarantine_releases",
    "stock_loss_quarantine_reviews", "stock_loss_quarantine_attributions",
)
SCHEMA_FACTS = {
    2: FACTS,
    3: FACTS + RECEIVING_FACTS,
    4: FACTS + RECEIVING_FACTS + TRANSFER_FACTS,
    5: FACTS + RECEIVING_FACTS + TRANSFER_FACTS + COUNT_FACTS,
    6: FACTS + RECEIVING_FACTS + TRANSFER_FACTS + COUNT_FACTS + HOLD_FACTS,
    7: FACTS + RECEIVING_FACTS + TRANSFER_FACTS + COUNT_FACTS + HOLD_FACTS + LOSS_FACTS,
    8: FACTS + RECEIVING_FACTS + TRANSFER_FACTS + COUNT_FACTS + HOLD_FACTS + LOSS_FACTS + RECOUNT_FACTS,
    9: FACTS + RECEIVING_FACTS + TRANSFER_FACTS + COUNT_FACTS + HOLD_FACTS + LOSS_FACTS + RECOUNT_FACTS + WITHDRAWAL_FACTS,
    10: FACTS + RECEIVING_FACTS + TRANSFER_FACTS + COUNT_FACTS + HOLD_FACTS + LOSS_FACTS + RECOUNT_FACTS + WITHDRAWAL_FACTS + QUARANTINE_FACTS,
}
SCHEMA_FACTS[11] = SCHEMA_FACTS[10] + ("stock_shortage_closures",)
SCHEMA_FACTS[12] = SCHEMA_FACTS[11] + (
    "stock_loss_basis_assignments", "stock_loss_recoveries", "stock_loss_recovery_allocations",
)

SCHEMA_FACTS[13] = SCHEMA_FACTS[12] + (
    "stock_part_outs", "stock_part_out_outputs", "stock_part_out_residuals", "stock_loss_part_out_context",
)

SCHEMA_FACTS[14] = SCHEMA_FACTS[13] + ("location_labels", "location_registry_events")
SCHEMA_FACTS[15] = SCHEMA_FACTS[14] + ("location_capacity_events", "location_capacity_fences")
SCHEMA_FACTS[16] = SCHEMA_FACTS[15]  # The new denomination is part of each existing offers row signature.
SCHEMA_FACTS[17] = SCHEMA_FACTS[16] + ("set_position_inspections", "position_set_contents")

SCHEMA_FACTS[18] = SCHEMA_FACTS[17] + ("purchase_invoice_components",)
SCHEMA_FACTS[19] = SCHEMA_FACTS[18] + ("sim_inventory_sweeps", "sim_inventory_scopes", "sim_inventory_lots")

SCHEMA_FACTS[20] = SCHEMA_FACTS[19] + ("sim_order_scans", "sim_order_scan_scopes")

SCHEMA_FACTS[21] = SCHEMA_FACTS[20] + (
    "sim_order_read_requests", "sim_order_read_headers", "sim_order_read_attempts", "sim_order_revisions",
)

SCHEMA_FACTS[22] = SCHEMA_FACTS[21] + (
    "sim_lot_bindings", "sim_lot_binding_retirements", "sim_order_lot_resolutions",
)
SCHEMA_FACTS[23] = SCHEMA_FACTS[22] + (
    "sim_customer_demand_events", "sim_customer_demand_allocations", "sim_customer_demand_frontiers",
)
SCHEMA_FACTS[24] = SCHEMA_FACTS[23]
SCHEMA_FACTS[25] = SCHEMA_FACTS[24] + (
    "sim_marketplace_policy", "sim_marketplace_calls", "sim_marketplace_call_outcomes", "sim_order_collection_hints",
)
SCHEMA_FACTS[26] = SCHEMA_FACTS[25] + ("sim_publication_intents", "sim_publication_events", "sim_publication_reads")

SCHEMA_FACTS[27] = SCHEMA_FACTS[26] + (
    "sim_inventory_reconciliation_requests", "sim_inventory_reconciliation_starts", "sim_inventory_reconciliation_outcomes",
    "sim_publication_issuer_closures",
)


SCHEMA_FACTS[28] = SCHEMA_FACTS[27] + ("fulfillment_parcels", "fulfillment_events", "fulfillment_movements", "fulfillment_bin_revisions", "fulfillment_restock_reviews")
SCHEMA_FACTS[29] = SCHEMA_FACTS[28] + ("fulfillment_order_terms", "fulfillment_address_reviews")
SCHEMA_FACTS[30] = SCHEMA_FACTS[29] + (
    "fulfillment_refund_reviews", "fulfillment_command_closures", "fulfillment_postage", "fulfillment_shipping_documents", "fulfillment_handoff_shipping",
    "fulfillment_dispatch_steps", "fulfillment_dispatch_events", "fulfillment_dispatch_approvals", "fulfillment_shipped_revisions",
)


SCHEMA_FACTS[31] = SCHEMA_FACTS[30] + (
    "pricing_commands", "pricing_rules", "pricing_controls", "pricing_guide_attempts", "pricing_guide_results",
    "pricing_batches", "pricing_batch_lines", "pricing_batch_sends", "pricing_line_outcomes",
)
SCHEMA_FACTS[32] = SCHEMA_FACTS[31] + (
    "financial_settlement_entries", "financial_invoice_allocations", "financial_invoice_allocation_closures",
)
SCHEMA_FACTS[33] = SCHEMA_FACTS[32] + (
    "intake_stations", "intake_station_jobs", "intake_station_events",
)
SCHEMA_FACTS[34] = SCHEMA_FACTS[33] + ("intake_unit_weights", "intake_receipt_evidence", "intake_receipt_label_intents")
SCHEMA_FACTS[35] = SCHEMA_FACTS[34]
SCHEMA_FACTS[36] = SCHEMA_FACTS[35] + ("catalog_visual_colors", "catalog_visual_images")
SCHEMA_FACTS[37] = SCHEMA_FACTS[36] + ("bin_lock_policy_events", "bin_lock_policy_fence", "bin_lock_events")
SCHEMA_FACTS[38] = SCHEMA_FACTS[37]
SCHEMA_FACTS[39] = SCHEMA_FACTS[38] + ("figure_bags", "figure_repairs", "figure_inputs")
SCHEMA_FACTS[40] = SCHEMA_FACTS[39] + (
    "opening_runs", "opening_sources", "opening_lots", "opening_positions",
    "opening_orders", "opening_lines", "opening_claims", "opening_seals",
)
SCHEMA_FACTS[41] = SCHEMA_FACTS[40]
SCHEMA_FACTS[42] = SCHEMA_FACTS[41] + ("opening_cost_declarations",)
SCHEMA_FACTS[43] = SCHEMA_FACTS[42]  # Custody views derive from the sealed opening tables.
SCHEMA_FACTS[44] = SCHEMA_FACTS[43]  # Fulfillment basis uses existing receipt and opening facts.
SCHEMA_FACTS[45] = SCHEMA_FACTS[44] + ("opening_stock_admissions",)
SCHEMA_FACTS[46] = SCHEMA_FACTS[45] + ("opening_pick_events",)
SCHEMA_FACTS[47] = SCHEMA_FACTS[46]  # Packing extends the existing custody journal.
SCHEMA_FACTS[48] = SCHEMA_FACTS[47]  # Documents share a register across both parcel origins.
SCHEMA_FACTS[49] = SCHEMA_FACTS[48] + ("opening_handoffs",)
SCHEMA_FACTS[50] = SCHEMA_FACTS[49]  # Both origins use the same simulator dispatch journal.
SCHEMA_FACTS[51] = SCHEMA_FACTS[50]  # Order financials project existing immutable custody and postage.
SCHEMA_FACTS[52] = SCHEMA_FACTS[51]  # The opening valuation only reads admitted positions and custody.
SCHEMA_FACTS[53] = SCHEMA_FACTS[52]  # The queue upgrade changes only the query plans of existing views.
SCHEMA_FACTS[54] = SCHEMA_FACTS[53] + ("opening_count_events",)
SCHEMA_FACTS[55] = SCHEMA_FACTS[54] + ("opening_recount_targets", "opening_recount_resolutions")
SCHEMA_FACTS[56] = SCHEMA_FACTS[55]  # Demand proof reads only sealed opening and admission facts.
SCHEMA_FACTS[57] = SCHEMA_FACTS[56] + ("opening_reservations",)
SCHEMA_FACTS[58] = SCHEMA_FACTS[57] + ("storage_policies", "storage_bins", "storage_items", "storage_catalog_history")
SCHEMA_FACTS[59] = SCHEMA_FACTS[58]  # Expands allowed storage values and checks their membership.
SCHEMA_FACTS[60] = SCHEMA_FACTS[59] + ("build_project_revisions",)
SCHEMA_FACTS[61] = SCHEMA_FACTS[60]  # New holds can reference a specific build project revision.
SCHEMA_FACTS[62] = SCHEMA_FACTS[61]  # Customer-demand releases can record the reviewed project revision.
SCHEMA_FACTS[63] = SCHEMA_FACTS[62]  # Project revisions may record an explicit color substitution.
SCHEMA_FACTS[64] = SCHEMA_FACTS[63]  # Build status and permanent-use choice on project revisions.
SCHEMA_FACTS[65] = SCHEMA_FACTS[64] + ("project_custody", "project_custody_exceptions")
SCHEMA_FACTS[66] = SCHEMA_FACTS[65] + ("project_consumptions", "project_consumption_inputs")
SCHEMA_FACTS[67] = SCHEMA_FACTS[66] + ("project_outputs",)
SCHEMA_FACTS[68] = SCHEMA_FACTS[67] + ("project_output_transfers",)
SCHEMA_FACTS[69] = SCHEMA_FACTS[68] + ("project_output_inspections",)
SCHEMA_FACTS[70] = SCHEMA_FACTS[69] + ("project_output_dispositions",)
SCHEMA_FACTS[71] = SCHEMA_FACTS[70] + ("project_opening_links",)
SCHEMA_FACTS[72] = SCHEMA_FACTS[71] + ("project_opening_reservations",)
SCHEMA_FACTS[73] = SCHEMA_FACTS[72]  # Draft bin ranking reads current stock without creating a ledger.
SCHEMA_FACTS[74] = SCHEMA_FACTS[73]  # Custody changes extend the existing opening reservation journal.
SCHEMA_FACTS[75] = SCHEMA_FACTS[74] + ("project_opening_consumption_inputs",)
SCHEMA_FACTS[76] = SCHEMA_FACTS[75]  # Resale binds an output bin on the existing material journal.
SCHEMA_FACTS[77] = SCHEMA_FACTS[76] + ("finished_draft_events",)
SCHEMA_FACTS[78] = SCHEMA_FACTS[77] + ("finished_ownership_events",)
SCHEMA_FACTS[79] = SCHEMA_FACTS[78]
SCHEMA_FACTS[80] = SCHEMA_FACTS[79]
SCHEMA_FACTS[81] = SCHEMA_FACTS[80]
SCHEMA_FACTS[82] = SCHEMA_FACTS[81]
SCHEMA_FACTS[83] = SCHEMA_FACTS[82]
SCHEMA_FACTS[84] = SCHEMA_FACTS[83]
SCHEMA_FACTS[85] = SCHEMA_FACTS[84]
SCHEMA_FACTS[86] = SCHEMA_FACTS[85] + ("finished_shipments",)
SCHEMA_FACTS[87] = SCHEMA_FACTS[86] + ("finished_returns",)


# Only the stopped-copy upgrade uses these column introductions to reconstruct
# the historical row shape. Backups and restores sign every current column.
ADDED_COLUMNS = {
    86: {"fulfillment_events": ("finished_manifest",)},
    85: {"fulfillment_events": ("finished_review_id",)},
    84: {"fulfillment_events": ("finished_return_revision", "finished_return_source_id", "finished_return_inspection",)},
    83: {"fulfillment_shipping_documents": ("finished_packs",)},
    82: {"fulfillment_events": ("handoff_document_id", "handoff_pack_version")},
    81: {"fulfillment_events": ("finished_pack_id",)},
    80: {"fulfillment_events": ("finished_position_id", "finished_demand_id", "finished_pick_id", "finished_contents")},
    79: {"sim_customer_demand_events": ("finished_binding_id", "finished_reserved")},
    77: {"project_output_dispositions": ("reduced_offer_id", "reduced_draft_version")},
    76: {"project_opening_consumption_inputs": ("output_location_id",)},
    69: {"project_output_transfers": ("inspection_version",)},
    66: {"project_custody": ("reviewed_catalog_revision",)},
    64: {"build_project_revisions": ("build_status", "permanent_use")},
    63: {"build_project_revisions": ("color_change",)},
    62: {"sim_customer_demand_events": ("reviewed_project_revision",)},
    61: {"stock_build_holds": ("project_id", "project_revision")},
    57: {"opening_stock_admissions": ("reservation_after",)},
    50: {"fulfillment_handoff_shipping": ("opening_handoff_id", "receipt_handoff_id", "receipt_parcel_id")},
    48: {
        "fulfillment_postage": ("opening_parcel_id", "receipt_parcel_id"),
        "fulfillment_shipping_documents": ("opening_parcel_id", "receipt_parcel_id"),
    },
    47: {"opening_pick_events": ("parcel_id", "parcel_label", "pack_id")},
    41: {"deliveries": ("item_cost_extra_digits",)},
    38: {
        "deliveries": ("figure_grade", "buyer_note", "private_note"),
        "offers": ("buyer_description",),
    },
    32: {
        "fulfillment_events": ("basis_mode",),
        "deliveries": ("item_cost_scale_verified",),
        "purchases": ("pending_charge_scale_verified",),
        "purchase_invoice_components": ("amount_scale_verified","effective_date"),
    },
    25: {"sim_order_read_requests": ("collection_lane",)},
    16: {"offers": ("currency", "price_scale_verified")},
    17: {
        "offer_backing": ("purchase_revision",),
        "draft_backing_withdrawals": ("expected_offer_total",),
        "deliveries": ("set_contents",),
        "placements": ("set_contents",),
        "stock_part_out_outputs": ("set_contents",),
        "stock_loss_recoveries": ("set_contents", "result_position_id"),
        "offers": ("set_contents",),
    },
    23: {"stock_loss_postings": ("protected_buyer_quantity",)},
    24: {"sim_inventory_lots": ("unit_price",)},
}


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def release_files(s):
    return {
        p.relative_to(s.path / "release").as_posix(): digest(p)
        for p in sorted((s.path / "release").rglob("*"))
        if p.is_file()
    }


@contextmanager
def snapshot(s):
    with subprocess.Popen(
        [
            PG_BIN / ("psql" + EXT),
            "-X",
            "-qAt",
            "-v",
            "ON_ERROR_STOP=1",
            "-d",
            s.database,
        ],
        env=s.sql_env("bv_migrator"),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        creationflags=NO_WINDOW,
    ) as proc:
        try:
            proc.stdin.write(
                "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY; SELECT pg_export_snapshot();\n"
            )
            proc.stdin.flush()
            token = proc.stdout.readline().strip()
            if not re.fullmatch("[A-Fa-f0-9-]+", token):
                raise RuntimeError(
                    "Could not establish a consistent database snapshot."
                )
            yield token
        finally:
            proc.stdin.close()
            proc.wait(15)


def signatures(s, database, token=None):
    # jsonb gives stable field order. Length-prefix each UTF-8 row to keep record boundaries unambiguous.
    session = "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n"
    if token:
        session += f"SET TRANSACTION SNAPSHOT '{token}';\n"
    versions = s.sql(
        session + "SELECT version FROM brickvault.schema_version ORDER BY version; COMMIT;",
        database,
        role="bv_migrator",
    )
    history = versions.splitlines()
    tables = SCHEMA_FACTS.get(len(history))
    if tables is None or history != [str(i) for i in range(1, len(history) + 1)]:
        raise ValueError("Unsupported database schema history for backup verification.")
    return row_signatures(s, database, tables, session)


def row_signatures(s, database, tables, session="BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n", *, source_version=None):
    groups = {}
    for table in tables:
        payload = "to_jsonb(t)"
        if source_version is not None:
            for version, fields in ADDED_COLUMNS.items():
                if version > source_version:
                    for field in fields.get(table, ()):
                        payload += f" - '{field}'"
            payload = f"({payload})"
        stmt = (
            session
            + f"SET TIME ZONE 'UTC'; SELECT {payload}::text FROM brickvault.{table} t ORDER BY {payload}::text COLLATE \"C\";\nCOMMIT;"
        )
        rows = s.sql(stmt, database, role="bv_migrator")
        sig = hashlib.sha256()
        count = 0
        for row in rows.split("\n") if rows else ():
            data = row.encode("utf-8")
            sig.update(len(data).to_bytes(8, "big"))
            sig.update(data)
            count += 1
        groups[table] = {"rows": count, "sha256": sig.hexdigest()}
    return groups


def backup(s, destination):
    destination = Path(destination).resolve()
    if destination.exists():
        raise ValueError("Choose a new destination for the encrypted backup.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    staged = destination.with_name(
        "." + destination.name + "." + uuid.uuid4().hex + ".tmp"
    )
    try:
        with tempfile.TemporaryDirectory(dir=s.path) as scratch:
            folder = Path(scratch)
            dump = folder / "foundation.dump"
            with snapshot(s) as token:
                execute(
                    [
                        PG_BIN / ("pg_dump" + EXT),
                        "-Fc",
                        "--no-owner",
                        "--no-acl",
                        "--schema=brickvault",
                        "--exclude-table-data=brickvault.sessions",
                        "--exclude-table-data=brickvault.worker_health",
                        "--snapshot",
                        token,
                        "--file",
                        dump,
                        "-d",
                        s.database,
                    ],
                    env=s.sql_env("bv_migrator"),
                )
                facts = signatures(s, s.database, token)
            manifest = {
                "format": 1,
                "profile": "foundation",
                "api": "v1",
                "schema": facts["schema_version"]["rows"],
                "workspaceId": str(
                    uuid.UUID(s.config.get("workspaceId", s.config["id"]))
                ),
                "sourceInstanceId": str(uuid.UUID(s.config["id"])),
                "marketplaceRecoveryUntil": s.config.get("marketplaceRecoveryUntil"),
                "marketplacePolicyGeneration": s.config.get("marketplacePolicyGeneration"),
                "publicationStoreId": publication_store(s.config.get("publicationStoreId")),
                "publicationCommissioningAllowed": may_first_commission(s.config),
                "created": datetime.now(timezone.utc).isoformat(),
                "dumpSha256": digest(dump),
                "release": release_files(s),
                "facts": facts,
            }
            (folder / "manifest.json").write_text(
                json.dumps(manifest, sort_keys=True), encoding="utf-8"
            )
            with tarfile.open(folder / "snapshot.tar", "w") as archive:
                archive.add(dump, arcname="foundation.dump")
                archive.add(folder / "manifest.json", arcname="manifest.json")
            execute(
                [
                    BIN / ("age" + EXT),
                    "-r",
                    s.config["recipient"],
                    "-o",
                    staged,
                    folder / "snapshot.tar",
                ]
            )
            # Refuse overwriting a backup created concurrently at the requested destination.
            os.link(staged, destination)
        return manifest
    finally:
        staged.unlink(missing_ok=True)


def restore(s, source, identity, target):
    target = label(target)
    if target == s.database:
        raise ValueError(
            "Restore requires a new database; an active database cannot be the target."
        )
    identity = Path(identity).resolve()
    if s.path in identity.parents:
        raise ValueError(
            "Use an independent recovery identity outside the instance directory."
        )
    with tempfile.TemporaryDirectory(dir=s.path) as scratch:
        folder = Path(scratch)
        execute(
            [
                BIN / ("age" + EXT),
                "-d",
                "-i",
                identity,
                "-o",
                folder / "snapshot.tar",
                Path(source).resolve(),
            ]
        )
        with tarfile.open(folder / "snapshot.tar", "r:") as archive:
            members = archive.getmembers()
            if (
                len(members) != 2
                or {m.name for m in members} != {"manifest.json", "foundation.dump"}
                or not all(m.isfile() for m in members)
            ):
                raise ValueError("Invalid foundation archive layout.")
            archive.extractall(folder, filter="data")
        m = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        dump = folder / "foundation.dump"
        if (m.get("format"), m.get("profile"), m.get("api")) != (
            1,
            "foundation",
            "v1",
        ) or m.get("schema") not in SCHEMA_FACTS:
            raise ValueError("Unsupported backup format or release contract.")
        if digest(dump) != m.get("dumpSha256") or release_files(s) != m.get("release"):
            raise ValueError(
                "Backup checksum or recovery release mismatch. Use the matching published release."
            )
        lineage = str(uuid.UUID(m["workspaceId"]))
        origin = str(uuid.UUID(m["sourceInstanceId"])) if "sourceInstanceId" in m else None
        store = publication_store(m.get("publicationStoreId"))
        s.create_db(target)
        execute(
            [
                PG_BIN / ("pg_restore" + EXT),
                "--single-transaction",
                "--exit-on-error",
                "--no-owner",
                "--no-acl",
                "--dbname",
                target,
                dump,
            ],
            env=s.sql_env("bv_migrator"),
        )
        s.grants(target)
        facts = signatures(s, target)
        if facts != m["facts"] or facts["schema_version"]["rows"] != m["schema"]:
            raise RuntimeError(
                "Restored data failed verification. The isolated target is not promoted."
            )
        receipts = s.path / "verified-restores"
        receipts.mkdir(exist_ok=True)
        write_private(
            receipts / (target + ".json"),
            json.dumps(
                {"facts": m["facts"], "release": m["release"], "workspaceId": lineage,
                 "sourceInstanceId": origin, "marketplaceRecoveryUntil": m.get("marketplaceRecoveryUntil"),
                 "marketplacePolicyGeneration": m.get("marketplacePolicyGeneration"),
                 "publicationStoreId": store,
                 "publicationCommissioningAllowed": m.get("publicationCommissioningAllowed") is True and store is None}
            ),
        )
        return m


def publication_store(value):
    if value is None:
        return None
    identity = uuid.UUID(value)
    if identity.int == 0:
        raise ValueError("Invalid commissioned publication simulator identity.")
    return str(identity)


def may_first_commission(config):
    prior = config.get("publicationRecovery")
    return config.get("publicationStoreId") is None and (prior is None or prior.get("commissioningAllowed") is True)


def restore_publication_identity(s, proof):
    active_store = publication_store(s.config.get("publicationStoreId"))
    archived_store = publication_store(proof.get("publicationStoreId"))
    if active_store is not None and archived_store is not None and active_store != archived_store:
        raise ValueError("The recovery point names a different commissioned publication simulator.")
    same_workspace = str(uuid.UUID(s.config.get("workspaceId", s.config["id"]))) == proof["workspaceId"]
    store = archived_store or (active_store if same_workspace else None)
    first = (store is None and same_workspace and proof.get("sourceInstanceId") == str(uuid.UUID(s.config["id"]))
             and proof.get("publicationCommissioningAllowed") is True and may_first_commission(s.config)
             and s.sql("SELECT to_regclass('brickvault.sim_publication_events') IS NOT NULL;") == "t"
             and s.sql("SELECT NOT EXISTS (SELECT 1 FROM brickvault.sim_publication_events WHERE attempt_id IS NOT NULL);") == "t")
    return store, first


def activate(s, target):
    """Select a verified restore on this stopped instance and retain its former database."""
    from marketplace_recovery import transfer
    from runtime import exclusive, operation

    target = label(target)
    receipt = s.path / "verified-restores" / (target + ".json")
    if not receipt.is_file():
        raise ValueError(
            "Choose a database with a successful restore on this instance."
        )
    with operation(s), exclusive(s.path / "supervisor.lock"):
        if s.database == target and s.config.get("publicationRecovery", {}).get("target") == target:
            return  # An interrupted reply must not quarantine the selected database again.
        proof = json.loads(receipt.read_text(encoding="utf-8"))
        s.pg_start()
        try:
            if release_files(s) != proof["release"]:
                raise ValueError("Restore release changed after verification.")
            store, first = restore_publication_identity(s, proof)
            actual = signatures(s, target)
            path = receipt.with_suffix(".activation.json")
            hold, generation = transfer(s, target, actual, proof, path)
            merged = json.loads(path.read_bytes())["after"]
            if signatures(s, target) != merged:
                raise ValueError("Restore admission transfer did not preserve its expected facts.")
            s.grants(target)
            s.config.pop("marketplaceRecoveryUntil", None)
            if hold is not None:
                s.config["marketplaceRecoveryUntil"] = hold
            s.config.pop("marketplacePolicyGeneration", None)
            if generation is not None:
                s.config["marketplacePolicyGeneration"] = generation
            # A snapshot may predate an effect that the external store already applied.
            (s.path / "publication-simulator.json").unlink(missing_ok=True)
            s.config["publicationRecovery"] = {"generation": str(uuid.uuid4()), "target": target, "commissioningAllowed": first}
            s.config.pop("publicationStoreId", None)
            if store is not None:
                s.config["publicationStoreId"] = store
            s.config["workspaceId"] = proof["workspaceId"]
            s.config["database"] = target
            s.config["intakeGeneration"] = str(uuid.uuid4())
            s.save()
            s.database = target
        finally:
            s.pg_stop()
