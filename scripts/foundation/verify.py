"""Exercise product workflows and staged upgrades in a lab, with opt-in recovery drills."""

import base64
import errno
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from unittest.mock import patch
import http.client
import http.cookiejar
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid

from browser import main as open_browser, remote_connection
from instance import (
    BIN,
    DOTNET,
    EXT,
    NO_WINDOW,
    ROOT,
    UI,
    WIN,
    Instance,
    child_env,
    execute,
    init,
    lan_endpoint,
    probe_listener,
)
from manage import FOCUSED_PROJECTS
from recovery import SCHEMA_FACTS, backup, restore
from runtime import (
    ORDER_DISCOVERY_SCHEDULE,
    configure_lan,
    configure_order_discovery,
    end,
    order_discovery_status,
    ready,
    readiness_token,
    rotate,
    start,
    start_gateway,
    stop,
)
from verify_focused import isolated_instance, run_project

CURRENT_SCHEMA = max(SCHEMA_FACTS)


def require(ok, reason):
    if not ok:
        raise AssertionError(reason)


class LocalGateway(urllib.request.HTTPSHandler):
    """Use the lab's IPv4 listener while retaining the canonical HTTPS identity."""

    def __init__(self, port, trust):
        super().__init__(context=trust)
        self.port = port
        self.trust = trust

    def https_open(self, request):
        if request.host != f"localhost:{self.port}":
            raise urllib.error.URLError("Unexpected isolated gateway authority.")
        return self.do_open(self.connection, request)

    def connection(self, host, timeout):
        # As in runtime.ready, dial the address actually bound by the test gateway.
        # A fresh Windows localhost connection otherwise waits for ::1 to fail first.
        connection = http.client.HTTPSConnection(host, timeout=timeout, context=self.trust)
        try:
            with socket.create_connection(("127.0.0.1", self.port), timeout=timeout) as sock:
                connection.sock = self.trust.wrap_socket(sock, server_hostname=connection.host)
        except OSError as error:
            raise urllib.error.URLError(error) from error
        return connection


def verification_transport(s):
    trust = ssl.create_default_context(cafile=str(s.ca))
    if s.gateway_bind == "127.0.0.1" and s.origin == f"https://localhost:{s.port}":
        return LocalGateway(s.port, trust)
    return urllib.request.HTTPSHandler(context=trust)


def qualify_local_gateway(s):
    if s.gateway_bind != "127.0.0.1":
        return
    client = Browser(s)
    client.call("workspace", expected=401)
    try:
        client.client.open(f"https://other.invalid:{s.port}/api/v1/workspace", timeout=3)
    except urllib.error.URLError as error:
        require(error.reason == "Unexpected isolated gateway authority.", "Gateway accepted another authority.")
    else:
        raise AssertionError("Gateway accepted another authority.")
    untrusted = LocalGateway(s.port, ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT))
    try:
        untrusted.connection(f"localhost:{s.port}", timeout=3).close()
    except urllib.error.URLError as error:
        require(isinstance(error.reason, ssl.SSLCertVerificationError), "Expected a certificate verification failure.")
        return
    raise AssertionError("The isolated transport accepted an untrusted certificate.")


class Browser:
    def __init__(self, s):
        self.s = s
        self.token = None
        self.lineage = None
        self.client = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
            verification_transport(s),
        )

    def call(self, path, method="GET", data=None, headers=None, expected=200, *,
             price_scale=True, receipt_precision=True, parse_float=None):
        h = {"Accept": "application/json"}
        if method != "GET":
            h["Origin"] = self.s.origin
        if self.token:
            h["X-CSRF-Token"] = self.token
            h["X-Workspace-Id"] = self.lineage
            if price_scale:
                h["X-BrickVault-Price-Scale"] = "1"
                if receipt_precision:
                    h["X-BrickVault-Receipt-Precision"] = "1"
        if data is not None:
            h["Content-Type"] = "application/json"
        req = urllib.request.Request(
            self.s.origin + "/api/v1/" + path,
            data=json.dumps(data).encode() if data is not None else None,
            method=method,
            headers={**h, **(headers or {})},
        )
        try:
            reply = self.client.open(req, timeout=10)
        except urllib.error.HTTPError as err:
            reply = err
        with reply:
            require(
                reply.status == expected
                or (isinstance(expected, tuple) and reply.status in expected),
                f"{method} {path} returned {reply.status}; expected {expected}",
            )
            body = reply.read()
            return (
                json.loads(body, parse_float=parse_float)
                if body and reply.headers.get_content_type() == "application/json"
                else None
            )

    def login(self, password):
        basic = base64.b64encode(("operator:" + password).encode()).decode()
        data = self.call("session", "POST", headers={"Authorization": "Basic " + basic})
        self.token = data["csrfToken"]
        self.lineage = str(uuid.UUID(data["workspaceId"]))
        require(data["actor"] == "operator", "Unexpected sign-in identity.")


def poll(fn, check, secs=20):
    limit = time.monotonic() + secs
    while True:
        value = fn()
        if check(value):
            return value
        if time.monotonic() >= limit:
            raise AssertionError("Timed out waiting for the expected foundation state.")
        time.sleep(0.3)


def expected_failure(action):
    try:
        action()
    except (RuntimeError, ValueError, subprocess.CalledProcessError):
        return
    raise AssertionError("Operation unexpectedly succeeded.")


def new_id():
    return str(uuid.uuid4())


def migration_test(s):
    db = "bv_m2_test_upgrade"
    s.create_db(db)
    s.migrate(db, to=1)
    fixture_id = new_id()
    s.sql(
        f"INSERT INTO brickvault.locations (id,revision,code,name) VALUES ('{fixture_id}',2,'A-17','Before upgrade')",
        db,
        "bv_migrator",
    )
    inspect = f"SELECT id::text, revision, code, name FROM brickvault.locations WHERE id='{fixture_id}'"
    expected = f"{fixture_id}|2|A-17|Before upgrade"
    s.sql("CREATE TABLE brickvault.job_effects(test boolean);", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(
        s.sql(
            "SELECT max(version),to_regclass('brickvault.jobs') IS NULL FROM brickvault.schema_version;",
            db,
        )
        == "1|t",
        "Interrupted upgrade partially committed.",
    )
    require(
        s.sql(inspect, db) == expected,
        "Rolled-back upgrade changed an existing record.",
    )
    s.sql("DROP TABLE brickvault.job_effects;", db, "bv_migrator")
    s.migrate(db, to=2)
    s.grants(db)
    s.sql("CREATE TABLE brickvault.purchases(test boolean);", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(
        s.sql("SELECT max(version) FROM brickvault.schema_version;", db) == "2"
        and s.sql(inspect, db, "bv_api") == expected,
        "Interrupted receiving upgrade changed the supported M2 database.",
    )
    s.sql("DROP TABLE brickvault.purchases;", db, "bv_migrator")
    s.migrate(db, to=3)
    s.sql(
        "CREATE TABLE brickvault.placement_transfers(test boolean);", db, "bv_migrator"
    )
    expected_failure(lambda: s.migrate(db))
    require(
        s.sql("SELECT max(version) FROM brickvault.schema_version;", db) == "3"
        and s.sql("SELECT to_regclass('brickvault.placement_positions') IS NULL;", db)
        == "t"
        and s.sql(inspect, db) == expected,
        "A failed transfer migration partially changed the receiving database.",
    )
    s.sql("DROP TABLE brickvault.placement_transfers;", db, "bv_migrator")
    s.migrate(db, to=4)
    s.sql("CREATE TABLE brickvault.stock_shortage_cases(test boolean);", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(
        s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "4"
        and s.sql("SELECT to_regclass('brickvault.stock_count_observations') IS NULL", db) == "t"
        and s.sql(inspect, db) == expected,
        "An interrupted count upgrade changed the transfer database.",
    )
    s.sql("DROP TABLE brickvault.stock_shortage_cases;", db, "bv_migrator")
    s.migrate(db, to=5)
    s.sql("CREATE TABLE brickvault.stock_build_hold_releases(test boolean);", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(
        s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "5"
        and s.sql("SELECT to_regclass('brickvault.stock_build_holds') IS NULL", db) == "t"
        and s.sql(inspect, db) == expected,
        "An interrupted hold upgrade changed the previous count database.",
    )
    s.sql("DROP TABLE brickvault.stock_build_hold_releases;", db, "bv_migrator")
    s.migrate(db, to=6)
    s.sql("CREATE TABLE brickvault.stock_loss_offer_reductions(test boolean);", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(
        s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "6"
        and s.sql("SELECT to_regclass('brickvault.stock_loss_postings') IS NULL", db) == "t"
        and s.sql(inspect, db) == expected,
        "An interrupted stock loss upgrade changed the previous build-hold database.",
    )
    s.sql("DROP TABLE brickvault.stock_loss_offer_reductions;", db, "bv_migrator")
    s.migrate(db, to=7)
    s.sql("CREATE TABLE brickvault.recount_results(test boolean);", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(
        s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "7"
        and s.sql("SELECT to_regclass('brickvault.recount_previews') IS NULL", db) == "t"
        and s.sql(inspect, db) == expected,
        "An interrupted recount upgrade changed the stock-loss database.",
    )
    s.sql("DROP TABLE brickvault.recount_results;", db, "bv_migrator")
    s.migrate(db, to=8)
    s.sql("CREATE TABLE brickvault.draft_backing_withdrawals(test boolean);", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(
        s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "8"
        and s.sql("""SELECT position('offer-withdrawal' in pg_get_constraintdef(oid)) = 0 FROM pg_constraint
                     WHERE conrelid='brickvault.commands'::regclass AND conname='commands_kind_check'""", db) == "t"
        and s.sql(inspect, db) == expected,
        "An interrupted withdrawal upgrade changed the recount database.",
    )
    s.sql("DROP TABLE brickvault.draft_backing_withdrawals;", db, "bv_migrator")
    s.migrate(db, to=9)
    s.sql("CREATE TABLE brickvault.stock_quarantine_releases(test boolean);", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(
        s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "9"
        and s.sql("SELECT to_regclass('brickvault.stock_quarantines') IS NULL", db) == "t"
        and s.sql(inspect, db) == expected,
        "An interrupted quarantine upgrade changed the draft-withdrawal database.",
    )
    s.sql("DROP TABLE brickvault.stock_quarantine_releases;", db, "bv_migrator")
    s.migrate(db, to=10)
    s.sql("CREATE TABLE brickvault.stock_shortage_closures(test boolean);", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(
        s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "10"
        and s.sql("""SELECT position('shortage-closure' in pg_get_constraintdef(oid)) = 0 FROM pg_constraint
                     WHERE conrelid='brickvault.commands'::regclass AND conname='commands_kind_check'""", db) == "t"
        and s.sql(inspect, db) == expected,
        "An interrupted shortage-closure upgrade changed the previous database.",
    )
    s.sql("DROP TABLE brickvault.stock_shortage_closures;", db, "bv_migrator")
    s.migrate(db, to=11)
    s.sql("CREATE TABLE brickvault.stock_loss_recovery_allocations(test boolean);", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(
        s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "11"
        and s.sql("SELECT to_regclass('brickvault.stock_loss_recoveries') IS NULL", db) == "t"
        and s.sql(inspect, db) == expected,
        "An interrupted recovery upgrade changed the previous database.",
    )
    s.sql("DROP TABLE brickvault.stock_loss_recovery_allocations;", db, "bv_migrator")
    s.migrate(db, to=12)
    s.sql("CREATE TABLE brickvault.stock_part_out_outputs(test boolean);", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(
        s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "12"
        and s.sql("SELECT to_regclass('brickvault.stock_part_outs') IS NULL", db) == "t"
        and s.sql(inspect, db) == expected,
        "An interrupted part-out upgrade changed the previous database.",
    )
    s.sql("DROP TABLE brickvault.stock_part_out_outputs;", db, "bv_migrator")
    s.migrate(db, to=13)
    s.sql("CREATE TABLE brickvault.location_registry_events(test boolean);", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(
        s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "13"
        and s.sql("SELECT to_regclass('brickvault.location_labels') IS NULL", db) == "t"
        and s.sql(inspect, db) == expected,
        "An interrupted location registry upgrade changed the previous database.",
    )
    s.sql("DROP TABLE brickvault.location_registry_events;", db, "bv_migrator")
    s.migrate(db, to=14)
    s.sql("CREATE TABLE brickvault.location_capacity_events(test boolean);", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(
        s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "14"
        and s.sql("SELECT to_regclass('brickvault.location_capacity_fences') IS NULL", db) == "t"
        and s.sql(inspect, db) == expected,
        "An interrupted capacity upgrade changed the previous database.",
    )
    s.sql("DROP TABLE brickvault.location_capacity_events;", db, "bv_migrator")
    s.migrate(db, to=15)
    s.sql("ALTER TABLE brickvault.offers ADD CONSTRAINT offers_currency_check CHECK (true)", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(
        s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "15"
        and s.sql("SELECT count(*) FROM information_schema.columns WHERE table_schema='brickvault' AND table_name='offers' AND column_name='currency'", db) == "0"
        and s.sql(inspect, db) == expected,
        "An interrupted offer currency upgrade changed the previous database.",
    )
    s.sql("ALTER TABLE brickvault.offers DROP CONSTRAINT offers_currency_check", db, "bv_migrator")
    s.migrate(db, to=16)
    s.sql("ALTER TABLE brickvault.draft_backing_withdrawals ADD CONSTRAINT draft_backing_withdrawal_offer_total CHECK (true)", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(
        s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "16"
        and s.sql("SELECT count(*) FROM information_schema.columns WHERE table_schema='brickvault' AND table_name='offer_backing' AND column_name='purchase_revision'", db) == "0"
        and s.sql(inspect, db) == expected,
        "An interrupted pooled offer upgrade changed the previous database.",
    )
    s.sql("ALTER TABLE brickvault.draft_backing_withdrawals DROP CONSTRAINT draft_backing_withdrawal_offer_total", db, "bv_migrator")
    s.migrate(db, to=17)
    s.sql("CREATE TABLE brickvault.purchase_invoice_components(test boolean)", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(
        s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "17"
        and s.sql(inspect, db) == expected,
        "An interrupted invoice upgrade changed the previous database.",
    )
    s.sql("DROP TABLE brickvault.purchase_invoice_components", db, "bv_migrator")
    s.migrate(db, to=18)
    s.sql("CREATE TABLE brickvault.sim_inventory_lots(test boolean)", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(
        s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "18"
        and s.sql("SELECT to_regclass('brickvault.sim_inventory_sweeps') IS NULL", db) == "t"
        and s.sql(inspect, db) == expected,
        "An interrupted observation upgrade changed the previous database.",
    )
    s.sql("DROP TABLE brickvault.sim_inventory_lots", db, "bv_migrator")
    s.migrate(db, to=19)
    s.sql("CREATE TABLE brickvault.sim_order_scan_scopes(test boolean)", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(
        s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "19"
        and s.sql("SELECT to_regclass('brickvault.sim_order_scans') IS NULL", db) == "t"
        and s.sql(inspect, db) == expected,
        "An interrupted order discovery upgrade changed the previous database.",
    )
    s.sql("DROP TABLE brickvault.sim_order_scan_scopes", db, "bv_migrator")
    s.migrate(db, to=20)
    s.sql("CREATE TABLE brickvault.sim_order_revisions(test boolean)", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(
        s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "20"
        and s.sql("SELECT to_regclass('brickvault.sim_order_read_requests') IS NULL", db) == "t"
        and s.sql(inspect, db) == expected,
        "An interrupted order contents upgrade changed the discovery database.",
    )
    s.sql("DROP TABLE brickvault.sim_order_revisions", db, "bv_migrator")
    s.migrate(db, to=21)
    s.sql("CREATE TABLE brickvault.sim_order_lot_resolutions(test boolean)", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(
        s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "21"
        and s.sql("SELECT to_regclass('brickvault.sim_lot_bindings') IS NULL", db) == "t"
        and s.sql(inspect, db) == expected,
        "A failed ownership migration changed the prior order database.",
    )
    s.sql("DROP TABLE brickvault.sim_order_lot_resolutions", db, "bv_migrator")
    s.migrate(db, to=22)
    s.sql("CREATE TABLE brickvault.sim_customer_demand_allocations(test boolean)", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "22"
            and s.sql("SELECT to_regclass('brickvault.sim_customer_demand_events') IS NULL", db) == "t"
            and s.sql(inspect, db) == expected, "A failed demand migration changed the previous schema.")
    s.sql("DROP TABLE brickvault.sim_customer_demand_allocations", db, "bv_migrator")
    s.migrate(db, to=23)
    s.sql("ALTER TABLE brickvault.sim_inventory_lots ADD COLUMN unit_price boolean", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "23"
            and s.sql(inspect, db) == expected, "A failed price observation migration changed the prior database.")
    s.sql("ALTER TABLE brickvault.sim_inventory_lots DROP COLUMN unit_price", db, "bv_migrator")
    s.migrate(db, to=24)
    s.sql("CREATE TABLE brickvault.sim_marketplace_calls(test boolean)", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "24"
            and s.sql("SELECT to_regclass('brickvault.sim_marketplace_policy') IS NULL", db) == "t"
            and s.sql(inspect, db) == expected, "A failed admission migration changed the prior database.")
    s.sql("DROP TABLE brickvault.sim_marketplace_calls", db, "bv_migrator")
    for version in (30, 31, 32):
        s.migrate(db, to=version)
        s.grants(db)
        # Starting with schema 31, signed-in guide reads journal their request and outcome.
        api_append = "true" if version >= 31 else "false"
        require(s.sql(f"""
            SELECT NOT EXISTS (SELECT FROM brickvault.sim_marketplace_calls)
                AND NOT EXISTS (SELECT FROM brickvault.sim_marketplace_call_outcomes)
                AND bool_and(has_table_privilege('bv_worker', ledger, 'INSERT')
                    AND has_table_privilege('bv_api', ledger, 'INSERT') = {api_append}
                    AND has_any_column_privilege('bv_api', ledger, 'INSERT') = {api_append}
                    AND NOT has_any_column_privilege('bv_api', ledger, 'UPDATE')
                    AND NOT has_any_column_privilege('bv_worker', ledger, 'UPDATE')
                    AND NOT has_table_privilege('bv_api', ledger, 'DELETE,TRUNCATE')
                    AND NOT has_table_privilege('bv_worker', ledger, 'DELETE,TRUNCATE'))
            FROM unnest(ARRAY['brickvault.sim_marketplace_calls',
                              'brickvault.sim_marketplace_call_outcomes']) AS ledgers(ledger)
            """, db) == "t", f"Schema {version} changed admission evidence or its append-only permissions.")
    s.sql("CREATE TABLE brickvault.intake_station_events(test boolean)", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "32"
            and s.sql("SELECT to_regclass('brickvault.intake_stations') IS NULL", db) == "t"
            and s.sql(inspect, db) == expected, "An interrupted intake migration changed the preceding database.")
    s.sql("DROP TABLE brickvault.intake_station_events", db, "bv_migrator")
    s.migrate(db, to=33)
    s.sql("CREATE TABLE brickvault.intake_receipt_evidence(test boolean)", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "33"
            and s.sql("SELECT to_regclass('brickvault.intake_unit_weights') IS NULL", db) == "t"
            and s.sql(inspect, db) == expected, "An interrupted receipt-evidence migration changed the preceding database.")
    s.sql("DROP TABLE brickvault.intake_receipt_evidence", db, "bv_migrator")
    s.migrate(db, to=35)
    s.sql("CREATE TABLE brickvault.catalog_visual_images(test boolean)", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "35"
            and s.sql("SELECT to_regclass('brickvault.catalog_visual_colors') IS NULL", db) == "t"
            and s.sql("""SELECT pg_get_constraintdef(oid) NOT LIKE '%catalog-visual-%'
                         FROM pg_constraint WHERE conrelid='brickvault.commands'::regclass
                         AND conname='commands_kind_check'""", db) == "t"
            and s.sql(inspect, db) == expected, "An interrupted catalog visual upgrade changed the prior database.")
    s.sql("DROP TABLE brickvault.catalog_visual_images", db, "bv_migrator")
    s.migrate(db, to=36)
    s.sql("CREATE TABLE brickvault.bin_lock_events(test boolean)", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "36"
            and s.sql("SELECT to_regclass('brickvault.bin_lock_policy_events') IS NULL", db) == "t"
            and s.sql("SELECT to_regclass('brickvault.bin_lock_policy_fence') IS NULL", db) == "t"
            and s.sql(inspect, db) == expected, "An interrupted bin lock upgrade changed the prior database.")
    s.sql("DROP TABLE brickvault.bin_lock_events", db, "bv_migrator")
    s.migrate(db, to=37)
    s.sql("ALTER TABLE brickvault.offers ADD COLUMN buyer_description text", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "37"
            and s.sql("""SELECT NOT EXISTS (SELECT FROM pg_attribute WHERE attrelid='brickvault.deliveries'::regclass
                        AND attname IN ('figure_grade','buyer_note','private_note') AND NOT attisdropped)""", db) == "t"
            and s.sql(inspect, db) == expected, "Interrupted stock notes upgrade changed the prior database.")
    s.sql("ALTER TABLE brickvault.offers DROP COLUMN buyer_description", db, "bv_migrator")
    s.migrate(db, to=38)
    s.sql("CREATE TABLE brickvault.figure_inputs(test boolean)", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "38"
            and s.sql("SELECT to_regclass('brickvault.figure_bags') IS NULL", db) == "t"
            and s.sql(inspect, db) == expected, "Interrupted figure repair upgrade changed the prior database.")
    s.sql("DROP TABLE brickvault.figure_inputs", db, "bv_migrator")
    s.migrate(db, to=39)
    s.sql("CREATE TABLE brickvault.opening_seals(test boolean)", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "39"
            and s.sql("SELECT to_regclass('brickvault.opening_runs') IS NULL", db) == "t"
            and s.sql(inspect, db) == expected, "Interrupted opening ledger upgrade changed the prior database.")
    s.sql("DROP TABLE brickvault.opening_seals", db, "bv_migrator")
    s.migrate(db, to=40)
    s.sql("CREATE FUNCTION brickvault.item_cost_extra_digits(text) RETURNS integer LANGUAGE sql AS 'SELECT 0'", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "40"
            and s.sql("""SELECT to_regclass('brickvault.financial_receipt_basis') IS NOT NULL
                   AND atttypid='integer'::regtype FROM pg_attribute
                   WHERE attrelid='brickvault.deliveries'::regclass AND attname='item_cost_minor'""", db) == "t"
            and s.sql(inspect, db) == expected, "Interrupted unit cost upgrade changed the prior database.")
    s.sql("DROP FUNCTION brickvault.item_cost_extra_digits(text)", db, "bv_migrator")
    s.migrate(db, to=41)
    s.sql("CREATE TABLE brickvault.opening_cost_balances(test boolean)", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "41"
            and s.sql("SELECT to_regclass('brickvault.opening_cost_declarations') IS NULL", db) == "t"
            and s.sql("SELECT to_regclass('brickvault.opening_cost_layers') IS NULL", db) == "t"
            and s.sql(inspect, db) == expected, "Interrupted opening cost upgrade changed the prior database.")
    s.sql("DROP TABLE brickvault.opening_cost_balances", db, "bv_migrator")
    s.migrate(db, to=42)
    # Reproduce the default function permissions after a --no-acl restore.
    opening_access = """
        SELECT count(*) FROM unnest(ARRAY['bv_api','bv_worker']::name[]) AS apps(app)
        CROSS JOIN unnest(ARRAY['brickvault.protect_opening()', 'brickvault.validate_opening()',
                                'brickvault.opening_cost_object(jsonb)', 'brickvault.validate_opening_cost()']) AS f(fn)
        WHERE has_function_privilege(app, fn, 'EXECUTE')
    """
    require(s.sql(opening_access, db) == "0", "Migration exposed an opening function to an application role.")
    s.sql("""
        GRANT EXECUTE ON FUNCTION brickvault.protect_opening(), brickvault.validate_opening(),
            brickvault.opening_cost_object(jsonb), brickvault.validate_opening_cost() TO PUBLIC
    """, db, "bv_migrator")
    require(s.sql(opening_access, db) == "8", "Opening function permissions did not match the restore fixture.")
    s.grants(db)
    require(s.sql(opening_access, db) == "0", "A restored opening function remains executable by an application role.")
    require(s.sql("""
        SELECT bool_and(NOT has_table_privilege(app, relation,
                            'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN')
                    AND NOT has_any_column_privilege(app, relation, 'SELECT,INSERT,UPDATE,REFERENCES'))
        FROM unnest(ARRAY['bv_api','bv_worker']::name[]) AS apps(app)
        CROSS JOIN unnest(ARRAY['brickvault.opening_cost_declarations','brickvault.opening_cost_layers',
                                'brickvault.opening_cost_balances']) AS ledger(relation)
    """, db) == "t", "An application role has access to the opening cost ledger.")
    s.sql("CREATE TABLE brickvault.opening_position_custody(test boolean)", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "42"
            and s.sql("SELECT to_regclass('brickvault.opening_claim_assignments') IS NULL", db) == "t"
            and s.sql("SELECT count(*) FROM brickvault.opening_cost_balances", db) == "0"
            and s.sql(inspect, db) == expected, "Interrupted opening custody upgrade changed the prior database.")
    s.sql("DROP TABLE brickvault.opening_position_custody", db, "bv_migrator")
    s.migrate(db, to=43)
    custody_access = """
        SELECT count(*) FROM unnest(ARRAY['bv_api','bv_worker']::name[]) AS apps(app)
        CROSS JOIN unnest(ARRAY['brickvault.opening_claim_assignments',
                                'brickvault.opening_position_custody']) AS ledger(relation)
        WHERE has_table_privilege(app, relation, 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN')
           OR has_any_column_privilege(app, relation, 'SELECT,INSERT,UPDATE,REFERENCES')
    """
    require(s.sql(custody_access, db) == "0", "Migration exposed opening custody to an application role.")
    s.sql("""
        GRANT SELECT ON brickvault.opening_claim_assignments, brickvault.opening_position_custody
            TO PUBLIC, bv_api, bv_worker
    """, db, "bv_migrator")
    require(s.sql(custody_access, db) == "4", "Opening custody grant fixture did not expose both views.")
    s.grants(db)
    require(s.sql(custody_access, db) == "0", "An application role still has access to opening custody.")
    # Fail at the last view. The source view, helper and trigger replacement
    # must roll back together, preserving the existing receipt calculation.
    trigger_definition = "SELECT pg_get_functiondef('brickvault.fulfillment_cost_slots()'::regprocedure)"
    original_trigger = s.sql(trigger_definition, db)
    s.sql("CREATE TABLE brickvault.opening_fulfillment_basis(test boolean)", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "43"
            and s.sql("SELECT to_regclass('brickvault.opening_fulfillment_sources') IS NULL", db) == "t"
            and s.sql("""SELECT to_regprocedure(
                'brickvault.fulfillment_basis_slice(uuid,uuid,uuid,int4multirange,integer)') IS NULL""", db) == "t"
            and s.sql(trigger_definition, db) == original_trigger
            and s.sql(inspect, db) == expected, "Interrupted fulfillment basis upgrade changed the prior database.")
    s.sql("DROP TABLE brickvault.opening_fulfillment_basis", db, "bv_migrator")
    s.migrate(db, to=44)
    require(s.sql(trigger_definition, db) != original_trigger, "Fulfillment cost trigger was not upgraded.")
    basis_access = """
        WITH apps AS (SELECT unnest(ARRAY['bv_api','bv_worker']::name[]) AS app)
        SELECT count(*) FROM apps
        CROSS JOIN unnest(ARRAY['brickvault.opening_fulfillment_sources',
                                'brickvault.opening_fulfillment_basis']) AS ledger(relation)
        WHERE has_table_privilege(app, relation, 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN')
           OR has_any_column_privilege(app, relation, 'SELECT,INSERT,UPDATE,REFERENCES')
        UNION ALL
        SELECT count(*) FROM apps
        CROSS JOIN unnest(ARRAY['brickvault.fulfillment_cost_slots()',
                                'brickvault.fulfillment_basis_slice(uuid,uuid,uuid,int4multirange,integer)']) AS f(fn)
        WHERE has_function_privilege(app, fn, 'EXECUTE')
    """
    require(s.sql(basis_access, db).splitlines() == ["0", "0"], "Migration exposed fulfillment basis objects.")
    s.sql("""
        GRANT SELECT ON brickvault.opening_fulfillment_sources, brickvault.opening_fulfillment_basis
            TO PUBLIC, bv_api, bv_worker;
        GRANT EXECUTE ON FUNCTION brickvault.fulfillment_cost_slots(),
            brickvault.fulfillment_basis_slice(uuid,uuid,uuid,int4multirange,integer) TO PUBLIC, bv_api, bv_worker
    """, db, "bv_migrator")
    require(s.sql(basis_access, db).splitlines() == ["4", "4"], "Fulfillment basis grant fixture is incomplete.")
    s.grants(db)
    require(s.sql(basis_access, db).splitlines() == ["0", "0"], "Restored fulfillment basis access is too broad.")
    location_stock = "SELECT pg_get_functiondef('brickvault.location_physical_stock(uuid)'::regprocedure)"
    prior_stock = s.sql(location_stock, db)
    s.sql("CREATE TABLE brickvault.physical_stock_positions(test boolean)", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "44"
            and s.sql("""SELECT to_regclass('brickvault.opening_stock_admissions') IS NULL
                            AND to_regclass('brickvault.opening_stock_candidates') IS NULL
                            AND to_regprocedure('brickvault.guard_opening_stock()') IS NULL""", db) == "t"
            and s.sql(location_stock, db) == prior_stock and s.sql(inspect, db) == expected,
            "Interrupted opening stock upgrade changed the prior database.")
    s.sql("DROP TABLE brickvault.physical_stock_positions", db, "bv_migrator")
    s.migrate(db, to=45)
    require(s.sql(location_stock, db) != prior_stock
            and s.sql("SELECT count(*) FROM brickvault.opening_stock_admissions", db) == "0",
            "Opening stock upgrade did not preserve the empty admission ledger.")
    stock_access = """
        WITH apps AS (SELECT unnest(ARRAY['bv_api','bv_worker']::name[]) AS app)
        SELECT (
            SELECT count(*) FROM apps
            CROSS JOIN unnest(ARRAY['brickvault.opening_stock_admissions',
                                    'brickvault.opening_stock_candidates']) AS ledger(relation)
            WHERE has_table_privilege(app, relation, 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN')
               OR has_any_column_privilege(app, relation, 'SELECT,INSERT,UPDATE,REFERENCES')
        ), (
            SELECT count(*) FROM apps WHERE has_function_privilege(app, 'brickvault.guard_opening_stock()', 'EXECUTE')
        ), (
            SELECT count(*) FROM apps WHERE
                has_table_privilege(app, 'brickvault.physical_stock_positions',
                                    'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN')
                OR has_any_column_privilege(app, 'brickvault.physical_stock_positions', 'INSERT,UPDATE,REFERENCES')
                OR (app='bv_worker' AND (
                    has_any_column_privilege(app, 'brickvault.physical_stock_positions', 'SELECT')
                    OR has_function_privilege(app, 'brickvault.location_physical_stock(uuid)', 'EXECUTE')))
        )
    """
    require(s.sql(stock_access, db) == "0|0|0", "Migration exposed opening stock data.")
    s.sql("""
        GRANT SELECT ON brickvault.opening_stock_admissions, brickvault.opening_stock_candidates
            TO PUBLIC, bv_api, bv_worker;
        GRANT SELECT, UPDATE ON brickvault.physical_stock_positions TO PUBLIC, bv_api, bv_worker;
        GRANT EXECUTE ON FUNCTION brickvault.guard_opening_stock(), brickvault.location_physical_stock(uuid)
            TO PUBLIC, bv_api, bv_worker
    """, db, "bv_migrator")
    require(s.sql(stock_access, db) == "4|2|2", "Opening stock grant fixture is incomplete.")
    s.grants(db)
    require(s.sql(stock_access, db) == "0|0|0"
            and s.sql("""SELECT has_table_privilege('bv_api','brickvault.physical_stock_positions','SELECT')
                            AND has_function_privilege('bv_api','brickvault.location_physical_stock(uuid)','EXECUTE')""",
                      db) == "t", "Restored opening stock access differs from the API read contract.")
    # A collision on the last view must leave the previous stock calculation intact.
    positions = "SELECT pg_get_viewdef('brickvault.physical_stock_positions'::regclass)"
    prior_positions = s.sql(positions, db)
    post_pick = "brickvault.post_opening_pick(uuid,uuid,uuid,uuid,uuid,uuid,integer,integer,text,text,text,text,integer,uuid,text,integer)"
    s.sql("CREATE TABLE brickvault.opening_pick_history(test boolean)", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "45"
            and s.sql(f"""SELECT to_regclass('brickvault.opening_pick_events') IS NULL
                            AND to_regclass('brickvault.opening_pick_sources') IS NULL
                            AND to_regclass('brickvault.opening_pick_balances') IS NULL
                            AND to_regclass('brickvault.opening_stock_scopes') IS NULL
                            AND to_regprocedure('brickvault.guard_opening_pick()') IS NULL
                            AND to_regprocedure('brickvault.require_opening_pick_receipt()') IS NULL
                            AND to_regprocedure('brickvault.guard_opening_binding()') IS NULL
                            AND to_regprocedure('{post_pick}') IS NULL""", db) == "t"
            and s.sql(positions, db) == prior_positions and s.sql(inspect, db) == expected,
            "Interrupted opening pick upgrade changed the prior database.")
    s.sql("DROP TABLE brickvault.opening_pick_history", db, "bv_migrator")
    s.migrate(db, to=46)
    require(s.sql(positions, db) != prior_positions
            and s.sql("SELECT count(*) FROM brickvault.opening_pick_events", db) == "0",
            "Opening pick upgrade did not replace stock positions with an empty event history.")
    pick_access = f"""
        WITH apps AS (SELECT unnest(ARRAY['bv_api','bv_worker']::name[]) AS app),
        views AS (SELECT unnest(ARRAY['brickvault.opening_pick_sources','brickvault.opening_pick_balances',
                                     'brickvault.opening_stock_scopes','brickvault.opening_pick_history',
                                     'brickvault.physical_stock_positions']) AS relation)
        SELECT (
            SELECT count(*) FROM apps
            WHERE has_table_privilege(app, 'brickvault.opening_pick_events',
                                      'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN')
               OR has_any_column_privilege(app, 'brickvault.opening_pick_events', 'SELECT,INSERT,UPDATE,REFERENCES')
        ), (
            SELECT count(*) FROM apps
            CROSS JOIN unnest(ARRAY['brickvault.guard_opening_pick()', 'brickvault.require_opening_pick_receipt()',
                                    'brickvault.guard_opening_binding()', 'brickvault.guard_receipt_pick_tote()']) AS guards(fn)
            WHERE has_function_privilege(app, fn, 'EXECUTE')
        ), (
            SELECT count(*) FROM apps CROSS JOIN views
            WHERE has_table_privilege(app, relation, 'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN')
               OR has_any_column_privilege(app, relation, 'INSERT,UPDATE,REFERENCES')
               OR (app='bv_worker' AND has_any_column_privilege(app, relation, 'SELECT'))
        ), (has_function_privilege('bv_worker','{post_pick}','EXECUTE') OR
            has_function_privilege('bv_worker','brickvault.pick_tote_conflict(bigint,text,boolean)','EXECUTE')),
           (SELECT bool_and(has_table_privilege('bv_api',relation,'SELECT')) FROM views),
           (has_function_privilege('bv_api','{post_pick}','EXECUTE') AND
            has_function_privilege('bv_api','brickvault.pick_tote_conflict(bigint,text,boolean)','EXECUTE'))
    """
    require(s.sql(pick_access, db).split("|")[:4] == ["0", "0", "0", "f"],
            "Opening pick migration exposed raw events, write access or guards.")
    s.sql(f"""
        GRANT SELECT ON brickvault.opening_pick_events TO PUBLIC, bv_api, bv_worker;
        GRANT SELECT, UPDATE ON brickvault.opening_pick_sources, brickvault.opening_pick_balances,
            brickvault.opening_stock_scopes, brickvault.opening_pick_history, brickvault.physical_stock_positions
            TO PUBLIC, bv_api, bv_worker;
        GRANT EXECUTE ON FUNCTION brickvault.guard_opening_pick(), brickvault.require_opening_pick_receipt(),
            brickvault.guard_opening_binding(), brickvault.guard_receipt_pick_tote(),
            brickvault.pick_tote_conflict(bigint,text,boolean), {post_pick} TO PUBLIC, bv_api, bv_worker
    """, db, "bv_migrator")
    require(s.sql(pick_access, db) == "2|8|10|t|t|t", "Opening pick grant fixture is incomplete.")
    s.grants(db)
    require(s.sql(pick_access, db) == "0|0|0|f|t|t" and s.sql(stock_access, db) == "0|0|0",
            "Restored opening pick access differs from the API contract.")

    post_pack = "brickvault.post_opening_pack(uuid,uuid,uuid,uuid,uuid,uuid,integer,integer,text,bigint,text,text,integer,text,integer,uuid,uuid,uuid,text)"
    outside = "SELECT pg_get_viewdef('brickvault.opening_pick_balances'::regclass)"
    previous = s.sql(outside, db)
    s.sql("CREATE TABLE brickvault.opening_pack_sources(test boolean)", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "46"
            and s.sql(outside, db) == previous
            and s.sql("""SELECT to_regclass('brickvault.opening_parcel_balances') IS NULL
                    AND NOT EXISTS(SELECT FROM pg_attribute
                        WHERE attrelid='brickvault.opening_pick_events'::regclass AND attname='parcel_id')""", db) == "t",
            "Interrupted parcel upgrade changed pick custody.")
    s.sql("DROP TABLE brickvault.opening_pack_sources", db, "bv_migrator")
    s.migrate(db, to=47)
    require(previous != s.sql(outside, db), "Packing did not separate bin returns from parcel movements.")
    pack_access = f"""
        SELECT has_function_privilege('bv_worker','{post_pack}','EXECUTE'),
               has_function_privilege('bv_api','{post_pack}','EXECUTE'),
               has_table_privilege('bv_api','brickvault.opening_pack_sources','SELECT'),
               has_table_privilege('bv_worker','brickvault.opening_pack_sources','SELECT'),
               (SELECT count(*) FROM unnest(ARRAY['bv_worker','bv_api']::name[]) a
                WHERE has_function_privilege(a,'brickvault.guard_receipt_parcel_label()','EXECUTE')
                   OR has_table_privilege(a,'brickvault.opening_loose_balances','SELECT')
                   OR has_table_privilege(a,'brickvault.opening_parcel_balances','SELECT')
                   OR has_table_privilege(a,'brickvault.opening_pack_sources','INSERT,UPDATE,DELETE'))
    """
    require(s.sql(pack_access, db) == "f|f|f|f|0", "Opening parcel upgrade exposed restricted access.")
    s.sql(f"""GRANT ALL ON brickvault.opening_pack_sources, brickvault.opening_loose_balances,
              brickvault.opening_parcel_balances TO PUBLIC, bv_api, bv_worker;
              GRANT EXECUTE ON FUNCTION brickvault.guard_receipt_parcel_label(), {post_pack} TO PUBLIC""",
          db, "bv_migrator")
    require(s.sql(pack_access, db) == "t|t|t|t|2", "Parcel grant fixture is incomplete.")
    s.grants(db)
    require(s.sql(pack_access, db) == "f|t|t|f|0" and s.sql(pick_access, db) == "0|0|0|f|t|t",
            "Restored parcel access differs from the API contract.")

    s.sql("CREATE TABLE brickvault.opening_shipping_lines(test boolean)", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "47"
            and s.sql("""SELECT count(*) FROM pg_constraint
                      WHERE confrelid='brickvault.fulfillment_parcels'::regclass AND conname IN
                      ('fulfillment_postage_parcel_id_fkey','fulfillment_shipping_documents_parcel_id_fkey')""", db) == "2",
            "Interrupted shipping upgrade changed parcel references.")
    s.sql("DROP TABLE brickvault.opening_shipping_lines", db, "bv_migrator")
    s.migrate(db, to=48)
    shipping_access = """
        SELECT count(*) FILTER (WHERE has_table_privilege('bv_api',v,'SELECT')),
               count(*) FILTER (WHERE has_table_privilege('bv_worker',v,'SELECT')
                   OR has_table_privilege('bv_api',v,'INSERT,UPDATE,DELETE')
                   OR has_function_privilege('bv_api','brickvault.guard_shipping_origin()','EXECUTE')
                   OR has_function_privilege('bv_worker','brickvault.guard_shipping_origin()','EXECUTE'))
        FROM unnest(ARRAY['brickvault.opening_shipping_orders','brickvault.opening_shipping_parcels',
                          'brickvault.opening_shipping_lines']) v
    """
    require(s.sql(shipping_access, db) == "0|0", "Shipping upgrade exposed restricted access.")
    s.sql("""GRANT ALL ON brickvault.opening_shipping_orders, brickvault.opening_shipping_lines,
             brickvault.opening_shipping_parcels TO PUBLIC, bv_api, bv_worker;
             GRANT EXECUTE ON FUNCTION brickvault.guard_shipping_origin() TO PUBLIC, bv_api, bv_worker""", db, "bv_migrator")
    require(s.sql(shipping_access, db) == "3|3", "Shipping grant fixture is incomplete.")
    s.grants(db)
    require(s.sql(shipping_access, db) == "3|0", "Restored opening shipping access differs from the API contract.")

    s.sql("CREATE TABLE brickvault.opening_parcel_details(test boolean)", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(s.sql("""SELECT max(version), to_regclass('brickvault.opening_handoffs') IS NULL
                     FROM brickvault.schema_version""", db) == "48|t", "Interrupted handoff left a partial upgrade.")
    s.sql("DROP TABLE brickvault.opening_parcel_details", db, "bv_migrator")
    s.migrate(db, to=49)
    handoff = "brickvault.post_opening_handoff(uuid,uuid,bigint,integer,integer,integer,uuid,uuid,uuid,text,text,text,integer,text,boolean)"
    handoff_access = f"""
        SELECT count(*) FILTER (WHERE has_table_privilege('bv_api',v,'SELECT')),
               count(*) FILTER (WHERE has_table_privilege('bv_worker',v,'SELECT')
                   OR has_table_privilege('bv_api',v,'INSERT,UPDATE,DELETE')
                   OR has_function_privilege('bv_worker','{handoff}','EXECUTE')
                   OR has_function_privilege('bv_api','brickvault.protect_opening_handoff()','EXECUTE')
                   OR has_function_privilege('bv_api','brickvault.require_opening_handoff_receipt()','EXECUTE')),
               has_function_privilege('bv_api','{handoff}','EXECUTE')
        FROM unnest(ARRAY['brickvault.opening_handoffs','brickvault.opening_custody_versions',
                          'brickvault.opening_net_packs','brickvault.opening_handoff_lines',
                          'brickvault.opening_current_stock','brickvault.opening_parcel_details']) v
    """
    require(s.sql(handoff_access, db) == "0|0|f", "Handoff upgrade exposed restricted access.")
    s.sql(f"""GRANT ALL ON brickvault.opening_handoffs, brickvault.opening_custody_versions,
                      brickvault.opening_net_packs, brickvault.opening_handoff_lines,
                      brickvault.opening_current_stock, brickvault.opening_parcel_details TO PUBLIC, bv_api, bv_worker;
              GRANT EXECUTE ON FUNCTION {handoff} TO PUBLIC, bv_api, bv_worker""", db, "bv_migrator")
    require(s.sql(handoff_access, db) == "6|6|t", "Handoff grant fixture is incomplete.")
    s.grants(db)
    require(s.sql(handoff_access, db) == "2|0|t", "Restored opening handoff access differs from the API contract.")

    s.sql("CREATE TABLE brickvault.opening_dispatch_status(test boolean)", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(s.sql("""SELECT max(version),to_regclass('brickvault.dispatch_shipped_lines') IS NULL
                     FROM brickvault.schema_version""", db) == "49|t" and
            s.sql("""SELECT count(*) FROM pg_constraint WHERE conrelid='brickvault.fulfillment_handoff_shipping'::regclass
                     AND conname IN ('fulfillment_handoff_shipping_handoff_id_fkey',
                                     'fulfillment_handoff_shipping_parcel_id_fkey')""", db) == "2",
            "Interrupted dispatch upgrade changed handoff references.")
    s.sql("DROP TABLE brickvault.opening_dispatch_status", db, "bv_migrator")
    s.migrate(db, to=50)
    dispatch_access = """
        SELECT count(*) FILTER (WHERE has_table_privilege('bv_api',v,'SELECT')),
               count(*) FILTER (WHERE has_table_privilege('bv_worker',v,'SELECT')
                   OR has_table_privilege('bv_api',v,'INSERT,UPDATE,DELETE')
                   OR has_function_privilege('bv_worker','brickvault.enqueue_shipment(uuid,bigint)','EXECUTE')
                   OR has_function_privilege('bv_api','brickvault.enqueue_shipment(uuid,bigint)','EXECUTE')
                   OR has_function_privilege('bv_api','brickvault.record_opening_dispatch()','EXECUTE')
                   OR has_function_privilege('bv_worker','brickvault.record_opening_dispatch()','EXECUTE'))
        FROM unnest(ARRAY['brickvault.opening_dispatch_status','brickvault.dispatch_handoff_sequence',
                          'brickvault.dispatch_shipped_lines']) v
    """
    require(s.sql(dispatch_access, db) == "0|0", "Dispatch upgrade exposed restricted access.")
    s.sql("""GRANT ALL ON brickvault.opening_dispatch_status, brickvault.dispatch_handoff_sequence,
             brickvault.dispatch_shipped_lines TO PUBLIC, bv_api, bv_worker;
             GRANT EXECUTE ON FUNCTION brickvault.enqueue_shipment(uuid,bigint),
                 brickvault.record_opening_dispatch() TO PUBLIC, bv_api, bv_worker""", db, "bv_migrator")
    require(s.sql(dispatch_access, db) == "3|3", "Dispatch grant fixture is incomplete.")
    s.grants(db)
    require(s.sql(dispatch_access, db) == "1|0", "Restored opening dispatch access differs from the API contract.")

    s.sql("CREATE TABLE brickvault.financial_order_custody(test boolean)", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(s.sql("""SELECT max(version),to_regclass('brickvault.financial_order_handoffs') IS NULL
                     FROM brickvault.schema_version""", db) == "50|t", "Interrupted order financials left partial views.")
    s.sql("DROP TABLE brickvault.financial_order_custody", db, "bv_migrator")
    s.migrate(db, to=51)
    money_access = """
        SELECT count(*) FILTER (WHERE has_table_privilege('bv_api',v,'SELECT')),
               count(*) FILTER (WHERE has_table_privilege('bv_worker',v,'SELECT,INSERT,UPDATE,DELETE')
                   OR has_table_privilege('bv_api',v,'INSERT,UPDATE,DELETE'))
        FROM unnest(ARRAY['brickvault.financial_order_handoffs','brickvault.financial_order_custody']) v
    """
    require(s.sql(money_access, db) == "0|0", "Financial upgrade exposed restricted access.")
    s.sql("""GRANT ALL ON brickvault.financial_order_handoffs, brickvault.financial_order_custody
             TO PUBLIC, bv_api, bv_worker""", db, "bv_migrator")
    require(s.sql(money_access, db) == "2|2", "Financial grant fixture is incomplete.")
    s.grants(db)
    require(s.sql(money_access, db) == "2|0", "Restored order financials access differs from the API contract.")

    s.sql("CREATE TABLE brickvault.financial_opening_controls(test boolean)", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(s.sql("""SELECT max(version),to_regclass('brickvault.financial_opening_inventory') IS NULL
                     FROM brickvault.schema_version""", db) == "51|t", "Interrupted valuation left partial views.")
    s.sql("DROP TABLE brickvault.financial_opening_controls", db, "bv_migrator")
    s.migrate(db, to=52)
    valuation_access = """
        SELECT count(*) FILTER (WHERE has_table_privilege('bv_api',v,'SELECT')),
               count(*) FILTER (WHERE has_table_privilege('bv_worker',v,'SELECT,INSERT,UPDATE,DELETE')
                   OR has_table_privilege('bv_api',v,'INSERT,UPDATE,DELETE'))
        FROM unnest(ARRAY['brickvault.financial_opening_inventory','brickvault.financial_opening_controls']) v
    """
    require(s.sql(valuation_access, db) == "0|0", "Opening valuation exposed restricted access.")
    s.sql("""GRANT ALL ON brickvault.financial_opening_inventory, brickvault.financial_opening_controls
             TO PUBLIC, bv_api, bv_worker""", db, "bv_migrator")
    require(s.sql(valuation_access, db) == "2|2", "Opening valuation grant fixture is incomplete.")
    s.grants(db)
    require(s.sql(valuation_access, db) == "2|0", "Opening valuation must be API read-only.")

    # An incompatible output name interrupts the second view replacement.
    # The first replacement must roll back, including its original access.
    scope = "SELECT pg_get_viewdef('brickvault.opening_stock_scopes'::regclass)"
    old_scope = s.sql(scope, db)
    s.sql("ALTER VIEW brickvault.opening_pick_sources RENAME COLUMN ready TO conflicting_name", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(s.sql("SELECT max(version) FROM brickvault.schema_version", db) == "52" and
            s.sql(scope, db) == old_scope, "Interrupted queue upgrade changed the opening scope.")
    s.sql("ALTER VIEW brickvault.opening_pick_sources RENAME COLUMN conflicting_name TO ready", db, "bv_migrator")
    s.migrate(db, to=53)
    require(s.sql(scope, db) != old_scope, "Opening scope was not upgraded.")
    require(s.sql("""SELECT bool_and(has_table_privilege('bv_api',v,'SELECT') AND
                      NOT has_table_privilege('bv_api',v,'INSERT,UPDATE,DELETE') AND
                      NOT has_table_privilege('bv_worker',v,'SELECT,INSERT,UPDATE,DELETE'))
                     FROM unnest(ARRAY['brickvault.opening_stock_scopes','brickvault.opening_pick_sources']) v""",
                  db) == "t", "Opening queue replacement changed view access.")
    opening_count_upgrade(s, db)
    opening_recount_upgrade(s, db)
    opening_demand_upgrade(s, db)
    opening_reservation_upgrade(s, db)
    require(
        s.sql(inspect, db, "bv_api") == expected,
        "Retried upgrade lost the original record.",
    )
    s.sql(
        "UPDATE brickvault.schema_version SET checksum='incorrect' WHERE version=2",
        db,
        "bv_migrator",
    )
    expected_failure(lambda: s.migrate(db))
    require(
        s.sql("SELECT count(*) FROM brickvault.schema_version", db) == str(CURRENT_SCHEMA),
        "Version ledger changed unexpectedly.",
    )
    print(
        f"Migrations through v{CURRENT_SCHEMA}, interrupted upgrade rollback, checksum rejection: passed.",
        flush=True,
    )


def opening_count_upgrade(s, db):
    post = ("brickvault.post_opening_count(uuid,uuid,uuid,uuid,uuid,integer,integer,integer,integer,"
            "text,text,integer,text,uuid,uuid)")
    kinds = """SELECT pg_get_constraintdef(oid) FROM pg_constraint
               WHERE conrelid='brickvault.commands'::regclass AND conname='commands_kind_check'"""
    prior_kinds = s.sql(kinds, db)
    # Collide at the final function, after the journal, receipt and pick triggers.
    s.sql(f"CREATE FUNCTION {post} RETURNS integer LANGUAGE sql AS 'SELECT 0'", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(s.sql("""SELECT max(version),to_regclass('brickvault.opening_count_events') IS NULL
                         AND to_regclass('brickvault.opening_count_history') IS NULL
                         AND to_regclass('brickvault.opening_count_state') IS NULL
                         AND to_regclass('brickvault.opening_count_shortages') IS NULL
                         AND to_regprocedure('brickvault.guard_opening_count()') IS NULL
                         AND to_regprocedure('brickvault.guard_opening_count_pick()') IS NULL
                         AND to_regprocedure('brickvault.require_opening_count_receipt()') IS NULL
                         AND NOT EXISTS (SELECT FROM pg_trigger
                             WHERE tgrelid IN ('brickvault.commands'::regclass,'brickvault.opening_pick_events'::regclass)
                               AND tgname IN ('guard_opening_count_command','opening_count_event','guard_opening_count_pick'))
                     FROM brickvault.schema_version""", db) == "53|t" and s.sql(kinds, db) == prior_kinds,
            "Interrupted opening count upgrade left partial objects or changed the command journal.")
    s.sql(f"DROP FUNCTION {post}", db, "bv_migrator")
    s.migrate(db, to=54)
    require(s.sql(f"""SELECT max(version),(SELECT count(*) FROM brickvault.opening_count_events),
                        (SELECT prosecdef AND 'search_path=pg_catalog'=ANY(proconfig)
                         FROM pg_proc WHERE oid='{post}'::regprocedure)
                      FROM brickvault.schema_version""", db) == "54|0|t",
            "Opening count retry must create an empty journal and restricted writer.")
    access = f"""
        WITH apps AS (SELECT unnest(ARRAY['bv_api','bv_worker']::name[]) AS app),
        views AS (SELECT unnest(ARRAY['brickvault.opening_count_history','brickvault.opening_count_state',
                                     'brickvault.opening_count_shortages']) AS relation)
        SELECT (
            SELECT count(*) FROM apps
            WHERE has_table_privilege(app,'brickvault.opening_count_events',
                                      'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN')
               OR has_any_column_privilege(app,'brickvault.opening_count_events','SELECT,INSERT,UPDATE,REFERENCES')
        ), (
            SELECT count(*) FROM apps CROSS JOIN views
            WHERE has_table_privilege(app,relation,'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN')
               OR has_any_column_privilege(app,relation,'INSERT,UPDATE,REFERENCES')
               OR (app='bv_worker' AND has_any_column_privilege(app,relation,'SELECT'))
        ), (
            SELECT count(*) FROM apps CROSS JOIN unnest(ARRAY[
                'brickvault.guard_opening_count()','brickvault.guard_opening_count_pick()',
                'brickvault.require_opening_count_receipt()']) AS guards(fn)
            WHERE has_function_privilege(app,fn,'EXECUTE')
        ), has_function_privilege('bv_worker','{post}','EXECUTE'),
           (SELECT count(*) FROM views WHERE has_table_privilege('bv_api',relation,'SELECT')),
           has_function_privilege('bv_api','{post}','EXECUTE')
    """
    require(s.sql(access, db) == "0|0|0|f|0|f", "Opening counts exposed privileges before grants.")
    s.sql(f"""
        GRANT ALL ON brickvault.opening_count_events, brickvault.opening_count_history,
            brickvault.opening_count_state, brickvault.opening_count_shortages TO PUBLIC, bv_api, bv_worker;
        GRANT EXECUTE ON FUNCTION brickvault.guard_opening_count(), brickvault.guard_opening_count_pick(),
            brickvault.require_opening_count_receipt(), {post} TO PUBLIC, bv_api, bv_worker
    """, db, "bv_migrator")
    require(s.sql(access, db) == "2|6|6|t|3|t", "Opening count grant fixture is incomplete.")
    s.grants(db)
    require(s.sql(access, db) == "0|0|0|f|3|t", "Restored count privileges differ from the API contract.")


def opening_recount_upgrade(s, db):
    before = s.sql("SELECT pg_get_viewdef('brickvault.recount_task_states'::regclass)", db)
    # An incompatible resolution table must leave the original queue intact.
    s.sql("CREATE TABLE brickvault.opening_recount_resolutions(conflict boolean)", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(s.sql("""SELECT max(version),to_regclass('brickvault.opening_recount_targets') IS NULL
                     FROM brickvault.schema_version""", db) == "54|t" and
            s.sql("SELECT pg_get_viewdef('brickvault.recount_task_states'::regclass)", db) == before,
            "Interrupted opening recount upgrade changed the earlier queue.")
    s.sql("DROP TABLE brickvault.opening_recount_resolutions", db, "bv_migrator")
    s.migrate(db, to=55)
    s.grants(db)
    require(s.sql("""SELECT max(version),
                        (SELECT count(*) FROM brickvault.opening_recount_targets),
                        (SELECT count(*) FROM brickvault.opening_recount_resolutions)
                     FROM brickvault.schema_version""", db) == "55|0|0",
            "Opening recount upgrade should not manufacture any tasks.")
    require(s.sql("""SELECT has_table_privilege('bv_api','brickvault.opening_recount_targets','SELECT')
                        AND has_table_privilege('bv_api','brickvault.opening_recount_targets','INSERT')
                        AND NOT has_table_privilege('bv_api','brickvault.opening_recount_targets','UPDATE,DELETE,TRUNCATE')
                        AND NOT has_table_privilege('bv_worker','brickvault.opening_recount_targets','SELECT,INSERT,UPDATE,DELETE')
                        AND bool_and(NOT has_table_privilege(app,'brickvault.opening_recount_resolutions',
                                                            'SELECT,INSERT,UPDATE,DELETE,TRUNCATE')
                                     AND NOT has_function_privilege(app,fn,'EXECUTE'))
                     FROM unnest(ARRAY['bv_api','bv_worker']::name[]) app CROSS JOIN unnest(ARRAY[
                          'brickvault.guard_opening_recount_targets()','brickvault.protect_opening_recount()',
                          'brickvault.resolve_opening_recount()']) fn""", db) == "t",
            "Recount resolution belongs only to the guarded observation and movement path.")


def opening_demand_upgrade(s, db):
    proof = "brickvault.opening_demand_proof"
    s.sql(f"CREATE TABLE {proof}(conflict boolean)", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(s.sql(f"""SELECT max(version),(SELECT relkind FROM pg_class WHERE oid='{proof}'::regclass)
                      FROM brickvault.schema_version""", db) == "55|r",
            "Interrupted demand proof upgrade changed the prior schema.")
    s.sql(f"DROP TABLE {proof}", db, "bv_migrator")
    s.migrate(db, to=56)
    require(s.sql(f"""SELECT max(version),
                         (SELECT string_agg(attname,',' ORDER BY attnum) FROM pg_attribute
                          WHERE attrelid='{proof}'::regclass AND attnum>0 AND NOT attisdropped)
                      FROM brickvault.schema_version""", db) ==
            "56|run_id,claim_id,position_id,order_id,prior_attempt,matched,unit_price,ordered",
            "Demand proof retry must expose only the reviewed fields.")
    access = f"""
        WITH apps AS (SELECT unnest(ARRAY['bv_api','bv_worker']::name[]) AS app)
        SELECT has_table_privilege('bv_api','{proof}','SELECT'),
               has_any_column_privilege('bv_worker','{proof}','SELECT'),
               bool_or(has_table_privilege(app,'{proof}','INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN')
                       OR has_any_column_privilege(app,'{proof}','INSERT,UPDATE,REFERENCES')),
               bool_or(has_any_column_privilege(app,relation,'SELECT,INSERT,UPDATE,REFERENCES'))
        FROM apps CROSS JOIN unnest(ARRAY['brickvault.opening_sources','brickvault.opening_lines',
            'brickvault.opening_orders','brickvault.opening_claims','brickvault.opening_fulfillment_sources']) relation
    """
    require(s.sql(access, db) == "f|f|f|f", "Demand proof exposed restricted access before grants.")
    s.sql(f"GRANT ALL ON {proof} TO PUBLIC, bv_api, bv_worker", db, "bv_migrator")
    require(s.sql(access, db) == "t|t|t|f", "Demand proof grant fixture is incomplete.")
    s.grants(db)
    require(s.sql(access, db) == "t|f|f|f" and s.sql(f"SELECT count(*) FROM {proof}", db, "bv_api") == "0",
            "Demand proof must be API read-only and preserve sealed source privacy.")


def opening_reservation_upgrade(s, db):
    post = ("brickvault.post_opening_reservation(uuid,uuid,uuid,uuid,text,bigint,integer,integer,integer,"
            "integer,integer,integer,uuid,uuid,uuid,uuid,uuid)")
    projections = """
        SELECT pg_get_viewdef('brickvault.opening_current_stock'::regclass),
               pg_get_viewdef('brickvault.financial_opening_controls'::regclass),pg_get_constraintdef(oid)
        FROM pg_constraint WHERE conrelid='brickvault.commands'::regclass AND conname='commands_kind_check'
    """
    original = s.sql(projections, db)
    # Collide at the last function, after both the evidence and stock changes.
    s.sql(f"CREATE FUNCTION {post} RETURNS integer LANGUAGE sql AS 'SELECT 0'", db, "bv_migrator")
    expected_failure(lambda: s.migrate(db))
    require(s.sql("""SELECT max(version),to_regclass('brickvault.opening_reservations') IS NULL
                         AND to_regclass('brickvault.opening_reservation_evidence') IS NULL
                         AND to_regprocedure('brickvault.guard_opening_reservation()') IS NULL
                         AND to_regprocedure('brickvault.require_opening_reservation_receipt()') IS NULL
                         AND to_regprocedure('brickvault.protect_reserved_order()') IS NULL
                         AND NOT EXISTS (SELECT FROM pg_attribute
                             WHERE attrelid='brickvault.opening_stock_admissions'::regclass AND attname='reservation_after')
                     FROM brickvault.schema_version""", db) == "56|t" and s.sql(projections, db) == original,
            "Interrupted opening reservation upgrade left partial evidence, protections or stock changes.")
    s.sql(f"DROP FUNCTION {post}", db, "bv_migrator")
    s.migrate(db)
    require(s.sql(f"""SELECT max(version),(SELECT count(*) FROM brickvault.opening_reservations),
                      (SELECT attnotnull AND atthasdef AND atttypid='timestamptz'::regtype FROM pg_attribute
                       WHERE attrelid='brickvault.opening_stock_admissions'::regclass AND attname='reservation_after'),
                      (SELECT prosecdef AND 'search_path=pg_catalog'=ANY(proconfig)
                       FROM pg_proc WHERE oid='{post}'::regprocedure)
                      FROM brickvault.schema_version""", db) == f"{CURRENT_SCHEMA}|0|t|t",
            "Opening reservation retry must establish a fresh boundary and empty protected journal.")
    guards = ("brickvault.guard_opening_reservation()", "brickvault.require_opening_reservation_receipt()",
              "brickvault.protect_reserved_order()", "brickvault.order_hint_boundary()",
              "brickvault.opening_admission_boundary()")
    access = f"""
        WITH apps AS (SELECT unnest(ARRAY['bv_api','bv_worker']::name[]) AS app),
        objects AS (SELECT unnest(ARRAY['brickvault.opening_reservations',
                                       'brickvault.opening_reservation_evidence']) AS relation)
        SELECT (SELECT count(*) FROM objects WHERE has_table_privilege('bv_api',relation,'SELECT')),
               (SELECT count(*) FROM apps CROSS JOIN objects
                WHERE has_table_privilege(app,relation,'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN')
                   OR has_any_column_privilege(app,relation,'INSERT,UPDATE,REFERENCES')),
               has_column_privilege('bv_worker','brickvault.opening_reservations','remote_order','SELECT'),
               EXISTS (SELECT FROM objects JOIN pg_attribute a ON a.attrelid=relation::regclass
                       WHERE a.attnum>0 AND NOT a.attisdropped
                         AND (relation<>'brickvault.opening_reservations' OR a.attname<>'remote_order')
                         AND has_column_privilege('bv_worker',a.attrelid,a.attnum,'SELECT')),
               (SELECT count(*) FROM apps CROSS JOIN unnest(ARRAY{list(guards)}) AS guards(fn)
                WHERE has_function_privilege(app,fn,'EXECUTE')),
               has_function_privilege('bv_api','{post}','EXECUTE'),has_function_privilege('bv_worker','{post}','EXECUTE')
    """
    require(s.sql(access, db) == "0|0|f|f|0|f|f", "Opening reservations exposed access before grants.")
    s.sql(f"""GRANT ALL ON brickvault.opening_reservations, brickvault.opening_reservation_evidence TO PUBLIC, bv_api, bv_worker;
              GRANT EXECUTE ON FUNCTION {', '.join(guards)}, {post} TO PUBLIC, bv_api, bv_worker""", db, "bv_migrator")
    require(s.sql(access, db) == "2|4|t|t|10|t|t", "Opening reservation grants fixture is incomplete.")
    s.grants(db)
    require(s.sql(access, db) == "2|0|t|f|0|t|f",
            "Restored reservation access must limit the worker to checking protected order numbers.")


def qualify_staged_upgrade(lab, port, source_version):
    """Exercise the operator's stopped-instance copy and prove the source still rolls back."""
    from upgrade import stage_upgrade

    migrate = Instance.migrate
    with patch.object(
        Instance, "migrate", lambda inst: migrate(inst, to=source_version)
    ):
        original = init(lab / f"schema{source_version}", lab / "stage-keys", port)
    fixture = new_id()
    query = f"SELECT code FROM brickvault.locations WHERE id='{fixture}'"
    output = lab / f"upgrade-from-{source_version}"
    if source_version == 23:
        configure_order_discovery(original, port + 3, 10, collect_contents=True)
        schedule = (original.path / ORDER_DISCOVERY_SCHEDULE).read_bytes()
    original.pg_start()
    try:
        from verify_transfer import seed_location
        seed_location(original, fixture, "OLD-01", "Original bin")
        if source_version == 58:
            rule_command, rule_id = new_id(), new_id()
            original.sql(f"""
                BEGIN;
                INSERT INTO brickvault.commands(command_id,kind,digest,entity_id,revision,correlation_id)
                    VALUES ('{rule_command}','storage-bin',decode(repeat('00',32),'hex'),'{rule_id}',1,gen_random_uuid());
                INSERT INTO brickvault.audit(command_id,actor) VALUES ('{rule_command}','operator');
                INSERT INTO brickvault.storage_bins(id,command_id,version,location_id,location_revision,
                    sort_order,storage_type,condition,separate_space)
                    VALUES ('{rule_id}','{rule_command}',1,'{fixture}',1,3,'set','used',false);
                COMMIT;
            """, role="bv_migrator")
        if source_version >= 3:
            from verify_transfer import seed_opening_position

            basis = "HUF" if source_version == 15 else "USD"
            records = seed_opening_position(original, fixture, basis, independent_price=source_version >= 16,
                                            inspected_set=source_version >= 17)
            if source_version == 17:
                # Older purchases could record an amount and acquisition source, but no charge kind.
                original.sql(f"""
                    UPDATE brickvault.purchases SET pending_charge_minor=125 WHERE id='{records[0]}';
                    INSERT INTO brickvault.audit(command_id,actor)
                        SELECT command_id,'operator' FROM brickvault.purchases WHERE id='{records[0]}';
                """, role="bv_migrator")
            if source_version >= 4:
                from verify_transfer import seed_previous_transfer

                seed_previous_transfer(original, fixture, *records)
            if source_version >= 5:
                from verify_counts import seed_previous_count

                if source_version >= 6:
                    from verify_losses import seed_prior_build_hold
                    seed_prior_build_hold(original, fixture, records[0], records[1])
                if source_version >= 8:
                    from verify_recounts import seed_prior_recount
                    seed_prior_recount(original, records[1])
                seed_previous_count(original, fixture, records[0], records[1], revision=6 if source_version >= 6 else 5)
                if source_version >= 9:
                    from verify_withdrawals import seed_prior_withdrawal
                    prior_withdrawal = seed_prior_withdrawal(original, records[0], records[2])
        if 60 <= source_version <= 71:
            from verify_project_hold_upgrade import check_project_hold, seed_project_hold
            project_hold = seed_project_hold(original, records[1], source_version)
        if source_version == 18:
            invoice_command, component = new_id(), new_id()
            original.sql(f"""
                BEGIN;
                INSERT INTO brickvault.purchase_invoice_components
                    (id,command_id,purchase_id,expected_revision,component_kind,amount_minor,currency,source)
                    SELECT '{component}','{invoice_command}',id,revision,'discount',125,currency,'Supplier credit'
                    FROM brickvault.purchases WHERE id='{records[0]}';
                INSERT INTO brickvault.commands(command_id,kind,digest,entity_id,revision,correlation_id)
                    SELECT '{invoice_command}','invoice-component',decode(repeat('00',32),'hex'),'{component}',
                        expected_revision+1,gen_random_uuid() FROM brickvault.purchase_invoice_components WHERE id='{component}';
                INSERT INTO brickvault.audit(command_id,actor) VALUES ('{invoice_command}','operator');
                COMMIT;
            """, role="bv_migrator")
        if source_version == 19:
            previous_sweep = new_id()
            original.sql(f"""
                INSERT INTO brickvault.sim_inventory_sweeps(id,sequence_no) VALUES ('{previous_sweep}',1);
                SELECT brickvault.record_sim_inventory_scope('{previous_sweep}','Y','read',NULL,'[]'::jsonb);
                SELECT brickvault.record_sim_inventory_scope('{previous_sweep}','S','failed','http-error','[]'::jsonb);
            """, role="bv_worker")
        if source_version == 20:
            scan_id = new_id()
            original.sql(f"""
                INSERT INTO brickvault.sim_order_scans(id,sequence_no) VALUES ('{scan_id}',1);
                INSERT INTO brickvault.sim_order_scan_scopes(scan_id,filed,status,reason,order_ids) VALUES
                    ('{scan_id}',false,'read',NULL,'["71001"]'), ('{scan_id}',true,'failed','http-error',NULL);
            """, role="bv_worker")
        if source_version == 21:
            order_read = new_id()
            original.sql(f"""
                INSERT INTO brickvault.sim_order_read_requests(id,order_id,sequence_no) VALUES ('{order_read}',71001,1);
                INSERT INTO brickvault.sim_order_read_headers(request_id,simulator_revision) VALUES ('{order_read}',4);
                INSERT INTO brickvault.sim_order_read_attempts
                    (request_id,order_id,status,reason,stage,simulator_revision,header_simulator_revision)
                    VALUES ('{order_read}',71001,'review','unavailable','items',4,4);
            """, role="bv_worker")
        if source_version == 22:
            from verify_customer_demand import seed_prior_custody, seed_prior_loss
            seed_prior_custody(original)
            prior_loss = seed_prior_loss(original, records[0])
        if source_version == 23:
            previous_sweep = new_id()
            prior_lot = dict(inventoryId="41563", scope="Y", itemNumber="LAB-READBACK-56", itemType="SET",
                             condition="U", completeness="C", colorId=0, quantity=4, description="Original box only",
                             isStockRoom=False, stockRoomId=None)
            original.sql(f"""
                INSERT INTO brickvault.sim_inventory_sweeps(id,sequence_no) VALUES ('{previous_sweep}',1);
                SELECT brickvault.record_sim_inventory_scope('{previous_sweep}','Y','read',NULL,'{json.dumps([prior_lot])}'::jsonb);
                SELECT brickvault.record_sim_inventory_scope('{previous_sweep}','S','read',NULL,'[]'::jsonb);
            """, role="bv_worker")
        if source_version == 34:
            original.sql(f"""
                INSERT INTO brickvault.intake_receipt_evidence(delivery_id,draft_id,camera_job_id,camera)
                SELECT id,'{fixture}','{fixture}',jsonb_build_object('itemNumber','Prior training part')
                FROM brickvault.deliveries WHERE purchase_id='{records[0]}' ORDER BY id LIMIT 1
                """, role="bv_migrator")
        expected_failure(lambda: stage_upgrade(original, output))
        require(not output.exists(), "Running source created a staged directory.")
    finally:
        original.pg_stop()
    if WIN and source_version == 2:
        from verify_windows_pg_stop import qualify_windows_pg_stop
        qualify_windows_pg_stop(original)
    stage_upgrade(original, output)
    candidate = Instance(output / "instance")
    for inst, schema in ((candidate, str(CURRENT_SCHEMA)), (original, str(source_version))):
        if source_version == 23:
            require((inst.path / ORDER_DISCOVERY_SCHEDULE).read_bytes() == schedule and order_discovery_status(inst) == {
                "status": "enabled", "simulatorPort": port + 3, "intervalSeconds": 10, "collectContents": True,
            }, "Staged upgrade or rollback did not retain the original discovery schedule.")
        if source_version == 19:
            require(not (inst.path / ORDER_DISCOVERY_SCHEDULE).exists() and order_discovery_status(inst)["status"] == "disabled",
                    "Staged upgrade or rollback introduced an order discovery schedule.")
        inst.pg_start()
        try:
            require(
                inst.sql("SELECT max(version) FROM brickvault.schema_version")
                == schema,
                "The staged or rollback database has an unexpected schema.",
            )
            require(
                inst.sql(query, role="bv_api") == "OLD-01",
                "Upgrade lost a baseline location.",
            )
            if 60 <= source_version <= 71:
                check_project_hold(inst, project_hold, source_version, upgraded=inst is candidate)
            if source_version == 58:
                require(inst.sql(f"""
                    SELECT version,storage_type,condition,sort_order FROM brickvault.storage_bins
                    WHERE location_id='{fixture}' AND command_id='{rule_command}' AND id='{rule_id}'
                """, role="bv_api") == "1|set|used|3", "Upgrade changed an existing storage rule.")
            if source_version == 34:
                evidence = inst.sql(f"""
                    SELECT camera->>'itemNumber', EXISTS (
                        SELECT 1 FROM pg_constraint WHERE conname='intake_receipt_evidence_tare_job_id_key'
                        AND conrelid='brickvault.intake_receipt_evidence'::regclass)
                    FROM brickvault.intake_receipt_evidence WHERE draft_id='{fixture}'
                    """, role="bv_api")
                require(evidence == ("Prior training part|f" if inst is candidate else "Prior training part|t"),
                        "The stopped-copy upgrade changed prior intake evidence or the source tare constraint.")
            if source_version == 22:
                check = " AND protected_buyer_quantity IS NULL" if inst is candidate else ""
                require(inst.sql(f"SELECT lost_quantity=1{check} FROM brickvault.stock_loss_postings WHERE id='{prior_loss}'",
                                 role="bv_api") == "t", "Historical loss receipt changed during upgrade.")
            if source_version == 23:
                require(inst.sql("SELECT count(*) FROM brickvault.sim_order_scans") == "0",
                        "Staging ran order discovery.")
                price_check = " AND unit_price IS NULL" if inst is candidate else ""
                require(inst.sql(f"""SELECT quantity=4 AND description='Original box only'{price_check}
                    FROM brickvault.sim_inventory_lots WHERE sweep_id='{previous_sweep}' AND inventory_id=41563""",
                    role="bv_api") == "t", "Historical lot terms or its unobserved price changed during upgrade.")
            if source_version == 30 and inst is candidate:
                # Version 32 gives the demand worker receipt order without granting financial evidence access.
                tables = [table for table in SCHEMA_FACTS[32] if table not in SCHEMA_FACTS[30]]
                names = ",".join("'brickvault." + table + "'" for table in tables)
                require(inst.sql(f"""
                    SELECT bool_and(has_table_privilege('bv_api',name,'INSERT')
                        AND NOT has_table_privilege('bv_api',name,'UPDATE,DELETE,TRUNCATE')
                        AND NOT has_table_privilege('bv_worker',name,'INSERT,UPDATE,DELETE,TRUNCATE'))
                        AND has_table_privilege('bv_worker','brickvault.financial_receipt_fifo','SELECT')
                        AND NOT has_table_privilege('bv_worker','brickvault.financial_settlement_entries','SELECT')
                        AND NOT has_table_privilege('bv_worker','brickvault.financial_invoice_allocations','SELECT')
                        AND NOT has_table_privilege('bv_worker','brickvault.financial_invoice_allocation_closures','SELECT')
                    FROM unnest(ARRAY[{names}]) AS entries(name)
                    """) == "t", "The M6 migration changed append-only evidence or worker access.")
            if source_version == 32 and inst is candidate:
                require(inst.sql("""
                    SELECT bool_and(NOT has_table_privilege('bv_worker', name, 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE')
                        AND NOT has_table_privilege('bv_api', name, 'DELETE,TRUNCATE'))
                      AND NOT has_any_column_privilege('bv_api','brickvault.intake_station_events','UPDATE')
                    FROM unnest(ARRAY['brickvault.intake_stations','brickvault.intake_station_jobs',
                                      'brickvault.intake_station_events']) AS entries(name)
                    """) == "t", "The intake migration exposed station data or audit mutations.")
            if source_version == 33 and inst is candidate:
                require(inst.sql("""
                    SELECT bool_and(has_table_privilege('bv_api',name,'SELECT')
                        AND has_table_privilege('bv_api',name,'INSERT')
                        AND NOT has_any_column_privilege('bv_api',name,'UPDATE')
                        AND NOT has_table_privilege('bv_api',name,'DELETE,TRUNCATE')
                        AND NOT has_table_privilege('bv_worker',name,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE'))
                    FROM unnest(ARRAY['brickvault.intake_unit_weights','brickvault.intake_receipt_evidence',
                                      'brickvault.intake_receipt_label_intents']) AS entries(name)
                    """) == "t", "Receipt evidence or its weight reference lost append-only operator access.")
            if source_version == 37 and inst is candidate:
                require(inst.sql("""
                    SELECT NOT EXISTS (SELECT FROM brickvault.deliveries
                                     WHERE num_nonnulls(figure_grade,buyer_note,private_note)>0)
                      AND NOT EXISTS (SELECT FROM brickvault.offers WHERE buyer_description IS NOT NULL)
                      AND NOT has_column_privilege('bv_worker','brickvault.deliveries','private_note','SELECT')
                      AND NOT has_column_privilege('bv_worker','brickvault.offers','buyer_description','SELECT')
                      AND NOT has_column_privilege('bv_api','brickvault.deliveries','buyer_note','UPDATE')
                      AND NOT has_function_privilege('bv_worker','brickvault.position_buyer_description(uuid)','EXECUTE')
                      AND has_function_privilege('bv_worker','brickvault.read_offer_with_description(uuid[])','EXECUTE')
                    """) == "t", "Stock notes changed existing stock or exposed unrelated receipts.")
            if source_version == 36 and inst is candidate:
                require(inst.sql("""
                    SELECT bool_and(has_table_privilege('bv_api',name,'SELECT')
                        AND has_table_privilege('bv_api',name,'INSERT')
                        AND NOT has_any_column_privilege('bv_api',name,'UPDATE')
                        AND NOT has_table_privilege('bv_api',name,'DELETE,TRUNCATE')
                        AND NOT has_any_column_privilege('bv_worker',name,'SELECT,INSERT,UPDATE')
                        AND NOT has_table_privilege('bv_worker',name,'DELETE,TRUNCATE'))
                        AND NOT has_table_privilege('bv_api','brickvault.bin_lock_policy_fence','INSERT,UPDATE,DELETE,TRUNCATE')
                        AND NOT has_table_privilege('bv_worker','brickvault.bin_lock_policy_fence','INSERT,UPDATE,DELETE,TRUNCATE')
                        AND (SELECT count(*)=1 FROM brickvault.bin_lock_policy_fence)
                        AND NOT EXISTS (SELECT FROM brickvault.bin_lock_events)
                        AND NOT EXISTS (SELECT FROM brickvault.bin_lock_policy_events)
                    FROM unnest(ARRAY['brickvault.bin_lock_policy_events','brickvault.bin_lock_events']) AS entries(name)
                    """) == "t", "Unexpected bin restrictions or permissions after upgrade.")
            if source_version == 38 and inst is candidate:
                require(inst.sql("""
                    SELECT bool_and(has_table_privilege('bv_api',name,'SELECT')
                        AND has_table_privilege('bv_api',name,'INSERT')
                        AND NOT has_any_column_privilege('bv_api',name,'UPDATE')
                        AND NOT has_table_privilege('bv_api',name,'DELETE,TRUNCATE')
                        AND NOT has_any_column_privilege('bv_worker',name,'SELECT,INSERT,UPDATE')
                        AND NOT has_table_privilege('bv_worker',name,'DELETE,TRUNCATE'))
                    FROM unnest(ARRAY['brickvault.figure_bags','brickvault.figure_repairs','brickvault.figure_inputs']) AS entries(name)
                    """) == "t", "Figure inspection or repair history lost append-only access.")
            if source_version == 35 and inst is candidate:
                require(inst.sql("""
                    SELECT bool_and(has_table_privilege('bv_api',name,'SELECT')
                        AND has_table_privilege('bv_api',name,'INSERT')
                        AND NOT has_any_column_privilege('bv_api',name,'UPDATE')
                        AND NOT has_table_privilege('bv_api',name,'DELETE,TRUNCATE')
                        AND NOT has_any_column_privilege('bv_worker',name,'SELECT,INSERT,UPDATE')
                        AND NOT has_table_privilege('bv_worker',name,'DELETE,TRUNCATE'))
                    FROM unnest(ARRAY['brickvault.catalog_visual_colors','brickvault.catalog_visual_images']) AS entries(name)
                    """) == "t", "Catalog visual history lost append-only operator access.")
            if inst is candidate and source_version >= 3:
                offer_currency = "IQD" if source_version >= 16 else basis
                was_verified = "true" if source_version >= 16 else "false"
                contents_check = "set_contents=3" if source_version >= 17 else "set_contents IS NULL"
                require(
                    inst.sql(f"""
                        SELECT currency='{offer_currency}' AND price_scale_verified={was_verified}
                            AND unit_price_minor=150 AND {contents_check}
                            AND NOT has_column_privilege('bv_api','brickvault.offers','currency','UPDATE')
                            AND NOT has_column_privilege('bv_worker','brickvault.offers','currency','SELECT')
                        FROM brickvault.offers WHERE id='{records[2]}'
                    """, role="bv_api") == "t",
                    "The upgraded offer lost its original currency or its access restrictions.",
                )
                require(inst.sql(f"""
                    SELECT b.purchase_revision=c.revision AND b.purchase_id=o.purchase_id
                        AND NOT has_column_privilege('bv_api','brickvault.draft_backing_withdrawals','prior_total_offer_backed_quantity','INSERT')
                        AND NOT has_column_privilege('bv_api','brickvault.set_position_inspections','result_position_id','INSERT')
                        AND NOT has_table_privilege('bv_api','brickvault.position_set_contents','INSERT')
                    FROM brickvault.offer_backing b JOIN brickvault.offers o ON o.id=b.offer_id
                    JOIN brickvault.commands c ON c.command_id=o.command_id
                    WHERE o.id='{records[2]}'
                """, role="bv_api") == "t", "The original source revision or the API's inspection permissions changed.")
            if source_version == 17:
                require(inst.sql(f"""
                    SELECT pending_charge_minor=125 AND source='Training purchase'
                    FROM brickvault.purchases WHERE id='{records[0]}'
                """, role="bv_api") == "t", "The original unclassified purchase charge changed during upgrade.")
                if inst is candidate:
                    require(inst.sql("""
                        SELECT NOT EXISTS (SELECT 1 FROM brickvault.purchase_invoice_components)
                            AND NOT has_table_privilege('bv_api','brickvault.purchase_invoice_components','UPDATE,DELETE')
                            AND NOT has_table_privilege('bv_worker','brickvault.purchase_invoice_components','SELECT')
                    """) == "t", "A historical charge was reclassified or given unsafe access.")
            if source_version == 18:
                require(inst.sql(f"""
                    SELECT amount_minor=125 AND component_kind='discount' AND source='Supplier credit'
                    FROM brickvault.purchase_invoice_components WHERE command_id='{invoice_command}'
                """, role="bv_api") == "t", "The documented supplier credit changed during upgrade.")
                if inst is candidate:
                    require(inst.sql(f"""
                        SELECT effective_date IS NULL AND effective_at=recorded_at
                        FROM brickvault.financial_invoice_components WHERE id='{component}'
                    """, role="bv_api") == "t", "An unrecorded supplier invoice date was invented on upgrade.")
                    require(inst.sql("""
                        SELECT NOT EXISTS (SELECT 1 FROM brickvault.sim_inventory_sweeps)
                            AND NOT has_table_privilege('bv_api','brickvault.sim_inventory_lots','INSERT,UPDATE,DELETE')
                            AND NOT has_table_privilege('bv_worker','brickvault.sim_inventory_lots','INSERT,UPDATE,DELETE')
                            AND NOT has_table_privilege('bv_worker','brickvault.sim_inventory_scopes','INSERT,UPDATE,DELETE')
                            AND NOT has_function_privilege('bv_api',
                                'brickvault.record_sim_inventory_scope(uuid,text,text,text,jsonb)','EXECUTE')
                            AND NOT has_table_privilege('bv_worker','brickvault.offers','INSERT,UPDATE,DELETE')
                    """) == "t", "Simulated inventory was invented or granted excess access on upgrade.")
            if source_version == 19:
                require(inst.sql(f"""SELECT string_agg(scope||'='||status,',' ORDER BY scope)
                    FROM brickvault.sim_inventory_scopes WHERE sweep_id='{previous_sweep}'""", role="bv_api")
                    == "S=failed,Y=read", "The historical incomplete inventory sweep changed.")
                if inst is candidate:
                    require(inst.sql("""SELECT NOT EXISTS (SELECT 1 FROM brickvault.sim_order_scans)
                        AND NOT has_table_privilege('bv_api','brickvault.sim_order_scan_scopes','INSERT,UPDATE,DELETE')
                        AND NOT has_table_privilege('bv_worker','brickvault.sim_order_scan_scopes','UPDATE,DELETE')
                        AND NOT has_table_privilege('bv_worker','brickvault.offers','INSERT,UPDATE,DELETE')""") == "t",
                        "Order discovery introduced orders or excess access during upgrade.")
            if source_version == 20:
                require(inst.sql(f"""SELECT count(*)=2 AND bool_and(
                    CASE WHEN filed THEN status='failed' AND order_ids IS NULL
                         ELSE status='read' AND order_ids='["71001"]'::jsonb END)
                    FROM brickvault.sim_order_scan_scopes WHERE scan_id='{scan_id}'""", role="bv_api") == "t",
                    "The incomplete filing scan changed during upgrade.")
                if inst is candidate:
                    require(inst.sql("""SELECT NOT EXISTS (SELECT FROM brickvault.sim_order_revisions)
                        AND NOT has_table_privilege('bv_api','brickvault.sim_order_revisions','INSERT,UPDATE,DELETE')
                        AND NOT has_table_privilege('bv_worker','brickvault.sim_order_revisions','UPDATE,DELETE')
                        AND NOT has_table_privilege('bv_worker','brickvault.stock_build_holds','INSERT,UPDATE,DELETE')""") == "t",
                        "Upgrade introduced order revisions or excess stock authority.")
            if source_version == 21:
                require(inst.sql(f"""SELECT a.status='review' AND a.header_simulator_revision=h.simulator_revision
                        AND h.simulator_revision=4 AND a.items_simulator_revision IS NULL
                    FROM brickvault.sim_order_read_attempts a JOIN brickvault.sim_order_read_headers h USING(request_id)
                    WHERE a.request_id='{order_read}'""", role="bv_api") == "t",
                    "Ownership migration changed historical order evidence.")
                if inst is candidate:
                    require(inst.sql("""SELECT NOT EXISTS (SELECT FROM brickvault.sim_lot_bindings)
                        AND NOT EXISTS (SELECT FROM brickvault.sim_order_lot_resolutions)
                        AND NOT has_table_privilege('bv_api','brickvault.sim_lot_bindings','UPDATE,DELETE')
                        AND NOT has_column_privilege('bv_api','brickvault.sim_lot_bindings','effective_at','INSERT')
                        AND NOT has_column_privilege('bv_api','brickvault.sim_lot_binding_retirements','retired_at','INSERT')
                        AND NOT has_table_privilege('bv_worker','brickvault.sim_lot_bindings','INSERT,UPDATE,DELETE')
                        AND NOT has_table_privilege('bv_worker','brickvault.sim_order_lot_resolutions','INSERT,UPDATE,DELETE')""") == "t",
                        "Upgrade invented ownership or granted excess access.")
            if source_version >= 8:
                require(
                    inst.sql("SELECT count(*) FROM brickvault.recount_tasks WHERE observation_id IS NOT NULL") == "1",
                    "Upgrade lost the witnessed count attached to the queued position.",
                )
            if source_version >= 9:
                require(inst.sql(f"""
                    SELECT w.prior_backed_quantity=1 AND w.prior_total_offer_backed_quantity=2
                        AND b.backing_delta=-1 AND c.revision=w.expected_purchase_revision+1
                        AND NOT EXISTS (SELECT 1 FROM brickvault.current_offer_backing v
                            WHERE v.offer_id=w.offer_id AND v.placement_id=w.position_id)
                    FROM brickvault.draft_backing_withdrawals w JOIN brickvault.offer_backing_ledger b
                        ON b.event_id=w.id AND b.kind='offer-withdrawal'
                    JOIN brickvault.commands c ON c.command_id=w.command_id
                    JOIN brickvault.audit a ON a.command_id=c.command_id
                    WHERE w.id='{prior_withdrawal}'
                """) == "t", "Upgrade lost the original withdrawal receipt or restored its withdrawn backing.")
        finally:
            inst.pg_stop()
    if source_version == 22:
        from verify_customer_demand import verify_prior_custody
        verify_prior_custody(candidate, Browser, poll)
    print(
        f"Stopped schema-{source_version} instance upgraded independently; original database retained its records.",
        flush=True,
    )


def qualify_runtime_start(s):
    """Observe the real environment passed to pg_ctl and the background supervisor."""
    launch = subprocess.Popen
    observed = set()

    def inspect_launch(args, **kwargs):
        name = Path(args[0]).stem.lower()
        if name == "pg_ctl" or "supervise" in args:
            env = kwargs.get("env")
            require(
                env is not None and "BV_ENV_SENTINEL" not in env,
                "Runtime child inherited ambient settings.",
            )
            observed.add("supervisor" if "supervise" in args else name)
        return launch(args, **kwargs)

    with (
        patch.dict(os.environ, {"BV_ENV_SENTINEL": "parent-only"}),
        patch("subprocess.Popen", side_effect=inspect_launch),
    ):
        s.pg_start()
        start(s)
    require(
        observed == {"pg_ctl", "supervisor"},
        "Expected runtime launches were not inspected.",
    )


def qualify_gateway_error(s):
    """Exercise a normal readiness check with the backend stopped and inspect its actual log."""
    gateway = start_gateway(s)
    try:
        client = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), verification_transport(s)
        )
        request = urllib.request.Request(
            s.origin + "/internal/ready",
            headers={"Authorization": "Bearer " + readiness_token(s)},
        )

        def outcome():
            try:
                with client.open(request, timeout=2) as response:
                    return response.status
            except urllib.error.HTTPError as err:
                err.close()
                return err.code
            except OSError:
                return None

        poll(outcome, lambda status: status == 502)
    finally:
        end(gateway)
    log = (s.path / "gateway.log").read_text(encoding="utf-8", errors="replace")
    require(
        readiness_token(s) not in log and s.config["gateway"] not in log,
        "Private probe leaked credentials through a gateway failure.",
    )


def qualify_guest(s, lab):
    hostname = "workbench.example.test"
    origin = f"https://{hostname}:{s.port}"
    original = s.origin
    require(
        s.gateway_bind == "127.0.0.1" and original == f"https://localhost:{s.port}",
        "Default instance did not use a loopback gateway.",
    )
    for bad in (
        origin + "/",
        origin + "?a=b",
        origin.replace(hostname, "127.0.0.1"),
        origin.replace(hostname, "owner@" + hostname),
        origin.replace("https:", "http:"),
    ):
        expected_failure(lambda: lan_endpoint(bad, s.port))
    configure_lan(s, origin)
    require(
        s.gateway_bind == "0.0.0.0",
        "The explicit LAN profile did not bind the guest gateway.",
    )
    descriptor = lab / "connection.json"
    lookup = socket.getaddrinfo

    def resolve(host, *args, **kwargs):
        # Only this qualification process maps the fictional client DNS name to the synthetic guest.
        return lookup("127.0.0.1" if host == hostname else host, *args, **kwargs)

    try:
        start(s)
        require(
            ready(s),
            "The supervisor did not verify its canonical certificate on loopback.",
        )
        config = json.loads(
            execute(
                [
                    BIN / ("caddy" + EXT),
                    "adapt",
                    "--config",
                    s.path / "Caddyfile",
                    "--adapter",
                    "caddyfile",
                ],
                env={
                    **child_env(),
                    "BV_GATEWAY_TOKEN": "fixture",
                    "BV_READY_TOKEN": "fixture",
                    "BV_OWNER_HASH": "fixture",
                },
            )
        )
        (server,) = config["apps"]["http"]["servers"].values()
        routes = server["routes"][0]["handle"][0]["routes"]
        require(
            routes[0]["handle"][0].get("abort")
            and "127.0.0.1/8" in routes[0]["match"][0]["not"][0]["remote_ip"]["ranges"],
            "The gateway did not reject external peers before forwarding requests.",
        )
        ca = s.ca.read_text(encoding="ascii")
        pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert(ca)).hexdigest()
        route = {"origin": origin, "ca": str(s.ca), "caSha256": "0" * 64}
        descriptor.write_text(json.dumps(route), encoding="utf-8")
        expected_failure(lambda: remote_connection(descriptor))
        route["caSha256"] = pin
        descriptor.write_text(json.dumps(route), encoding="utf-8")
        with (
            patch("socket.getaddrinfo", resolve),
            patch.dict(os.environ, {"no_proxy": "*", "NO_PROXY": "*"}),
        ):
            checked_origin, profile_id, trusted_ca = remote_connection(descriptor)
            require(
                checked_origin == origin
                and ssl.PEM_cert_to_DER_cert(trusted_ca)
                == ssl.PEM_cert_to_DER_cert(ca),
                "The workstation selected a different endpoint or root.",
            )
            firefox, profile = lab / "firefox", lab / "browser" / profile_id
            with (
                patch(
                    "sys.argv",
                    [
                        "browser.py",
                        "remote",
                        "--connection",
                        str(descriptor),
                        "--firefox",
                        str(firefox),
                    ],
                ),
                patch(
                    "browser.start",
                    side_effect=AssertionError("Started a workstation backend."),
                ),
                patch("browser.trusted_profile", return_value=profile) as provision,
                patch("browser.subprocess.Popen") as launch,
            ):
                open_browser()
            provision.assert_called_once_with(
                lab / "browser", profile_id, trusted_ca, firefox
            )
            require(
                launch.call_args.args[0]
                == [firefox, "--no-remote", "--profile", profile, origin],
                "The workstation launched a different profile or origin.",
            )
            client = Browser(s)
            client.login((s.path / "owner-login.txt").read_text().splitlines()[1])
            client.call("session", "DELETE", headers={"Origin": original}, expected=403)
            client.call(
                "session", "DELETE", headers={"X-CSRF-Token": "invalid"}, expected=403
            )
            client.call("workspace")
    finally:
        stop(s)


def qualify_workspace_isolation(peer, source_lineage, catalog):
    try:
        start(peer)
        unrelated = Browser(peer)
        unrelated.login((peer.path / "owner-login.txt").read_text().splitlines()[1])
        require(unrelated.lineage != source_lineage, "Fresh instance inherited the source lineage.")
        unrelated.call(
            "catalog", "POST", catalog,
            headers={"X-Workspace-Id": source_lineage}, expected=409,
        )
        require(unrelated.call("workspace")["catalog"] == [], "Command crossed workspace lineage.")
    finally:
        stop(peer)


def qualify_listener_probe():
    with socket.socket() as listener:
        if not WIN:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        for host in ("127.0.0.1", "0.0.0.0"):
            try:
                probe_listener(host, port)
            except OSError as exc:
                if exc.errno != errno.EADDRINUSE and not (
                    WIN and exc.errno == errno.EACCES
                ):
                    raise
            else:
                raise AssertionError("A live TCP listener passed the port probe.")
        if not WIN:
            with socket.create_connection(("127.0.0.1", port), timeout=3) as client:
                accepted, _ = listener.accept()
                accepted.close()  # Server closes first and retains the TIME_WAIT connection.
                require(
                    client.recv(1) == b"",
                    "Server did not close the qualification connection.",
                )
    probe_listener("127.0.0.1", port)


def session_lookups(s):
    return set(
        s.sql("SELECT encode(lookup,'hex') FROM brickvault.sessions;").splitlines()
    )


def worker_delete_count(s):
    # Exercise the DELETE policy without a WHERE or RETURNING that may also apply the SELECT policy.
    return s.sql(
        r"""
        BEGIN;
        DELETE FROM brickvault.sessions;
        \echo :ROW_COUNT
        ROLLBACK;
        """,
        role="bv_worker",
    )


def expire_one_session(s, first, other, password):
    before = session_lookups(s)
    other.login(password)
    current = session_lookups(s)
    renewed = current - before
    require(
        len(before) == len(current) == 2 and len(renewed) == 1,
        "Signing in again did not replace exactly one session.",
    )
    expired = renewed.pop()
    require(
        s.sql(
            f"UPDATE brickvault.sessions SET expires_at=statement_timestamp() - interval '1 minute' "
            f"WHERE lookup=decode('{expired}','hex') RETURNING 1;",
            role="bv_migrator",
        )
        == "1",
        "The isolated fixture did not expire exactly one row.",
    )
    other.call("workspace", expected=401)
    first.call("workspace")
    require(
        session_lookups(s) == current,
        "The expired cookie was rejected only after the session row was removed.",
    )
    require(
        worker_delete_count(s) == "1",
        "Unfiltered worker DELETE was not restricted to the expired row.",
    )
    return current - {expired}


def remove_session_policies(s, database=None):
    """Reproduce the previous grants on a stopped, disposable database without changing its data."""
    s.sql(
        """
        BEGIN;
        ALTER TABLE brickvault.sessions DISABLE ROW LEVEL SECURITY;
        DROP POLICY sessions_api ON brickvault.sessions;
        DROP POLICY sessions_worker_read ON brickvault.sessions;
        DROP POLICY sessions_worker_delete ON brickvault.sessions;
        COMMIT;
        """,
        database,
        role="bv_migrator",
    )


def legacy_grants_test(s, archive=None):
    refresh = [
        sys.executable,
        Path(__file__).with_name("manage.py"),
        "refresh-grants",
        "--state",
        s.path,
    ]
    expected_failure(lambda: execute(refresh))
    stop(s)
    s.pg_start()
    try:
        remove_session_policies(s)
        sessions = session_lookups(s)
        require(sessions, "Grant refresh test needs source session rows.")
        if archive is not None:
            backup(s, archive)
    finally:
        s.pg_stop()
    execute(refresh)
    execute(refresh)
    start(s)
    require(
        session_lookups(s) == sessions
        and s.sql(
            "SELECT row_security_active('brickvault.sessions');", role="bv_worker"
        )
        == "t",
        "Repeat maintenance did not preserve source sessions and enable worker row security.",
    )
    print("Stopped-instance grant refresh and repeat: passed.", flush=True)


@contextmanager
def keep_verifier_awake():
    """Keep a timed Windows qualification running while the display can turn off."""
    if not WIN:
        yield
        return

    import ctypes

    set_state = ctypes.WinDLL("kernel32", use_last_error=True).SetThreadExecutionState
    set_state.argtypes = [ctypes.c_uint32]
    set_state.restype = ctypes.c_uint32
    continuous, system_required = 0x80000000, 0x00000001
    previous = set_state(continuous | system_required)
    if not previous:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        if not set_state(continuous | previous):
            raise ctypes.WinError(ctypes.get_last_error())


def run_workbench_tests(instance, project):
    password = (instance.path / "owner-login.txt").read_text().splitlines()[1]
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if not npm:
        raise RuntimeError("Install Node.js and npm, then build Workbench and install Playwright Firefox.")
    subprocess.run(
        [npm, "test", "--", "--project=" + project, "--no-deps"], cwd=UI, check=True,
        env={**os.environ, "BV_OWNER_PASSWORD": password, "BV_LAB_CA": str(instance.ca),
             "NODE_EXTRA_CA_CERTS": str(instance.ca), "BV_PUBLIC_ORIGIN": instance.origin,
             "BV_WORKBENCH_SMOKE": "1" if project == "smoke" else "0"},
        stdout=sys.stdout, stderr=sys.stderr, creationflags=NO_WINDOW,
    )


def run_api_tests(instance):
    qualify_local_gateway(instance)
    # A transformed layer permanently changes what a legacy workspace-wide reader can represent.
    # Keep compatibility tests on their own workspace regardless of xUnit execution order.
    testdb = "bv_m2_test_contract"
    part_out_db = "bv_m2_test_part_out"
    pool_db = "bv_m2_test_pooled_offers"
    invoice_db = "bv_m2_test_invoice_components"
    # Storage qualification leaves active holds and quarantined pieces and
    # changes workspace-wide policy. A legacy reader must never inherit them.
    storage_db = "bv_m2_test_storage"
    # Planning fixtures retain holds, quarantine and shortages across catalog revisions.
    projects_db = "bv_m2_test_projects"
    for database in (testdb, part_out_db, pool_db, invoice_db, storage_db, projects_db):
        instance.create_db(database)
        instance.migrate(database)
        instance.grants(database)
    testenv = instance.app_env("bv_api", testdb)
    testenv["BV_TEST_DB"] = testenv["BV_DB"]
    testenv["BV_TEST_PART_OUT_DB"] = instance.app_env("bv_api", part_out_db)["BV_DB"]
    testenv["BV_TEST_POOL_DB"] = instance.app_env("bv_api", pool_db)["BV_DB"]
    testenv["BV_TEST_INVOICE_DB"] = instance.app_env("bv_api", invoice_db)["BV_DB"]
    testenv["BV_TEST_STORAGE_DB"] = instance.app_env("bv_api", storage_db)["BV_DB"]
    testenv["BV_TEST_PROJECTS_DB"] = instance.app_env("bv_api", projects_db)["BV_DB"]
    project = ROOT / "tests/BrickVault.Api.Tests"
    subprocess.run(
        [DOTNET, "restore", project, "--locked-mode"],
        env=testenv,
        cwd=ROOT,
        check=True,
    )
    subprocess.run(
        [DOTNET, "test", "--project", project, "--no-restore", "-c", "Release"],
        env=testenv,
        cwd=ROOT,
        check=True,
    )


def verify(port, *, profile="routine", projects=()):
    if profile not in ("smoke", "focused", "routine", "major-milestone"):
        raise ValueError("Choose the smoke, focused, routine or major-milestone qualification profile.")
    projects = tuple(dict.fromkeys(projects))
    if profile == "focused":
        if not projects or any(project not in FOCUSED_PROJECTS for project in projects):
            raise ValueError("Select at least one supported project for focused qualification.")
    elif projects:
        raise ValueError("Project selection requires focused qualification.")
    if profile in ("smoke", "focused"):
        if not 1024 <= port <= 65533:
            raise ValueError("Qualification needs three consecutive unprivileged ports.")
        print(f"Foundation qualification profile: {profile}", flush=True)
        with keep_verifier_awake(), tempfile.TemporaryDirectory(prefix=f"bv-{profile}-qualification-") as tmp:
            lab = Path(tmp)
            if profile == "smoke":
                with isolated_instance(lab, "workbench", port) as instance:
                    run_workbench_tests(instance, "smoke")
            else:
                with isolated_instance(lab, "api", port) as instance:
                    run_api_tests(instance)
                for project in projects:
                    run_project(lab, project, port, Browser, run_workbench_tests)
        print(json.dumps({"qualification": "passed", "profile": profile, "redacted": True}), flush=True)
        return
    include_recovery = profile == "major-milestone"
    if not 1024 <= port <= 65527:
        raise ValueError("Qualification needs nine consecutive unprivileged ports.")
    qualify_listener_probe()
    print(f"Foundation qualification profile: {profile}", flush=True)
    with keep_verifier_awake(), tempfile.TemporaryDirectory(prefix="bv-m2-qualification-") as tmp:
        lab = Path(tmp)
        for source_version in range(2, CURRENT_SCHEMA):
            qualify_staged_upgrade(lab, port, source_version)
        for project in ("fulfillment-orders", "fulfillment-custody", "fulfillment-shipping", "workstation",
                        "pricing", "financials", "management-exports", "intake-station", "intake-receiving", "add-part",
                        "add-part-camera", "catalog-visuals", "bin-locks", "stock-notes", "figure-repairs"):
            run_project(lab, project, port, Browser, run_workbench_tests, include_recovery=include_recovery)
        from verify_pooled_offers import qualify_set_workspace
        qualify_set_workspace(lab, port, init, Browser, run_workbench_tests, poll, include_recovery=include_recovery)
        from verify_scheduled_orders import qualify_scheduled_orders
        qualify_scheduled_orders(lab, port, Browser)
        from verify_publication_workbench import qualify_publication_workbench
        qualify_publication_workbench(lab, port, run_workbench_tests)
        from verify_marketplace_admission import qualify_marketplace_admission
        qualify_marketplace_admission(lab, port, Browser)
        from verify_publication import qualify_publication
        qualify_publication(lab, port, Browser)
        if include_recovery:
            from verify_marketplace_restore import qualify_marketplace_restore
            from verify_publication_restore import qualify_publication_restore
            qualify_publication_restore(lab, port, Browser)
            qualify_marketplace_restore(lab, port, Browser)
        from verify_inventory_reconciliation import qualify_inventory_reconciliation
        qualify_inventory_reconciliation(lab, port, Browser, run_tests=run_workbench_tests)
        from verify_lot_ownership import qualify_lot_workspace
        qualify_lot_workspace(lab, port, init, Browser, run_workbench_tests, include_recovery=include_recovery)
        from verify_set_lot_readback import qualify_set_lot_readback
        qualify_set_lot_readback(lab, port, init, Browser, run_workbench_tests)
        from verify_finished_comparison import qualify_finished_comparison
        qualify_finished_comparison(lab, port, Browser)
        from verify_inventory_orders import qualify_inventory_orders
        qualify_inventory_orders(lab, port, Browser)
        from verify_finished_ownership import qualify_finished_ownership
        qualify_finished_ownership(lab, port, Browser)
        from verify_finished_reservations import qualify_finished_reservations
        qualify_finished_reservations(lab, port, Browser)
        from verify_finished_picks import qualify_finished_picks
        qualify_finished_picks(lab, port, Browser)
        from verify_finished_parcels import qualify_finished_parcels
        qualify_finished_parcels(lab, port, Browser)
        from verify_finished_shipments import qualify_finished_shipments
        qualify_finished_shipments(lab, port, Browser)
        from verify_customer_demand import qualify_customer_demand
        qualify_customer_demand(lab, port, init, Browser, run_workbench_tests, include_recovery=include_recovery)
        from verify_withdrawals import verify_legacy_allocation
        legacy = init(lab / "legacy-withdrawal", lab / "legacy-keys", port)
        try:
            start(legacy)
            legacy_client = Browser(legacy)
            legacy_client.login((legacy.path / "owner-login.txt").read_text().splitlines()[1])
            verify_legacy_allocation(legacy_client)
        finally:
            stop(legacy)
        runtime_dir = lab / "runtime"
        runtime_dir.mkdir()
        if WIN:
            # Pre-existing explicit read permissions must be removed before writing any secret.
            subprocess.run(
                ["icacls", str(runtime_dir), "/grant", "*S-1-5-32-545:(OI)(CI)R"],
                check=True,
                stdout=subprocess.DEVNULL,
            )
        s = init(runtime_dir, lab / "recovery", port)
        with patch.dict(
            os.environ,
            {"PGHOSTADDR": "192.0.2.2", "BV_ENV_SENTINEL": "must-stay-with-parent"},
        ):
            require(
                s.sql_env("bv_worker")["PGHOSTADDR"] == "127.0.0.1"
                and "BV_ENV_SENTINEL" not in s.sql_env("bv_api")
                and "BV_ENV_SENTINEL" not in s.app_env("bv_worker"),
                "Ambient process configuration escaped isolation.",
            )
        try:
            qualify_runtime_start(s)
            password = (s.path / "owner-login.txt").read_text().splitlines()[1]
            original_keys = {
                "original gateway token": s.config["gateway"],
                "original session key": s.config["session"],
                "original owner password": password,
            }
            s.pg_stop()
            require(
                not ready(s), "Readiness reported success while PostgreSQL was stopped."
            )
            s.pg_start()
            poll(lambda: ready(s), bool)
            first = Browser(s)
            first.call("workspace", expected=401)
            first.login(password)
            other = Browser(s)
            other.login(password)
            require(
                other.call("workspace")["catalog"] == [],
                "New instance has unexpected catalog records.",
            )
            first.call("export", expected=400)
            first.call(
                "session", "DELETE", headers={"X-CSRF-Token": "invalid"}, expected=403
            )
            require(
                first.call("contract")["openapi"].startswith("3."),
                "Versioned API contract missing.",
            )
            catalog = {
                "commandId": new_id(),
                "expectedRevision": 0,
                "itemType": "part",
                "itemNumber": "0017",
                "variant": "a",
                "name": "Studio\u2028reference brick",
                "colorId": 0,
                "colorState": "known",
                "condition": "new",
                "completeness": "complete",
                "source": "Operator-created foundation qualification",
                "license": "operator-owned",
                "mapping": "confirmed",
            }
            rec = first.call("catalog", "POST", catalog, expected=(200, 201))
            first.call(
                "catalog",
                "POST",
                {**catalog, "name": "different request"},
                expected=409,
            )
            unknown = {
                **catalog,
                "commandId": new_id(),
                "variant": "b",
                "colorId": None,
                "colorState": "unknown",
                "license": "unknown",
                "mapping": "ambiguous",
            }
            first.call("catalog", "POST", unknown, expected=(200, 201))
            loc = {
                "commandId": new_id(),
                "expectedRevision": 0,
                "code": "Q-01",
                "name": "Qualification shelf",
            }
            # Commit a command from an independent client and replay after restart without its original response.
            other.call("locations", "POST", loc, expected=(200, 201))
            stop(s)
            start(s)
            replay = first.call("locations", "POST", loc, expected=(200, 201))
            require(
                first.call("catalog", "POST", catalog, expected=(200, 201)) == rec,
                "Replay lost receipt identity.",
            )
            ws = other.call("workspace")
            require(
                len(ws["locations"]) == 1
                and len(ws["audit"]) == 3
                and len(ws["catalog"]) == 2,
                "Unexpected data after restart/replay.",
            )
            known = next(r for r in ws["catalog"] if r["variant"] == "a")
            held = next(r for r in ws["catalog"] if r["variant"] == "b")
            require(
                known["itemNumber"] == "0017"
                and known["colorId"] == 0
                and held["colorId"] is None
                and not held["integrationEligible"],
                "Catalog identity or eligibility was lost.",
            )
            exported = first.call("export?scope=reference")
            require(
                len(exported["catalog"]) == 1
                and not ({"audit", "sessions"} & set(exported)),
                "Export exceeded the reference scope.",
            )
            print(
                "TLS trust, two owner sessions, access denial, source rights, replay across restart and scoped export: passed.",
                flush=True,
            )
            (s.path / "pause-worker").touch()
            poll(
                lambda: first.call("diagnostics"),
                lambda r: r["workerState"] == "stale",
                secs=30,
            )
            surviving_session = expire_one_session(s, first, other, password)
            name = {
                **loc,
                "id": replay["entityId"],
                "commandId": new_id(),
                "expectedRevision": 1,
                "name": "Checked shelf",
            }
            changed = first.call("locations", "POST", name, expected=(200, 201))
            first.call(
                "locations", "POST", {**name, "commandId": new_id()}, expected=409
            )
            diag = "diagnostics/" + changed["correlationId"]
            require(
                first.call(diag)["jobState"] == "pending",
                "Paused worker reported a completed effect.",
            )
            blocked = first.call(
                "locations",
                "POST",
                {**loc, "commandId": new_id(), "code": "Q-02"},
                expected=(200, 201),
            )
            # An unsupported message must be visible and have no effect on source records.
            s.sql(
                f"UPDATE brickvault.jobs SET payload_version=99 WHERE command_id='{blocked['commandId']}';",
                role="bv_migrator",
            )
            (s.path / "pause-worker").unlink()
            poll(lambda: first.call(diag), lambda r: r["jobState"] == "done")
            poll(lambda: session_lookups(s), lambda rows: rows == surviving_session)
            other.call("workspace", expected=401)
            require(
                any(
                    entry["commandId"] == changed["commandId"]
                    and entry["correlationId"] == changed["correlationId"]
                    for entry in first.call("workspace")["audit"]
                ),
                "Worker recovery lost the surviving session or correlated audit.",
            )
            other.login(password)
            other.call("session", "DELETE", expected=204)
            other.call("workspace", expected=401)
            require(
                session_lookups(s) == surviving_session,
                "API sign-out removed the wrong session or failed to revoke the signed-out session.",
            )
            first.call("workspace")
            print(
                "Expired cookie denied before purge, worker DELETE bounded, restart purged only expired row, active sibling and correlated audit preserved: passed.",
                flush=True,
            )
            poll(
                lambda: first.call("diagnostics/" + blocked["correlationId"]),
                lambda r: r["jobState"] == "blocked",
            )
            require(
                s.sql(
                    f"SELECT count(*) FROM brickvault.job_effects WHERE command_id='{changed['commandId']}';"
                )
                == "1",
                "Duplicate worker effect.",
            )
            require(
                s.sql(
                    f"SELECT count(*) FROM brickvault.job_effects WHERE command_id='{blocked['commandId']}';"
                )
                == "0",
                "Incompatible message applied.",
            )
            expected_failure(
                lambda: s.sql(
                    "CREATE TABLE brickvault.disallowed(i int)", role="bv_api"
                )
            )
            expected_failure(
                lambda: s.sql("SELECT name FROM brickvault.catalog", role="bv_worker")
            )
            print(
                "Worker stopped, stale heartbeat visible, restart and single durable effect, version guard and database permissions: passed.",
                flush=True,
            )
            migration_test(s)
            run_api_tests(s)
            run_workbench_tests(s, "workbench")
            with ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(lambda _: rotate(Instance(s.path)), range(2)))
            # Recreate the state immediately after the committed config flip and before login publication.
            stop(s)
            staged = s.path / "owner-login.next"
            os.replace(s.path / "owner-login.txt", staged)
            start(s)
            require(
                not staged.exists() and (s.path / "owner-login.txt").exists(),
                "Committed rotation did not recover.",
            )
            other.call("workspace", expected=401)
            basic = base64.b64encode(("operator:" + password).encode()).decode()
            other.call(
                "session",
                "POST",
                headers={"Authorization": "Basic " + basic},
                expected=401,
            )
            first = Browser(s)
            first.login((s.path / "owner-login.txt").read_text().splitlines()[1])
            from verify_receiving import qualify_receiving, verify_recovered_receiving

            from verify_transfer import qualify_transfer, verify_restored_transfers

            from verify_register import verify_register
            from verify_counts import qualify_counts, verify_restored_counts
            from verify_holds import qualify_holds, verify_restored_holds
            from verify_losses import qualify_loss, verify_restored_loss
            from verify_timeline import verify_timeline
            from verify_receipt_lots import verify_receipt_lots
            from verify_recounts import qualify_recounts, verify_recovered_recounts
            from verify_quarantine import qualify_quarantine, verify_recovered_quarantine
            from verify_quarantine_losses import qualify_quarantine_losses, verify_recovered_quarantine_losses
            from verify_shortage_closures import qualify_shortage_closure, verify_recovered_closure
            from verify_stock_recoveries import (
                qualify_recoveries, qualify_repopulated_recount,
                verify_recovered_inspections, verify_repopulated_recount,
            )
            from verify_withdrawals import qualify_withdrawals, verify_recovered_withdrawals
            from verify_part_outs import qualify_part_outs, verify_restored_part_outs
            from verify_location_registry import qualify_registry, verify_restored_registry
            from verify_bin_capacity import qualify_capacity, verify_restored_capacity

            receiving = qualify_receiving(s, first, rec["entityId"])
            receiving, transfer = qualify_transfer(first, receiving)
            verify_register(first, transfer)
            counts = qualify_counts(first, rec["entityId"])
            holds = qualify_holds(first, rec["entityId"])
            loss = qualify_loss(first, rec["entityId"])
            timeline = verify_timeline(first, loss)
            lots = verify_receipt_lots(first, receiving, transfer, loss)
            recounts = qualify_recounts(first, rec["entityId"])
            quarantines = qualify_quarantine(first, rec["entityId"])
            attributed_losses = qualify_quarantine_losses(first, rec["entityId"])
            closure = qualify_shortage_closure(first, rec["entityId"])
            withdrawals = qualify_withdrawals(first, rec["entityId"])
            found = qualify_recoveries(first, rec["entityId"])
            repopulated = qualify_repopulated_recount(first, rec["entityId"])
            transformations = qualify_part_outs(first)
            registered_bins = qualify_registry(first, rec["entityId"])
            bin_policies = qualify_capacity(first)
            from verify_offer_price_scale import qualify_offer_price_scale
            qualify_offer_price_scale(first, rec["entityId"])
            poll(lambda: first.call("diagnostics"), lambda r: r["pendingJobs"] == 0)
            before = first.call("workspace")

            def verify_persisted_business(reader):
                after = reader.call("workspace")
                verify_recovered_receiving(reader, receiving)
                verify_restored_transfers(reader, transfer)
                verify_register(reader, transfer)
                verify_restored_counts(reader, counts)
                verify_restored_holds(reader, holds)
                verify_restored_loss(reader, loss)
                require(verify_timeline(reader, loss) == timeline,
                        "Persisted timeline differed from the original count, stock loss or offer and hold history.")
                require(verify_receipt_lots(reader, receiving, transfer, loss) == lots,
                        "Persisted receipt-lot history, costs or positions differed.")
                verify_recovered_recounts(reader, recounts)
                verify_recovered_quarantine(reader, quarantines)
                verify_recovered_quarantine_losses(reader, attributed_losses)
                verify_recovered_closure(reader, closure)
                verify_recovered_withdrawals(reader, withdrawals)
                verify_recovered_inspections(reader, found)
                verify_repopulated_recount(reader, repopulated)
                verify_restored_part_outs(reader, transformations)
                verify_restored_registry(reader, registered_bins)
                verify_restored_capacity(reader, bin_policies)
                require(
                    all(
                        after[k] == before[k] for k in ["locations", "catalog", "audit"]
                    ),
                    "Persisted API records differed from source.",
                )
                require(
                    reader.call("catalog", "POST", catalog, expected=(200, 201))
                    == rec,
                    "Persisted command replay differed.",
                )

            archive = lab / "recovery" / "qualification.age"
            legacy_archive = lab / "recovery" / "prior-grants.age"
            if include_recovery:
                proof = backup(s, archive)
                require(
                    proof["facts"]["catalog"]["rows"] == len(before["catalog"]),
                    "Unicode changed the backup row count.",
                )
                key = lab / "recovery" / (s.config["id"] + ".agekey")
                corrupt = lab / "recovery" / "damaged.age"
                data = archive.read_bytes()
                corrupt.write_bytes(data[:-32])
                expected_failure(lambda: restore(s, corrupt, key, "bv_m2_broken"))
                require(
                    s.sql(
                        "SELECT count(*) FROM pg_database WHERE datname='bv_m2_broken';",
                        "postgres",
                    )
                    == "0",
                    "Corrupt backup created a restore target.",
                )
                wrong = lab / "recovery" / "different.agekey"
                execute([BIN / ("age-keygen" + EXT), "-o", wrong])
                expected_failure(lambda: restore(s, archive, wrong, "bv_m2_broken"))
            legacy_grants_test(s, legacy_archive if include_recovery else None)
            require(
                first.call("workspace")["audit"] == before["audit"],
                "Grant refresh changed the authenticated session or its audit.",
            )
            if include_recovery:
                from verify_offhost import verify_offhost

                verify_offhost(s, lab, port + 3, before, Browser)
            else:
                verify_persisted_business(first)
            stop(s)
            qualify_gateway_error(s)
            from verify_gateway_logs import qualify_gateway_log_privacy

            qualify_gateway_log_privacy(lab, port)
            if include_recovery:
                recipient = s.config["recipient"]
                bad_recipient = recipient[:-1] + ("p" if recipient[-1] != "p" else "q")
                expected_failure(
                    lambda: init(
                        lab / "rejected-guest", None, port + 6, recipient=bad_recipient
                    )
                )
                require(
                    not (lab / "rejected-guest").exists(),
                    "An invalid recipient provisioned guest state.",
                )
                rescue = init(lab / "second-runtime", None, port + 6, recipient=recipient)
                require(
                    rescue.config["recipient"] == recipient
                    and not any(rescue.path.rglob("*.agekey")),
                    "The instance did not retain exclusive external recovery key custody.",
                )
            else:
                rescue = init(lab / "second-runtime", lab / "peer-keys", port + 6)
            qualify_workspace_isolation(rescue, first.lineage, catalog)
            if include_recovery:
                target = "bv_m2_restore_qualified"
                try:
                    rescue.pg_start()
                    began = time.monotonic()
                    restore(rescue, archive, key, target)
                    elapsed = time.monotonic() - began
                    expected_failure(lambda: restore(rescue, archive, key, target))
                    require(
                        rescue.sql("SELECT count(*) FROM brickvault.sessions;", target)
                        == "0",
                        "Restore revived an owner session.",
                    )
                    legacy_target = "bv_m2_restore_prior_grants"
                    restore(rescue, legacy_archive, key, legacy_target)
                    require(
                        rescue.sql(
                            "SELECT count(*) FROM brickvault.sessions;", legacy_target
                        )
                        == "0"
                        and rescue.sql(
                            "SELECT row_security_active('brickvault.sessions');",
                            legacy_target,
                            "bv_worker",
                        )
                        == "t",
                        "Restore of prior grants revived sessions or omitted worker row security.",
                    )
                    # Simulate a target verified by the previous restore tooling before its activation.
                    # Its receipt and checked facts are still valid, but its session grants are older.
                    remove_session_policies(rescue, legacy_target)
                    require(
                        rescue.database != legacy_target
                        and rescue.sql(
                            "SELECT row_security_active('brickvault.sessions');",
                            legacy_target,
                            "bv_worker",
                        )
                        == "f",
                        "Activation fixture did not retain an inactive target with legacy grants.",
                    )
                    execute(
                        [
                            sys.executable,
                            Path(__file__).with_name("manage.py"),
                            "activate",
                            "--state",
                            rescue.path,
                            "--target",
                            legacy_target,
                        ]
                    )
                    rescue = Instance(rescue.path)
                    start(rescue)
                    require(
                        rescue.database == legacy_target
                        and rescue.sql(
                            "SELECT row_security_active('brickvault.sessions');",
                            role="bv_worker",
                        )
                        == "t",
                        "Activation did not harden the previously verified target.",
                    )
                    recovered = Browser(rescue)
                    recovered.call("workspace", expected=401)
                    recovered.login(
                        (rescue.path / "owner-login.txt").read_text().splitlines()[1]
                    )
                    require(
                        recovered.lineage == first.lineage,
                        "Faithful restore lost workspace identity.",
                    )
                    require(
                        len(session_lookups(rescue)) == 1
                        and worker_delete_count(rescue) == "0",
                        "Worker could delete the active session in the previously verified target.",
                    )
                    verify_persisted_business(recovered)
                    print(
                        "Current and prior archives excluded live sessions; activation of a previously verified target hardened worker deletion and preserved sign-in: passed.",
                        flush=True,
                    )

                finally:
                    stop(rescue)
            qualify_guest(rescue, lab)
            peer_label = "restored" if include_recovery else "second instance"
            for label, host in (("source", s), (peer_label, rescue)):
                sensitive_values = {
                    **original_keys,
                    "gateway token": host.config["gateway"],
                    "session key": host.config["session"],
                    "owner password": (host.path / "owner-login.txt").read_text().splitlines()[1],
                    **{f"{role} password": value for role, value in host.config["roles"].items()},
                    "catalog name": known["name"],
                }
                for name in (
                    "api.log",
                    "worker.log",
                    "gateway.log",
                    "postgres.log",
                    "supervisor.log",
                ):
                    log = (host.path / name).read_text(
                        encoding="utf-8", errors="replace"
                    )
                    for category, value in sensitive_values.items():
                        if value in log:
                            raise AssertionError(f"Private {category} found in {label} {name}.")
            if include_recovery:
                print(
                    json.dumps(
                        {
                            "qualification": "passed",
                            "profile": profile,
                            "restoreSeconds": round(elapsed, 2),
                            "restoredRows": {
                                table: v["rows"] for table, v in proof["facts"].items()
                            },
                            "sourceStopped": True,
                            "separateCluster": True,
                            "signaturesMatched": True,
                            "redacted": True,
                        }
                    ),
                    flush=True,
                )
            else:
                print(json.dumps({"qualification": "passed", "profile": profile, "redacted": True}), flush=True)
        finally:
            stop(s)
