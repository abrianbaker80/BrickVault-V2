"""Private state, PostgreSQL and process identities for one isolated foundation."""

import base64
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import tempfile
import uuid

from setup import ROOT, TOOLS, BIN, WIN, EXT

PG_BIN = TOOLS / "foundation/pgsql/bin"
DOTNET = TOOLS / "dotnet" / ("dotnet" + EXT)
RELEASE = TOOLS / "foundation/release"
API = ROOT / "src/BrickVault.Api"
UI = ROOT / "src/workbench"
PRIMARY = "bv_m2_primary"
NO_WINDOW = subprocess.CREATE_NO_WINDOW if WIN else 0


def child_env(*, desktop=False):
    # Give long-lived private processes only the OS settings they need to run.
    allowed = {
        "PATH",
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "PATHEXT",
        "TEMP",
        "TMP",
        "TMPDIR",
        "HOME",
        "USERPROFILE",
        "LOCALAPPDATA",
        "APPDATA",
        "LANG",
        "LC_ALL",
        "TZ",
        "SYSTEMDRIVE",
        "PROCESSOR_ARCHITECTURE",
        "NUMBER_OF_PROCESSORS",
        "PROGRAMFILES",
        "PROGRAMDATA",
        "PROGRAMFILES(X86)",
    }
    if desktop:
        allowed.update(
            (
                "DISPLAY",
                "XAUTHORITY",
                "WAYLAND_DISPLAY",
                "XDG_RUNTIME_DIR",
                "DBUS_SESSION_BUS_ADDRESS",
                "XDG_SESSION_TYPE",
            )
        )
    return {
        name: value for name, value in os.environ.items() if name.upper() in allowed
    }


def private_dir(path):
    path = Path(path).resolve()
    if ROOT == path or ROOT in path.parents:
        raise ValueError(
            "Keep private instance data and recovery keys outside the checkout."
        )
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if WIN:
        subprocess.run(
            [
                "pwsh",
                "-NoProfile",
                "-NonInteractive",
                "-File",
                Path(__file__).with_name("Protect-Directory.ps1"),
                "-LiteralPath",
                path,
            ],
            check=True,
            env=child_env(),
            creationflags=NO_WINDOW,
            stdout=subprocess.DEVNULL,
        )
    else:
        path.chmod(0o700)
    return path


def write_private(path, text, *, durable=False):
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temp.open("x", encoding="utf-8", newline="\n") as handle:
            if not WIN:
                os.chmod(temp, 0o600)
            handle.write(text)
            if durable:
                handle.flush()
                os.fsync(handle.fileno())
        os.replace(temp, path)
        if durable and not WIN:
            fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    finally:
        temp.unlink(missing_ok=True)


def execute(args, *, env=None, content=None, cwd=None):
    result = subprocess.run(
        args,
        input=content,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=child_env() if env is None else env,
        cwd=cwd,
        creationflags=NO_WINDOW,
    )
    if result.returncode:
        # Arguments, SQL errors and captured output may contain signed material or private paths.
        raise RuntimeError(f"{Path(args[0]).name} failed ({result.returncode}).")
    return result.stdout.strip()


def label(name):
    if not re.fullmatch(r"bv_m2_[a-z][a-z0-9_]{0,44}", name):
        raise ValueError("Choose a foundation database name beginning bv_m2_.")
    return name


def lan_endpoint(origin, expected_port=None):
    """Accept a canonical HTTPS DNS origin suitable for a Caddy site address."""
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    match = re.fullmatch(
        rf"https://((?:{label}\.)+[a-z](?:[a-z0-9-]{{0,61}}[a-z0-9])?):([1-9][0-9]{{0,4}})",
        origin if isinstance(origin, str) else "",
    )
    if not match:
        raise ValueError("Use a lowercase HTTPS DNS origin with an explicit port.")
    hostname, port = match[1], int(match[2])
    if (
        len(hostname) > 253
        or hostname.endswith(".localhost")
        or not 1024 <= port <= 65533
        or expected_port not in (None, port)
    ):
        raise ValueError(
            "The LAN DNS origin must use the instance's unprivileged HTTPS port."
        )
    return hostname, port


class Instance:
    def __init__(self, directory):
        self.path = Path(directory).resolve()
        self.config = json.loads(
            (self.path / "instance.json").read_text(encoding="utf-8")
        )
        if self.config["format"] != 1:
            raise ValueError("Unsupported foundation configuration format.")
        self.port = self.config["port"]
        if "lanOrigin" in self.config:
            lan_endpoint(self.config["lanOrigin"], self.port)
        self.database = label(self.config["database"])
        self.cluster = self.path / "pgdata"

    @property
    def origin(self):
        return self.config.get("lanOrigin", f"https://localhost:{self.port}")

    @property
    def gateway_bind(self):
        return "0.0.0.0" if "lanOrigin" in self.config else "127.0.0.1"

    @property
    def ca(self):
        return self.path / "caddy-store/pki/authorities/local/root.crt"

    def sql_env(self, role):
        return {
            **child_env(),
            "PGHOST": "127.0.0.1",
            "PGHOSTADDR": "127.0.0.1",
            "PGPORT": str(self.port + 2),
            "PGUSER": role,
            "PGPASSWORD": self.config["roles"][role],
            "PGCONNECT_TIMEOUT": "5",
            "PGCLIENTENCODING": "UTF8",
            "PGSSLMODE": "disable",
            "PGOPTIONS": "-c statement_timeout=60000",
        }

    def sql(self, text, database=None, role="bv_cluster_admin"):
        return execute(
            [
                PG_BIN / ("psql" + EXT),
                "-X",
                "-qAt",
                "--set",
                "ON_ERROR_STOP=1",
                "-d",
                database or self.database,
            ],
            env=self.sql_env(role),
            content=text,
        )

    def app_env(self, role, database=None):
        environment = {
            **child_env(),
            "DOTNET_ROOT": str(DOTNET.parent),
            "ASPNETCORE_ENVIRONMENT": "Development",
            "DOTNET_ENVIRONMENT": "Development",
            "BV_PROFILE": "foundation",
            "BV_PUBLIC_ORIGIN": self.origin,
            "BV_HTTP_PORT": str(self.port + 1),
            "BV_DB": "Host=127.0.0.1;Port="
            + str(self.port + 2)
            + ";Database="
            + label(database or self.database)
            + ";Username="
            + role
            + ";Password="
            + self.config["roles"][role]
            + ";Timeout=5;Command Timeout=20;Include Error Detail=false",
            "DOTNET_NOLOGO": "1",
            "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
        }
        if "marketplaceRecoveryUntil" in self.config:
            environment["BV_MARKETPLACE_RECOVERY_UNTIL"] = self.config["marketplaceRecoveryUntil"]
        if "marketplacePolicyGeneration" in self.config:
            environment["BV_MARKETPLACE_POLICY_GENERATION"] = str(uuid.UUID(self.config["marketplacePolicyGeneration"]))
        if "publicationStoreId" in self.config:
            environment["BV_PUBLICATION_STORE_ID"] = str(uuid.UUID(self.config["publicationStoreId"]))
        if "publicationRecovery" in self.config:
            recovery = self.config["publicationRecovery"]
            environment["BV_PUBLICATION_GENERATION"] = str(uuid.UUID(recovery["generation"]))
            qualified = recovery.get("proof") or {}
            if (qualified.get("generation") == recovery["generation"] and qualified.get("storeId") is not None
                    and qualified["storeId"] == self.config.get("publicationStoreId")):
                environment["BV_PUBLICATION_QUALIFIED_GENERATION"] = environment["BV_PUBLICATION_GENERATION"]
            if recovery.get("commissioningAllowed") is True:
                environment["BV_PUBLICATION_ALLOW_FIRST_COMMISSION"] = "true"
        if role == "bv_api":
            from inventory_reconciliation_worker import SETTINGS
            from publication_worker import SETTINGS as PUBLICATION_SETTINGS

            intake_generation = self.config.get("intakeGeneration", "")
            environment.update(
                BV_PUBLICATION_CONFIG=str(self.path / PUBLICATION_SETTINGS),
                BV_INVENTORY_RECONCILIATION_SETTINGS=str(self.path / SETTINGS),
                BV_WORKSPACE_ID=str(
                    uuid.UUID(self.config.get("workspaceId", self.config["id"]))
                ),
                # A copied database or activated recovery point must obtain freshly paired stations.
                BV_INTAKE_EPOCH=str(uuid.uuid5(uuid.UUID(self.config["id"]),
                    f"intake/{label(database or self.database)}/{intake_generation}")),
                BV_GATEWAY_TOKEN=self.config["gateway"],
                BV_SESSION_KEY=self.config["session"],
            )
        return environment

    def pg_start(self):
        cmd = PG_BIN / ("pg_ctl" + EXT)
        if subprocess.run(
            [cmd, "status", "-D", self.cluster],
            env=child_env(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ).returncode:
            # On Windows the postmaster inherits pg_ctl's standard handles for its lifetime.
            subprocess.run(
                [
                    cmd,
                    "start",
                    "-D",
                    self.cluster,
                    "-l",
                    self.path / "postgres.log",
                    "-w",
                    "-t",
                    "40",
                ],
                env=child_env(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=True,
                creationflags=NO_WINDOW,
            )

    def pg_stop(self):
        cmd = PG_BIN / ("pg_ctl" + EXT)
        if (
            subprocess.run(
                [cmd, "status", "-D", self.cluster],
                env=child_env(),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ).returncode
            == 0
        ):
            if WIN:
                execute([
                    "pwsh", "-NoProfile", "-NonInteractive", "-File",
                    Path(__file__).with_name("Stop-Postgres.ps1"),
                    "-PgCtl", cmd, "-Cluster", self.cluster, "-LogFile", self.path / "postgres.log",
                ])
            else:
                execute([cmd, "stop", "-D", self.cluster, "-m", "fast", "-w"])

    def create_db(self, name):
        name = label(name)
        self.sql(
            f"CREATE DATABASE {name} OWNER bv_migrator TEMPLATE template0;", "postgres"
        )
        self.sql(
            f"REVOKE ALL ON DATABASE {name} FROM PUBLIC; GRANT CONNECT ON DATABASE {name} TO bv_api,bv_worker; REVOKE ALL ON SCHEMA public FROM PUBLIC;",
            name,
        )

    def migrate(self, database=None, to=None):
        args = [DOTNET, self.path / "release/BrickVault.Api.dll", "migrate"]
        if to is not None:
            args += ["--to", str(to)]
        execute(
            args, env=self.app_env("bv_migrator", database), cwd=self.path / "release"
        )

    def grants(self, database=None):
        self.sql(
            """
            BEGIN;
            GRANT USAGE ON SCHEMA brickvault TO bv_api, bv_worker;
            GRANT SELECT ON ALL TABLES IN SCHEMA brickvault TO bv_api;
            GRANT INSERT,UPDATE ON brickvault.catalog,brickvault.locations TO bv_api;
            GRANT INSERT ON brickvault.commands,brickvault.audit,brickvault.jobs TO bv_api;
            GRANT INSERT,DELETE ON brickvault.sessions TO bv_api;
            GRANT SELECT ON brickvault.schema_version,brickvault.jobs,brickvault.job_effects,brickvault.worker_health TO bv_worker;
            GRANT UPDATE ON brickvault.jobs TO bv_worker;
            GRANT INSERT ON brickvault.job_effects TO bv_worker;
            GRANT INSERT,UPDATE ON brickvault.worker_health TO bv_worker;
            GRANT SELECT(expires_at),DELETE ON brickvault.sessions TO bv_worker;

            DROP POLICY IF EXISTS sessions_api ON brickvault.sessions;
            CREATE POLICY sessions_api ON brickvault.sessions TO bv_api
                USING (true) WITH CHECK (true);
            DROP POLICY IF EXISTS sessions_worker_read ON brickvault.sessions;
            CREATE POLICY sessions_worker_read ON brickvault.sessions FOR SELECT TO bv_worker
                USING (expires_at <= statement_timestamp());
            DROP POLICY IF EXISTS sessions_worker_delete ON brickvault.sessions;
            CREATE POLICY sessions_worker_delete ON brickvault.sessions FOR DELETE TO bv_worker
                USING (expires_at <= statement_timestamp());
            ALTER TABLE brickvault.sessions ENABLE ROW LEVEL SECURITY;
            DO $grants$
            BEGIN
                IF (SELECT max(version) FROM brickvault.schema_version) >= 3 THEN
                    GRANT INSERT ON brickvault.purchases, brickvault.deliveries,
                        brickvault.placements, brickvault.offers, brickvault.offer_backing TO bv_api;
                    GRANT UPDATE (revision) ON brickvault.purchases TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 4 THEN
                    GRANT INSERT ON brickvault.placement_transfers,brickvault.placement_transfer_backing TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 5 THEN
                    GRANT INSERT (id,command_id,purchase_id,position_id,location_id,location_code,
                        expected_purchase_revision,counted_quantity,reason)
                        ON brickvault.stock_count_observations TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 6 THEN
                    GRANT INSERT ON brickvault.stock_build_holds, brickvault.stock_build_hold_releases TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 7 THEN
                    GRANT INSERT (id,command_id,purchase_id,position_id,location_id,location_code,
                        case_id,observation_id,expected_purchase_revision,reason)
                        ON brickvault.stock_loss_postings TO bv_api;
                    GRANT INSERT (loss_id,offer_id,quantity) ON brickvault.stock_loss_offer_reductions TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 8 THEN
                    GRANT INSERT ON brickvault.recount_previews, brickvault.recount_preview_targets,
                        brickvault.recount_batches, brickvault.recount_results TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 9 THEN
                    GRANT INSERT (id,command_id,purchase_id,position_id,offer_id,location_id,location_code,
                        expected_purchase_revision,quantity,reason) ON brickvault.draft_backing_withdrawals TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 10 THEN
                    GRANT INSERT (loss_id) ON brickvault.stock_loss_quarantine_reviews TO bv_api;
                    GRANT INSERT (loss_id,quarantine_id,quantity) ON brickvault.stock_loss_quarantine_attributions TO bv_api;
                    GRANT INSERT (id,command_id,purchase_id,position_id,location_id,location_code,catalog_id,
                        catalog_revision,expected_purchase_revision,quantity,reason) ON brickvault.stock_quarantines TO bv_api;
                    GRANT INSERT (id,command_id,purchase_id,position_id,location_id,location_code,catalog_id,
                        catalog_revision,expected_purchase_revision,quantity,reason,quarantine_id,inspection_result)
                        ON brickvault.stock_quarantine_releases TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 11 THEN
                    GRANT INSERT (id,command_id,purchase_id,position_id,location_id,location_code,
                        case_id,observation_id,expected_purchase_revision,reason)
                        ON brickvault.stock_shortage_closures TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 12 THEN
                    GRANT INSERT (id,command_id,purchase_id,position_id,location_id,location_code,loss_id,
                        expected_purchase_revision,catalog_id,catalog_revision,confirmed_identity,reason)
                        ON brickvault.stock_loss_recoveries TO bv_api;
                    GRANT INSERT (recovery_id,quarantine_id,saleable_quantity,quarantine_quantity)
                        ON brickvault.stock_loss_recovery_allocations TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 13 THEN
                    GRANT INSERT (id,command_id,purchase_id,source_position_id,source_location_id,
                        source_location_code,source_catalog_id,source_catalog_revision,expected_purchase_revision,
                        quantity,reason,residual_item_cost_minor) ON brickvault.stock_part_outs TO bv_api;
                    GRANT INSERT (part_out_id,line_id,catalog_id,catalog_revision,location_id,location_code,
                        quantity,item_cost_minor,disposition) ON brickvault.stock_part_out_outputs TO bv_api;
                    GRANT INSERT (part_out_id,line_id,disposition,description,quantity)
                        ON brickvault.stock_part_out_residuals TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 14 THEN
                    GRANT INSERT (id,command_id,location_id,revision,kind,label,reason,physical_quantity,position_count)
                        ON brickvault.location_registry_events TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 15 THEN
                    GRANT INSERT (id,command_id,location_id,revision,piece_limit,reason)
                        ON brickvault.location_capacity_events TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 17 THEN
                    GRANT INSERT (expected_offer_total) ON brickvault.draft_backing_withdrawals TO bv_api;
                    GRANT INSERT (set_contents) ON brickvault.stock_part_out_outputs, brickvault.stock_loss_recoveries TO bv_api;
                    GRANT INSERT (id,command_id,purchase_id,expected_purchase_revision,source_position_id,
                        catalog_id,catalog_revision,location_id,location_code,quantity,set_contents,reason)
                        ON brickvault.set_position_inspections TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 18 THEN
                    GRANT INSERT (id,command_id,purchase_id,expected_revision,component_kind,amount_minor,currency,source)
                        ON brickvault.purchase_invoice_components TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 19 THEN
                    GRANT SELECT, INSERT ON brickvault.sim_inventory_sweeps TO bv_worker;
                    GRANT SELECT ON brickvault.sim_inventory_scopes, brickvault.sim_inventory_lots TO bv_worker;
                    -- Logical restores intentionally omit ACLs, including PostgreSQL's default PUBLIC execute.
                    REVOKE ALL ON FUNCTION brickvault.record_sim_inventory_scope(uuid,text,text,text,jsonb) FROM PUBLIC;
                    GRANT EXECUTE ON FUNCTION brickvault.record_sim_inventory_scope(uuid,text,text,text,jsonb) TO bv_worker;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 20 THEN
                    GRANT SELECT, INSERT ON brickvault.sim_order_scans, brickvault.sim_order_scan_scopes TO bv_worker;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 21 THEN
                    GRANT SELECT, INSERT ON brickvault.sim_order_read_requests,
                        brickvault.sim_order_read_headers, brickvault.sim_order_read_attempts, brickvault.sim_order_revisions TO bv_worker;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 22 THEN
                    GRANT INSERT (id,command_id,sweep_id,inventory_id,offer_id,reason,set_contents,offer_evidence)
                        ON brickvault.sim_lot_bindings TO bv_api;
                    GRANT INSERT (binding_id,command_id,reason) ON brickvault.sim_lot_binding_retirements TO bv_api;
                    GRANT INSERT (id,sequence_no,command_id,order_id,revision,inventory_id,binding_id,state,reason,backing)
                        ON brickvault.sim_order_lot_resolutions TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 23 THEN
                    GRANT SELECT ON brickvault.sim_customer_demand_frontiers, brickvault.sim_customer_demand_events,
                        brickvault.sim_customer_demand_allocations, brickvault.current_customer_demands,
                        brickvault.current_buyer_reservations, brickvault.current_buyer_reservation_totals,
                        brickvault.sim_order_lot_resolutions, brickvault.sim_lot_bindings, brickvault.sim_lot_binding_retirements,
                        brickvault.current_offer_backing, brickvault.current_placement_stock,
                        brickvault.position_set_contents, brickvault.current_build_holds, brickvault.current_position_quarantine TO bv_worker;
                    GRANT SELECT (id,catalog_id,catalog_revision,set_contents) ON brickvault.offers TO bv_worker;
                    GRANT SELECT (id,revision,integration_eligible) ON brickvault.catalog TO bv_worker;
                    GRANT SELECT (id,code) ON brickvault.locations TO bv_worker;
                    GRANT SELECT (id,position_id,resolved_by_command_id) ON brickvault.stock_shortage_cases TO bv_worker;
                    GRANT SELECT (id,position_id,expected_purchase_revision,counted_quantity) ON brickvault.stock_count_observations TO bv_worker;
                    GRANT SELECT (id,revision) ON brickvault.purchases TO bv_worker;
                    GRANT INSERT (order_id,revision) ON brickvault.sim_customer_demand_frontiers TO bv_worker;
                    GRANT INSERT (id,sequence_no,order_id,revision,inventory_id,binding_id,state,reason,required_quantity,protected_quantity)
                        ON brickvault.sim_customer_demand_events TO bv_worker;
                    GRANT INSERT (id,sequence_no,order_id,revision,inventory_id,binding_id,state,reason,required_quantity,protected_quantity,
                        command_id,hold_release_id) ON brickvault.sim_customer_demand_events TO bv_api;
                    GRANT INSERT (event_id,position_id,quantity,from_offer_quantity) ON brickvault.sim_customer_demand_allocations
                        TO bv_api,bv_worker;
                    REVOKE ALL ON FUNCTION brickvault.lock_sim_customer_demand_sources(bigint,integer) FROM PUBLIC;
                    GRANT EXECUTE ON FUNCTION brickvault.lock_sim_customer_demand_sources(bigint,integer) TO bv_api,bv_worker;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 25 THEN
                    GRANT SELECT, INSERT ON brickvault.sim_marketplace_calls, brickvault.sim_marketplace_call_outcomes TO bv_worker;
                    GRANT SELECT, INSERT ON brickvault.sim_order_collection_hints TO bv_worker;
                    GRANT SELECT, INSERT, UPDATE (daily_limit,order_reserve,recovery_policy_generation) ON brickvault.sim_marketplace_policy TO bv_worker;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 26 THEN
                    GRANT SELECT ON brickvault.sim_publication_intents,brickvault.sim_publication_events,
                        brickvault.sim_publication_reads,brickvault.current_sim_lot_bindings TO bv_worker;
                    REVOKE SELECT (purchase_id,currency,unit_price_minor,price_scale_verified,command_id) ON brickvault.offers FROM bv_worker;
                    REVOKE SELECT (item_number,item_type,condition,color_state,color_id,completeness,variant) ON brickvault.catalog FROM bv_worker;
                    REVOKE SELECT (command_id,entity_id,kind) ON brickvault.commands FROM bv_worker;
                    REVOKE SELECT (command_id) ON brickvault.audit FROM bv_worker;
                    REVOKE ALL ON FUNCTION brickvault.read_offer_evidence(uuid[]) FROM PUBLIC;
                    GRANT EXECUTE ON FUNCTION brickvault.read_offer_evidence(uuid[]) TO bv_api,bv_worker;
                    GRANT INSERT ON brickvault.sim_publication_intents TO bv_api;
                    GRANT UPDATE (desired,observed,before_image,affected,attempt_id,outcome,state,reason,revision,
                        fenced,refresh_requested,updated_at,next_eligible_at) ON brickvault.sim_publication_intents TO bv_api,bv_worker;
                    GRANT INSERT ON brickvault.sim_publication_events TO bv_api,bv_worker;
                    GRANT INSERT ON brickvault.sim_publication_reads TO bv_worker;
                    REVOKE ALL ON FUNCTION brickvault.lock_publication_offer(uuid) FROM PUBLIC;
                    REVOKE ALL ON FUNCTION brickvault.finish_publication_binding(uuid,uuid,uuid,bigint,smallint,jsonb,bytea) FROM PUBLIC;
                    GRANT EXECUTE ON FUNCTION brickvault.lock_publication_offer(uuid) TO bv_worker;
                    GRANT EXECUTE ON FUNCTION brickvault.finish_publication_binding(uuid,uuid,uuid,bigint,smallint,jsonb,bytea) TO bv_worker;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 27 THEN
                    GRANT INSERT (id,inventory_id) ON brickvault.sim_inventory_reconciliation_requests TO bv_api;
                    GRANT SELECT ON brickvault.sim_inventory_reconciliation_requests TO bv_worker;
                    GRANT SELECT, INSERT ON brickvault.sim_inventory_reconciliation_starts,
                        brickvault.sim_inventory_reconciliation_outcomes TO bv_worker;
                    GRANT SELECT,INSERT ON brickvault.sim_publication_issuer_closures TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 28 THEN
                    GRANT INSERT ON brickvault.fulfillment_events,brickvault.fulfillment_movements,brickvault.fulfillment_parcels TO bv_api;
                    GRANT SELECT ON brickvault.fulfillment_line_progress TO bv_worker;
                    GRANT EXECUTE ON FUNCTION brickvault.reconcile_fulfillment_custody(bigint,integer) TO bv_api,bv_worker;
                    REVOKE ALL ON FUNCTION brickvault.fulfillment_cost_slots() FROM PUBLIC, bv_api, bv_worker;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 29 THEN
                    GRANT INSERT ON brickvault.fulfillment_address_reviews TO bv_api;
                    GRANT INSERT (order_id,revision,request_id,terms,terms_digest), SELECT (order_id,revision,terms_digest)
                        ON brickvault.fulfillment_order_terms TO bv_worker;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 30 THEN
                    GRANT INSERT ON brickvault.fulfillment_refund_reviews,brickvault.fulfillment_command_closures,brickvault.fulfillment_postage,brickvault.fulfillment_shipping_documents TO bv_api;
                    GRANT SELECT ON brickvault.fulfillment_dispatch_steps,brickvault.fulfillment_dispatch_events,
                        brickvault.fulfillment_dispatch_targets TO bv_worker;
                    GRANT UPDATE(state,version,reason,store_id,generation,notice,next_check) ON brickvault.fulfillment_dispatch_steps TO bv_api,bv_worker;
                    GRANT INSERT ON brickvault.fulfillment_dispatch_approvals TO bv_api;
                    GRANT SELECT(order_id,revision,store_id) ON brickvault.fulfillment_shipped_revisions TO bv_worker;
                    GRANT EXECUTE ON FUNCTION brickvault.witness_local_shipment(bigint,integer,uuid,text,text) TO bv_worker;
                    GRANT SELECT(step_id,order_id,order_revision,manifest_basis) ON brickvault.fulfillment_dispatch_approvals TO bv_worker;
                    GRANT INSERT ON brickvault.fulfillment_dispatch_events TO bv_api;
                    GRANT INSERT(step_id,version,state,reason,store_id,observed_tracking,observed_status,observed_drive_thru,evidence_order_revision,evidence_basis,http_status,notice)
                        ON brickvault.fulfillment_dispatch_events TO bv_worker;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 31 THEN
                    GRANT INSERT ON brickvault.pricing_commands,brickvault.pricing_rules,brickvault.pricing_controls,
                        brickvault.pricing_guide_attempts,brickvault.pricing_guide_results,brickvault.pricing_batches,
                        brickvault.pricing_batch_lines,brickvault.pricing_batch_sends,brickvault.pricing_line_outcomes TO bv_api;
                    GRANT INSERT ON brickvault.sim_marketplace_calls,brickvault.sim_marketplace_call_outcomes TO bv_api;
                    GRANT EXECUTE ON FUNCTION brickvault.lock_publication_offer(uuid) TO bv_api;
                    GRANT SELECT ON brickvault.pricing_commands,brickvault.pricing_rules,brickvault.pricing_controls,
                        brickvault.pricing_guide_attempts,brickvault.pricing_guide_results,brickvault.pricing_batch_lines,
                        brickvault.pricing_line_outcomes TO bv_worker;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 32 THEN
                    GRANT INSERT (amount_scale_verified,effective_date) ON brickvault.purchase_invoice_components TO bv_api;
                    GRANT INSERT ON brickvault.financial_settlement_entries,brickvault.financial_invoice_allocations,
                        brickvault.financial_invoice_allocation_closures TO bv_api;
                    GRANT SELECT ON brickvault.financial_receipt_fifo TO bv_worker;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 33 THEN
                    GRANT INSERT (id,workspace_id,epoch,name,pairing_digest,pairing_expires_at),
                        UPDATE (pairing_digest,credential_digest,paired_at,last_seen_at,agent_version,protocol_version,capabilities,revoked_at)
                        ON brickvault.intake_stations TO bv_api;
                    GRANT INSERT (id,station_id,kind,draft_id,tare_job_id,receipt_id,mode,replaces_job_id,payload,state,queued_until),
                        UPDATE (state,released_at,dispatch_digest,dispatched_at,execute_before,result_digest,evidence,review_note,completed_at)
                        ON brickvault.intake_station_jobs TO bv_api;
                    GRANT INSERT ON brickvault.intake_station_events TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 34 THEN
                    GRANT INSERT ON brickvault.intake_unit_weights,brickvault.intake_receipt_evidence,
                        brickvault.intake_receipt_label_intents TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 36 THEN
                    GRANT INSERT ON brickvault.catalog_visual_colors,brickvault.catalog_visual_images TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 37 THEN
                    GRANT INSERT ON brickvault.bin_lock_policy_events,brickvault.bin_lock_events TO bv_api;
                    GRANT EXECUTE ON FUNCTION brickvault.bin_allows_part(uuid,uuid,integer) TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 38 THEN
                    GRANT EXECUTE ON FUNCTION brickvault.position_buyer_description(uuid) TO bv_api;
                    GRANT EXECUTE ON FUNCTION brickvault.read_offer_with_description(uuid[]) TO bv_api,bv_worker;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 39 THEN
                    GRANT INSERT ON brickvault.figure_bags,brickvault.figure_repairs,brickvault.figure_inputs TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 40 THEN
                    REVOKE ALL ON brickvault.opening_runs, brickvault.opening_sources, brickvault.opening_lots,
                        brickvault.opening_positions, brickvault.opening_orders, brickvault.opening_lines,
                        brickvault.opening_claims, brickvault.opening_seals FROM bv_api, bv_worker;
                    -- Restoring without ACLs restores the default PUBLIC execute privilege.
                    REVOKE ALL ON FUNCTION brickvault.protect_opening(), brickvault.validate_opening()
                        FROM PUBLIC, bv_api, bv_worker;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 42 THEN
                    REVOKE ALL ON brickvault.opening_cost_declarations, brickvault.opening_cost_layers,
                        brickvault.opening_cost_balances FROM PUBLIC, bv_api, bv_worker;
                    REVOKE ALL ON FUNCTION brickvault.opening_cost_object(jsonb), brickvault.validate_opening_cost()
                        FROM PUBLIC, bv_api, bv_worker;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 43 THEN
                    REVOKE ALL ON brickvault.opening_claim_assignments, brickvault.opening_position_custody
                        FROM PUBLIC, bv_api, bv_worker;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 44 THEN
                    REVOKE ALL ON brickvault.opening_fulfillment_sources, brickvault.opening_fulfillment_basis
                        FROM PUBLIC, bv_api, bv_worker;
                    REVOKE ALL ON FUNCTION brickvault.fulfillment_basis_slice(uuid,uuid,uuid,int4multirange,integer)
                        FROM PUBLIC, bv_api, bv_worker;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 45 THEN
                    REVOKE ALL ON brickvault.opening_stock_admissions, brickvault.opening_stock_candidates,
                        brickvault.physical_stock_positions FROM PUBLIC, bv_api, bv_worker;
                    REVOKE ALL ON FUNCTION brickvault.guard_opening_stock(), brickvault.location_physical_stock(uuid)
                        FROM PUBLIC, bv_api, bv_worker;
                    GRANT SELECT ON brickvault.physical_stock_positions TO bv_api;
                    GRANT EXECUTE ON FUNCTION brickvault.location_physical_stock(uuid) TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 46 THEN
                    REVOKE ALL ON brickvault.opening_pick_events, brickvault.opening_pick_sources,
                        brickvault.opening_pick_balances, brickvault.opening_stock_scopes,
                        brickvault.opening_pick_history FROM PUBLIC, bv_api, bv_worker;
                    REVOKE ALL ON FUNCTION brickvault.guard_opening_pick(), brickvault.require_opening_pick_receipt(),
                        brickvault.guard_opening_binding(), brickvault.guard_receipt_pick_tote(),
                        brickvault.pick_tote_conflict(bigint,text,boolean),
                        brickvault.post_opening_pick(uuid,uuid,uuid,uuid,uuid,uuid,integer,integer,text,text,text,text,integer,uuid,text,integer)
                        FROM PUBLIC, bv_api, bv_worker;
                    GRANT SELECT ON brickvault.opening_pick_sources, brickvault.opening_pick_balances,
                        brickvault.opening_stock_scopes, brickvault.opening_pick_history TO bv_api;
                    GRANT EXECUTE ON FUNCTION brickvault.pick_tote_conflict(bigint,text,boolean),
                        brickvault.post_opening_pick(uuid,uuid,uuid,uuid,uuid,uuid,integer,integer,text,text,text,text,integer,uuid,text,integer)
                        TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 47 THEN
                    REVOKE ALL ON brickvault.opening_parcel_balances, brickvault.opening_loose_balances,
                        brickvault.opening_pack_sources FROM PUBLIC, bv_api, bv_worker;
                    REVOKE ALL ON FUNCTION brickvault.guard_receipt_parcel_label(),
                        brickvault.post_opening_pack(uuid,uuid,uuid,uuid,uuid,uuid,integer,integer,text,bigint,text,text,integer,text,integer,uuid,uuid,uuid,text)
                        FROM PUBLIC, bv_api, bv_worker;
                    GRANT SELECT ON brickvault.opening_pack_sources TO bv_api;
                    GRANT EXECUTE ON FUNCTION
                        brickvault.post_opening_pack(uuid,uuid,uuid,uuid,uuid,uuid,integer,integer,text,bigint,text,text,integer,text,integer,uuid,uuid,uuid,text)
                        TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 48 THEN
                    REVOKE ALL ON brickvault.opening_shipping_orders, brickvault.opening_shipping_parcels,
                        brickvault.opening_shipping_lines FROM PUBLIC, bv_api, bv_worker;
                    REVOKE ALL ON FUNCTION brickvault.guard_shipping_origin() FROM PUBLIC, bv_api, bv_worker;
                    GRANT SELECT ON brickvault.opening_shipping_orders, brickvault.opening_shipping_parcels,
                        brickvault.opening_shipping_lines TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 49 THEN
                    REVOKE ALL ON brickvault.opening_handoffs, brickvault.opening_custody_versions,
                        brickvault.opening_net_packs, brickvault.opening_handoff_lines, brickvault.opening_current_stock,
                        brickvault.opening_parcel_details FROM PUBLIC, bv_api, bv_worker;
                    REVOKE ALL ON FUNCTION brickvault.protect_opening_handoff(), brickvault.require_opening_handoff_receipt(),
                        brickvault.post_opening_handoff(uuid,uuid,bigint,integer,integer,integer,uuid,uuid,uuid,text,text,text,integer,text,boolean)
                        FROM PUBLIC, bv_api, bv_worker;
                    GRANT SELECT ON brickvault.opening_parcel_details, brickvault.opening_custody_versions TO bv_api;
                    GRANT EXECUTE ON FUNCTION
                        brickvault.post_opening_handoff(uuid,uuid,bigint,integer,integer,integer,uuid,uuid,uuid,text,text,text,integer,text,boolean)
                        TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 50 THEN
                    REVOKE ALL ON brickvault.dispatch_handoff_sequence, brickvault.dispatch_shipped_lines,
                        brickvault.opening_dispatch_status FROM PUBLIC, bv_api, bv_worker;
                    REVOKE ALL ON FUNCTION brickvault.record_opening_dispatch(), brickvault.enqueue_shipment(uuid,bigint)
                        FROM PUBLIC, bv_api, bv_worker;
                    GRANT SELECT ON brickvault.opening_dispatch_status TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 51 THEN
                    REVOKE ALL ON brickvault.financial_order_handoffs, brickvault.financial_order_custody
                        FROM PUBLIC, bv_api, bv_worker;
                    GRANT SELECT ON brickvault.financial_order_handoffs, brickvault.financial_order_custody TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 52 THEN
                    REVOKE ALL ON brickvault.financial_opening_inventory, brickvault.financial_opening_controls
                        FROM PUBLIC, bv_api, bv_worker;
                    GRANT SELECT ON brickvault.financial_opening_inventory, brickvault.financial_opening_controls TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 54 THEN
                    REVOKE ALL ON brickvault.opening_count_events, brickvault.opening_count_state,
                        brickvault.opening_count_history, brickvault.opening_count_shortages FROM PUBLIC, bv_api, bv_worker;
                    REVOKE ALL ON FUNCTION brickvault.guard_opening_count(), brickvault.require_opening_count_receipt(),
                        brickvault.guard_opening_count_pick(),
                        brickvault.post_opening_count(uuid,uuid,uuid,uuid,uuid,integer,integer,integer,integer,text,text,integer,text,uuid,uuid)
                        FROM PUBLIC, bv_api, bv_worker;
                    GRANT SELECT ON brickvault.opening_count_state, brickvault.opening_count_history,
                        brickvault.opening_count_shortages TO bv_api;
                    GRANT EXECUTE ON FUNCTION
                        brickvault.post_opening_count(uuid,uuid,uuid,uuid,uuid,integer,integer,integer,integer,text,text,integer,text,uuid,uuid)
                        TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 55 THEN
                    REVOKE ALL ON brickvault.opening_recount_targets, brickvault.opening_recount_resolutions
                        FROM PUBLIC, bv_api, bv_worker;
                    REVOKE ALL ON FUNCTION brickvault.guard_opening_recount_targets(),
                        brickvault.protect_opening_recount(), brickvault.resolve_opening_recount()
                        FROM PUBLIC, bv_api, bv_worker;
                    GRANT SELECT, INSERT ON brickvault.opening_recount_targets TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 56 THEN
                    REVOKE ALL ON brickvault.opening_demand_proof FROM PUBLIC, bv_api, bv_worker;
                    GRANT SELECT ON brickvault.opening_demand_proof TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 57 THEN
                    REVOKE ALL ON brickvault.opening_reservation_evidence, brickvault.opening_reservations
                        FROM PUBLIC, bv_api, bv_worker;
                    REVOKE ALL ON FUNCTION brickvault.opening_admission_boundary(), brickvault.order_hint_boundary(),
                        brickvault.guard_opening_reservation(),
                        brickvault.require_opening_reservation_receipt(), brickvault.protect_reserved_order(),
                        brickvault.post_opening_reservation(uuid,uuid,uuid,uuid,text,bigint,integer,integer,integer,integer,integer,integer,uuid,uuid,uuid,uuid,uuid)
                        FROM PUBLIC, bv_api, bv_worker;
                    GRANT SELECT ON brickvault.opening_reservation_evidence, brickvault.opening_reservations TO bv_api;
                    GRANT SELECT (remote_order) ON brickvault.opening_reservations TO bv_worker;
                    GRANT EXECUTE ON FUNCTION
                        brickvault.post_opening_reservation(uuid,uuid,uuid,uuid,text,bigint,integer,integer,integer,integer,integer,integer,uuid,uuid,uuid,uuid,uuid)
                        TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 58 THEN
                    REVOKE ALL ON brickvault.storage_policies,brickvault.storage_bins,brickvault.storage_items
                        FROM PUBLIC, bv_api, bv_worker;
                    REVOKE ALL ON brickvault.storage_catalog_history,brickvault.storage_identities FROM PUBLIC, bv_api, bv_worker;
                    GRANT SELECT ON brickvault.storage_identities TO bv_api;
                    GRANT SELECT,INSERT ON brickvault.storage_policies,brickvault.storage_bins,brickvault.storage_items TO bv_api;
                    GRANT EXECUTE ON FUNCTION brickvault.storage_candidates(uuid,integer,integer,uuid),
                        brickvault.storage_grid(numeric,numeric,numeric,numeric,numeric,numeric,boolean) TO bv_api;
                END IF;
                IF (SELECT max(version) FROM brickvault.schema_version) >= 60 THEN
                    REVOKE ALL ON brickvault.build_project_revisions FROM PUBLIC, bv_api, bv_worker;
                    GRANT SELECT,INSERT ON brickvault.build_project_revisions TO bv_api;
                END IF;
            END $grants$;
            COMMIT;
        """,
            database,
            role="bv_migrator",
        )

    def save(self):
        write_private(
            self.path / "instance.json", json.dumps(self.config, indent=2) + "\n"
        )


def password_hash(password):
    return execute([BIN / ("caddy" + EXT), "hash-password"], content=password + "\n")


def probe_listener(host, port):
    # Match server bind semantics. On POSIX a closed reusable socket may still be in TIME_WAIT.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        option = socket.SO_EXCLUSIVEADDRUSE if WIN else socket.SO_REUSEADDR
        probe.setsockopt(socket.SOL_SOCKET, option, 1)
        probe.bind((host, port))
        probe.listen(1)


def init(
    directory, recovery, port, *, release=RELEASE, lan_origin=None, recipient=None
):
    directory = Path(directory).resolve()
    if (recipient is None) == (recovery is None):
        raise ValueError(
            "Choose a recovery identity directory or an external public age recipient."
        )
    if directory.exists() and any(directory.iterdir()):
        raise ValueError("New instance requires an empty dedicated directory.")
    if not 1024 <= port <= 65533:
        raise ValueError("Choose three available consecutive unprivileged ports.")
    if lan_origin is not None:
        lan_endpoint(lan_origin, port)
    for number in range(port, port + 3):
        host = "0.0.0.0" if number == port and lan_origin else "127.0.0.1"
        probe_listener(host, number)
    release = Path(release).resolve()
    if not (release / "BrickVault.Api.dll").is_file():
        raise ValueError("Build the release before initializing an instance.")
    uid = uuid.uuid4().hex
    if recipient is not None:
        if not re.fullmatch(r"age1[a-z0-9]{58}", recipient):
            raise ValueError("Supply a public X25519 age recipient.")
        with tempfile.TemporaryDirectory() as scratch:
            probe = private_dir(scratch) / "probe.age"
            execute([BIN / ("age" + EXT), "-r", recipient, "-o", probe], content="")
        private_dir(directory)
    else:
        recovery = Path(recovery).resolve()
        if (
            directory == recovery
            or directory in recovery.parents
            or recovery in directory.parents
        ):
            raise ValueError(
                "Use separate, non-overlapping directories for runtime and independent recovery."
            )
        if recovery.exists() and any(
            not (entry.is_file() and re.fullmatch(r"[0-9a-f]{32}\.agekey", entry.name))
            for entry in recovery.iterdir()
        ):
            raise ValueError(
                "Use a dedicated key directory with only foundation recovery identities."
            )
        private_dir(directory)
        private_dir(recovery)
        keyfile = recovery / (uid + ".agekey")
        execute([BIN / ("age-keygen" + EXT), "-o", keyfile])
        recipient = execute([BIN / ("age-keygen" + EXT), "-y", keyfile])
    password = secrets.token_urlsafe(24)
    config = {
        "format": 1,
        "id": uid,
        "port": port,
        "database": PRIMARY,
        "recipient": recipient,
        "gateway": secrets.token_urlsafe(40),
        "session": base64.b64encode(os.urandom(32)).decode(),
        "owner_hash": password_hash(password),
        "roles": {
            r: secrets.token_urlsafe(32)
            for r in ("bv_cluster_admin", "bv_migrator", "bv_api", "bv_worker")
        },
    }
    if lan_origin is not None:
        config["lanOrigin"] = lan_origin
    write_private(directory / "instance.json", json.dumps(config, indent=2) + "\n")
    write_private(directory / "owner-login.txt", "operator\n" + password + "\n")
    shutil.copytree(release, directory / "release")
    inst = Instance(directory)
    pw = directory / "initdb.pw"
    write_private(pw, config["roles"]["bv_cluster_admin"] + "\n")
    try:
        execute(
            [
                PG_BIN / ("initdb" + EXT),
                "-D",
                inst.cluster,
                "-U",
                "bv_cluster_admin",
                "--pwfile",
                pw,
                "--auth=scram-sha-256",
                "--encoding=UTF8",
                "--locale=C",
            ]
        )
    finally:
        pw.unlink(missing_ok=True)
    with (inst.cluster / "postgresql.conf").open("a", encoding="utf-8") as pg:
        pg.write(
            f"\nlisten_addresses='127.0.0.1'\nport={port+2}\nunix_socket_directories=''\nlog_min_error_statement=panic\n"
        )
    inst.pg_start()
    try:
        for role, pwd in config["roles"].items():
            if role != "bv_cluster_admin":
                inst.sql(
                    f"CREATE ROLE {role} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD '{pwd}';",
                    "postgres",
                )
        inst.sql(
            "REVOKE CONNECT,TEMP ON DATABASE postgres FROM PUBLIC; REVOKE CONNECT,TEMP ON DATABASE template1 FROM PUBLIC;",
            "postgres",
        )
        inst.create_db(PRIMARY)
        inst.migrate()
        inst.grants()
    finally:
        inst.pg_stop()
    return inst
