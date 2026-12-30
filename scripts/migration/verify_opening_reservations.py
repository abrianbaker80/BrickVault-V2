"""Protect unclaimed opening stock for a new buyer in an isolated fictional store."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import subprocess
from time import monotonic, sleep
from uuid import uuid4

import verify_opening_freeze as freeze
from instance import EXT, NO_WINDOW, PG_BIN
from opening_stock import admit
from verify_opening_counts import closure, history, observation, post
from verify_opening_stock import project_route, rejects, settle_setup
from values import require

RESERVE = "fulfillment/opening-reservations"
ORDER = "fulfillment/orders/502"


def session(lab, role):
    return subprocess.Popen([PG_BIN / ("psql" + EXT), "-X", "-qAt", "--set", "ON_ERROR_STOP=1",
                             "-d", lab.database], env=lab.sql_env(role), stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, text=True, creationflags=NO_WINDOW)


def paused_admission(lab, run, digest):
    # Stall admission on the binding lock. Discovery must already be
    # excluded, even before the new admission becomes visible to readers.
    with session(lab, "bv_migrator") as sql:
        sql.stdin.write("BEGIN; SELECT pg_backend_pid() FROM pg_advisory_xact_lock(471139,66);\n")
        sql.stdin.flush()
        pid = int(sql.stdout.readline())
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(admit, lab, run, digest)
            try:
                end = monotonic() + 8
                while lab.sql(f"""SELECT EXISTS(SELECT FROM pg_locks WHERE locktype='advisory'
                          AND classid=471139 AND objid=66 AND NOT granted AND {pid}=ANY(pg_blocking_pids(pid)))""",
                              lab.database) != "t":
                    require(not future.done() and monotonic() < end)
                    sleep(.04)
                require(lab.sql("SELECT pg_try_advisory_xact_lock(471139,64)", lab.database) == "f")
            finally:
                sql.stdin.write("ROLLBACK;\n")
                sql.stdin.close()
                require(sql.wait(timeout=5) == 0)
            future.result(timeout=10)


def prepare(lab):
    owner, _, _, part, pick = freeze.setup(lab, admit_stock=paused_admission)
    orders = freeze.SimulatedOrders()
    orders.filed.clear()
    freeze.record(orders, 501, 1, 3, filed=False)
    freeze.record(orders, 502, 1, 1, filed=True)
    market = freeze.Market()
    lot = freeze.provider_lot(999, "Fiction-1", "Fictional plate", "Training", 1, "4.0000", "Y")
    lot["item"]["type"] = "PART"
    lot.update(provider_scope="Y", color_id=2, completeness=None)
    market.lots = {999: lot}
    return owner, pick, orders, market, part


def passes(lab, owner, orders, market, *, first=False):
    with freeze.running_simulator(orders) as port, freeze.simulator(market) as inventory_port:
        for step in range(2):
            freeze.discover(lab, owner, orders, port, filed=True)
            if step or not first:
                require(not owner.call(ORDER)["reservationChoices"])
            for number, units in ((502, 1), (501, 3)):
                freeze.read_order(lab, owner, orders, port, number, 1, units,
                                  "accepted" if first and step == 0 else "unchanged")
                require(not owner.call(ORDER)["reservationChoices"])
            freeze.listing(lab, owner, market, inventory_port, 1)
            if not step:
                require(not owner.call(ORDER)["reservationChoices"])
    require(all(row[0] == "GET" for row in orders.requests + market.requests))
    page = owner.call(ORDER)
    require(page["protection"] is None)
    choice, = page["reservationChoices"]
    review, = page["openingDemandReviews"]
    require((choice["orderId"], choice["inventoryId"], choice["quantity"]) == ("502", "999", 1))
    require(choice["positionId"] == review["positions"][1]["positionId"])
    require((review["incrementalQuantity"], review["eligibleUnclaimedQuantity"], review["shortfall"]) == (1, 1, 0))
    return choice


def send(client, choice, expected=200):
    return client.call(RESERVE, "POST", choice, expected=expected)


def stale(client, choice):
    require(send(client, dict(choice, commandId=str(uuid4())), 409)["code"] == "opening_reservation_stale")


def competing_hint(lab, client, choice, commit):
    # Signal after the hint row has been inserted. Establish that Save is
    # really blocked before committing or rolling back the competing writer.
    with session(lab, "bv_worker") as sql:
        sql.stdin.write(f"""BEGIN;
            INSERT INTO brickvault.sim_order_collection_hints(id,order_id) VALUES ('{uuid4()}',502);
            SELECT pg_backend_pid();
            """)
        sql.stdin.flush()
        pid = int(sql.stdout.readline())
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(send, client, dict(choice, commandId=str(uuid4())), (200, 409))
            try:
                end = monotonic() + 6
                while lab.sql(f"SELECT EXISTS(SELECT FROM pg_stat_activity WHERE {pid}=ANY(pg_blocking_pids(pid)))",
                              lab.database) != "t":
                    require(not future.done() and monotonic() < end)
                    sleep(.04)
            finally:
                sql.stdin.write("COMMIT;\n" if commit else "ROLLBACK;\n")
                sql.stdin.close()
                require(sql.wait(timeout=5) == 0)
            return future.result(timeout=10)


def verify_saved(lab, client, pick, key):
    page = client.call(ORDER)
    held = page["protection"]
    require(held["commandId"] == key and held["inventoryId"] == "999" and held["quantity"] == 1)
    require(held["binCode"] == "A-02" and held["orderRevision"] == 1)
    events = [event for event in page["timeline"] if event["outcome"] == "opening-reserved"]
    require(len(events) == 1 and events[0]["id"] == key and events[0]["revision"] == 1)
    require(page["order"]["nextAction"] == "opening-protected" and page["order"]["review"])
    require(page["reservationChoices"] == [] and page["openingReservations"] ==
            [dict(inventoryId="999", reserved=1, inBin=1, inTote=0, packed=0, shipped=0)])
    require(client.call("marketplace/orders/502/customer-demand")["protection"] == held)
    require(client.call(ORDER + "/custody")["protectedOpening"])
    shipping = client.call(ORDER + "/shipping")
    require(shipping["protectedOpening"] and not shipping["shippingEligible"] and shipping["destination"] is None)
    require(not shipping["pickLines"] and not shipping["parcels"] and not shipping["documents"])
    require(client.call(ORDER + "/dispatch") == dict(steps=[], events=[]))
    require(client.call("fulfillment/commands/" + key)["kind"] == "fulfillment-opening-reservation")
    freeze.check_position_export(client, pick, {"A-01": (4, 3, 1), "A-02": (1, 1, 0)})
    today = freeze.day()
    rows = freeze.report(client, today, today)["openingInventory"]
    require(sum(Decimal(r["remainingItemCost"]) for r in rows) == Decimal("0.005"))
    require([sum(p[key] for p in rows) for key in ("customerQuantity", "buildQuantity", "unclaimedQuantity")] == [4, 1, 0])
    require(freeze.capture(lab)["gates"]["opening_reservations"] == 1)


def verify(lab, workbench):
    owner, pick, orders, market, part = prepare(lab)
    if not workbench:
        project = project_route(owner, part)
        settle_setup(owner)
        # The opening claim has no current provider observation yet.
        require(all(r["demandReview"] for r in owner.call(project)["rows"]))
    choice = passes(lab, owner, orders, market, first=True)
    freeze.stock(owner, pick)
    if workbench:
        from verify import run_workbench_tests
        run_workbench_tests(lab, "opening-reservations")
        key = owner.call(ORDER)["protection"]["commandId"]
        verify_saved(lab, owner, pick, key)
        return

    rows = owner.call(project)["rows"]
    require(len(rows) == 2 and all(r["demandReview"] for r in rows))
    for change in (dict(orderId="501"), dict(quantity=2), dict(inventoryId="998"), dict(positionId=pick["positionId"]),
                   dict(reviewToken="A" * 64)):
        stale(owner, dict(choice, **change))
    route = history(choice)
    post(owner, observation(owner.call(route), 0))
    counted, = [r["position"] for r in owner.call(project)["rows"] if r["position"].get("countShortageOpen")]
    require(counted["positionId"] == choice["positionId"])
    require(not owner.call(ORDER)["reservationChoices"])
    stale(owner, choice)
    post(owner, observation(owner.call(route), 1))
    require(not owner.call(ORDER)["reservationChoices"])
    post(owner, closure(owner.call(route)))
    require(not any(r["position"].get("countShortageOpen") for r in owner.call(project)["rows"]))
    stale(owner, choice)
    current, = owner.call(ORDER)["reservationChoices"]
    require(competing_hint(lab, owner, current, True)["code"] == "opening_reservation_stale")
    require(not owner.call(ORDER)["reservationChoices"])
    latest = passes(lab, owner, orders, market)
    stale(owner, current)
    before = freeze.capture(lab)
    # Pin a real older snapshot before the save commits. It cannot see
    # the reservation, even after taking the same serialization lock.
    parcel = f"INSERT INTO brickvault.fulfillment_parcels VALUES ('{uuid4()}',502,'ONE','Test parcel')"
    with session(lab, "bv_api") as sql:
        sql.stdin.write("BEGIN ISOLATION LEVEL REPEATABLE READ; SELECT count(*) FROM brickvault.opening_reservations;\n")
        sql.stdin.flush()
        require(sql.stdout.readline().strip() == "0")
        saved = competing_hint(lab, owner, latest, False)
        output, _ = sql.communicate(f"""
            SELECT count(*) FROM brickvault.opening_reservations;
            DO $check$ DECLARE label text;
            BEGIN
                {parcel};
                RAISE EXCEPTION 'Old snapshot permitted a parcel';
            EXCEPTION WHEN check_violation THEN
                GET STACKED DIAGNOSTICS label = CONSTRAINT_NAME;
                IF label IS DISTINCT FROM 'opening_reservation_stale' THEN RAISE; END IF;
            END $check$;
            ROLLBACK;
        """, timeout=10)
        require(sql.returncode == 0 and output.strip() == "0")
    key = saved["commandId"]
    body = dict(latest, commandId=key)
    require(send(owner, body) == saved and saved["kind"] == "fulfillment-opening-reservation")
    require(send(owner, dict(body, quantity=2), 409)["code"] == "command_mismatch")
    stale(owner, latest)
    verify_saved(lab, owner, pick, key)
    rows = owner.call(project)["rows"]
    require(len(rows) == 2 and not any(r["demandReview"] for r in rows))
    require(sum(r["position"]["customerQuantity"] for r in rows) == 4)
    after = freeze.capture(lab)
    change = freeze.assess(before, after)
    require(change["branch"] == "preserve" and "opening_reservations" in change["changed"])
    require(set(change["changed"]) == {"commands", "audit", "opening_reservations"})
    unchanged = freeze.assess(after, freeze.capture(lab))
    require(unchanged["branch"] == "preserve" and not unchanged["changed"] and
            unchanged["reasons"] == ["baseline_not_clear", "current_not_clear"])

    def sql(statement):
        return lab.sql(statement, lab.database, "bv_migrator")

    rejects(sql, parcel, "opening_reservation_protected")
    for statement in ("DELETE FROM brickvault.opening_reservations", "TRUNCATE brickvault.opening_reservations",
                      "UPDATE brickvault.opening_reservations SET quantity=2",
                      f"UPDATE brickvault.commands SET revision=2 WHERE command_id='{key}'"):
        rejects(sql, statement, "immutable_opening_reservation")

    freeze.stop(lab)
    freeze.start(lab)
    owner = freeze.signed_in(freeze.Browser, lab)
    require(send(owner, body) == saved)
    verify_saved(lab, owner, pick, key)

    # A new hint invalidates the evidence for suppressing the warning, even
    # when the immutable reservation and the last accepted revision still agree.
    lab.sql(f"INSERT INTO brickvault.sim_order_collection_hints(id,order_id) VALUES ('{uuid4()}',502)",
            lab.database, "bv_worker")
    flagged = owner.call(project)["rows"]
    require(len(flagged) == 2 and all(r["demandReview"] for r in flagged))
    require(sum(r["position"]["customerQuantity"] for r in flagged) == 4)
    with freeze.running_simulator(orders) as port:
        require(freeze.collect(lab, port, order_id=502)["status"] == "unchanged")
    require(not any(r["demandReview"] for r in owner.call(project)["rows"]))

    # Removing the opening line must not expose an ordinary fulfillment path.
    for version, status in ((2, "PAID"), (3, "CANCELLED")):
        header, items = freeze.order_documents(502)
        for doc in (header, items):
            doc["meta"].update(simulator_batch_count=1, simulator_revision=version)
        header["data"].update(unique_count=1, total_count=1, status=status)
        header["data"]["cost"]["subtotal"] = "4.0000"
        items["data"] = [[dict(freeze.opening_line(1), inventory_id=998)]]
        orders.set_documents(502, header, items)
        with freeze.running_simulator(orders) as port:
            result = freeze.collect(lab, port, order_id=502)
        require((result["status"], result["revision"]) == ("accepted", version))
        verify_saved(lab, owner, pick, key)
        require(owner.call(ORDER)["lines"][0]["reserved"] == 0)
        require(all(r["demandReview"] for r in owner.call(project)["rows"]))
    require(all(row[0] == "GET" for row in orders.requests + market.requests))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--workbench", action="store_true")
    args = parser.parse_args()
    with freeze.TemporaryDirectory(prefix="bv-m8-reservations-") as root:
        with freeze.isolated_instance(freeze.Path(root), "reserve", freeze.local_port(freeze.probe_listener)) as instance:
            verify(instance, args.workbench)
    print("Opening reservation browser verified." if args.workbench else
          "Opening reservation protected across fresh reads, competing hints, restart, changed lines and cancellation.")
