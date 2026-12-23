"""Witness one fictional opening position without rewriting stock, holds or costs."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from effect_boundary import assess, capture
from ledger import local_port
from values import require
from verify_batch import Browser, isolated_instance, probe_listener, signed_in, start, stop
from verify_opening_handoff import SHIPPING, command, handoff, inspection, parcel, prepare_parcel
from verify_opening_picks import fresh, sale, setup, submit
from verify_opening_stock import rejects, settle_setup

from verify_add_part import base_request, save
from verify_intake_receiving import purchase

COUNTS = "inventory/opening-counts"


def history(pick):
    return f"inventory/opening-positions/{pick['positionId']}/counts"


def observation(page, quantity):
    p = page["position"]
    return dict(commandId=str(uuid4()), runId=p["runId"], positionId=p["positionId"], locationId=p["locationId"],
                expectedRevision=page["revision"], expectedMovementVersion=page["movementVersion"],
                expectedLocationRevision=page["locationRevision"], expectedQuantity=p["binQuantity"],
                action="observe", confirmedLocationCode=p["binCode"], countedQuantity=quantity,
                reason="Witnessed training count", shortageId=None, witnessId=None)


def closure(page):
    return dict(observation(page, None), action="close", shortageId=page["openShortageId"],
                witnessId=page["events"][0]["id"], reason="Checked the missing training pieces")


def post(client, body, expected=200):
    return client.call(COUNTS, "POST", body, expected=expected)


def mixed(lab):
    owner, path, a, part, pick = setup(lab)
    owner.call("locations/capacities", "POST", dict(commandId=str(uuid4()), expectedRevision=2, locationId=a,
               pieceLimit=7, reason="Space for a separate training receipt"))
    intake = base_request(part, purchase(owner, "Separate receipt", 3), a, "A-01")
    save(owner, dict(intake, quantity=3, reference="Separate training carton"))
    settle_setup(owner)
    sale(lab)
    return owner, path, pick


def verify(lab):
    owner, path, pick = mixed(lab)
    peer = signed_in(Browser, lab)
    route = history(pick)
    before = capture(lab)
    original = owner.call(route)
    position = original["position"]
    require(original["revision"] == original["movementVersion"] == 0 and not original["events"])
    require(position["binQuantity"] == 4 and position["buildQuantity"] == 1 and position["customerQuantity"] == 3 and position["unclaimedQuantity"] == 0)
    require(position["unitCost"] == "0.001" and "countShortageOpen" not in position)
    read = f"inventory/positions?opening=true&locationId={position['locationId']}"
    register = owner.call(read)
    short = observation(original, 2)
    Browser(lab).call(route, expected=401)
    wrong = {"X-Workspace-Id": str(uuid4())}
    owner.call(route, headers=wrong, expected=409)
    owner.call(COUNTS, "POST", short, headers=wrong, expected=409)
    owner.call(history(fresh(pick, positionId=str(uuid4()))), expected=404)
    for query in ("before=1", "before=2", f"before=2&commandId={uuid4()}"):
        owner.call(route + "?" + query, expected=400)
    owner.call(route + f"?commandId={uuid4()}", expected=404)
    for change in (dict(countedQuantity=-1), dict(countedQuantity=None), dict(action="close"),
                   dict(reason=" "), dict(reason="two\nlines"), dict(reason="x"*201), dict(witnessId=str(uuid4()))):
        post(owner, fresh(short, **change), 400)
    for change in (dict(confirmedLocationCode="A-02"), dict(runId=str(uuid4())), dict(locationId=str(uuid4())),
                   dict(expectedRevision=1), dict(expectedQuantity=7), dict(expectedMovementVersion=1),
                   dict(expectedLocationRevision=1)):
        post(owner, fresh(short, **change), 409)
    require(owner.call(route)["revision"] == 0)
    with ThreadPoolExecutor(2) as pool:
        one, two = pool.map(lambda client: post(client, short), (owner, peer))
    require(one == two and one["kind"] == "opening-count" and one["revision"] == 1)
    shortage = one["entityId"]
    require(post(owner, dict(short, countedQuantity=4), 409)["code"] == "command_mismatch")
    require(post(owner, fresh(short), 409)["code"] == "opening_count_stale")
    state = owner.call(route)
    event, = state["events"]
    require(event["openShortageId"] == state["openShortageId"] == event["id"] == shortage)
    require(event["correlationId"] == one["correlationId"] and event["commandId"] == short["commandId"])
    require(state["position"] == dict(position, countShortageOpen=True))
    blocked = owner.call(read)
    require(blocked["rows"] == register["rows"] and blocked["rows"])
    require(blocked["opening"]["rows"] == [state["position"]])
    require(submit(owner, pick, 409)["code"] == "opening_pick_shortage")
    source, = owner.call(path)["sources"]
    require(source["countShortageOpen"] and source["reserved"] == 3 and source["pickable"] == 0)
    queue = owner.call("fulfillment/orders?filter=review")
    require(queue["counts"]["ready"] == 0 and queue["orders"][0]["nextAction"] == "opening-count-review")
    line, = owner.call("fulfillment/orders/501")["lines"]
    require((line["reserved"], line["shortfall"]) == (3, 0))
    require(post(owner, closure(state), 409)["code"] == "opening_count_witness")
    post(owner, observation(state, 4))
    first_exact = closure(owner.call(route))
    post(owner, observation(owner.call(route), 5))
    surplus = owner.call(route)
    require(surplus["position"] == state["position"] and surplus["openShortageId"] == shortage)
    require(post(owner, closure(surplus), 409)["code"] == "opening_count_witness")
    post(owner, observation(surplus, 4))
    exact = owner.call(route)
    require(exact["openShortageId"] == shortage)
    require(submit(owner, fresh(pick), 409)["code"] == "opening_pick_shortage")
    close = closure(exact)
    for change in (dict(witnessId=first_exact["witnessId"]), dict(shortageId=str(uuid4()))):
        require(post(owner, fresh(close, **change), 409)["code"] == "opening_count_witness")
    done = post(owner, close)
    require(done["kind"] == "opening-count-close" and done["revision"] == 5)
    closed = owner.call(route)
    require(closed["openShortageId"] is None and closed["position"] == position)
    require(closed["events"][0]["shortageId"] == shortage and closed["events"][0]["witnessId"] == close["witnessId"])
    require(owner.call(path)["sources"][0]["pickable"] == 3)
    require(owner.call("fulfillment/orders?filter=ready")["orders"][0]["nextAction"] == "opening-pick")
    require(owner.call(read)["opening"]["rows"] == register["opening"]["rows"])
    with ThreadPoolExecutor(2) as pool:
        replies = list(pool.map(lambda client: post(client, observation(closed, 4), (200, 409)), (owner, peer)))
    require(sum(r.get("revision") == 6 for r in replies) == sum(r.get("code") == "opening_count_stale" for r in replies) == 1)
    for rev in range(7, 28):
        require(post(owner, observation(owner.call(route), 4))["revision"] == rev)
    stop(lab)
    start(lab)
    owner = signed_in(Browser, lab)
    require(post(owner, short) == one and post(owner, close) == done)
    newest = owner.call(route)
    require(newest["nextBefore"] == 3 and len(newest["events"]) == 25)
    reopened = post(owner, observation(newest, 0))
    require(owner.call(route)["openShortageId"] == reopened["entityId"] != shortage)
    older = owner.call(route + "?before=3")
    require(not older["nextBefore"] and [row["revision"] for row in older["events"]] == [2, 1])
    require(owner.call(route + "?commandId=" + short["commandId"])["events"] == [event])

    def sql(query):
        return lab.sql(query, lab.database, "bv_migrator")

    # The resolution foreign key blocks a plain truncate before PostgreSQL
    # invokes a statement trigger. Check that edge and the trigger separately.
    require(sql("""
        DO $check$
        BEGIN
            TRUNCATE brickvault.opening_count_events;
            RAISE EXCEPTION 'A resolution must retain its count witness';
        EXCEPTION WHEN feature_not_supported THEN
            NULL;
        END $check$;
        SELECT EXISTS (SELECT FROM pg_constraint
            WHERE contype='f' AND conrelid='brickvault.opening_recount_resolutions'::regclass
            AND confrelid='brickvault.opening_count_events'::regclass)
    """) == "t")
    for statement in ("DELETE FROM brickvault.opening_count_events", "TRUNCATE brickvault.opening_count_events CASCADE",
                      "UPDATE brickvault.opening_count_events SET counted_quantity=0",
                      f"UPDATE brickvault.commands SET revision=1 WHERE command_id='{short['commandId']}'"):
        rejects(sql, statement, "immutable_opening_count")
    after = capture(lab)
    require(after["gates"]["opening_count_events"] == 28 and "opening_count_events" in assess(before, after)["changed"])

    # A label or archive change requires another witness even when no stock moved.
    state = owner.call(route)
    post(owner, observation(state, 4))
    old = closure(owner.call(route))
    owner.call("locations/labels", "POST", dict(commandId=str(uuid4()), locationId=position["locationId"],
               expectedRevision=state["locationRevision"], label="SHELF-LEFT"))
    require(post(owner, old, 409)["code"] == "opening_count_stale")
    require(post(owner, closure(owner.call(route)), 409)["code"] == "opening_count_witness")
    state = owner.call(route)
    owner.call("locations/archives", "POST", dict(commandId=str(uuid4()), locationId=position["locationId"],
               expectedRevision=state["locationRevision"], confirmedLabel="A-01", reason="Training archive",
               expectedPhysicalQuantity=7, expectedPositionCount=2))
    archived = owner.call(route)
    post(owner, dict(observation(archived, 4), confirmedLocationCode="shelf-left"))
    confirmed = owner.call(route)
    require(confirmed["events"][0]["locationCode"] == "SHELF-LEFT")
    post(owner, closure(confirmed))
    require(owner.call(route)["position"] == position)


def movement(lab):
    owner, path, _, _, pick = setup(lab)
    sale(lab)
    peer = signed_in(Browser, lab)
    route = history(pick)
    stale = observation(owner.call(route), 4)
    moved = submit(owner, pick)
    put = fresh(pick, action="inspect-return", pickId=moved["entityId"], expectedVersion=1)
    submit(owner, put)
    require(post(peer, stale, 409)["code"] == "opening_count_stale")
    current = owner.call(route)
    require(current["movementVersion"] == 2 and current["position"]["binQuantity"] == 4)
    # Only one of two competing observations of the same physical balance may win.
    with ThreadPoolExecutor(2) as pool:
        one = pool.submit(submit, owner, fresh(pick, expectedVersion=2), (200, 409))
        two = pool.submit(post, peer, observation(current, 0), (200, 409))
        picked, counted = one.result(), two.result()
    if "code" in picked:
        require(picked["code"] == "opening_pick_shortage" and counted["revision"] == 1)
        require(owner.call(route)["movementVersion"] == 2 and owner.call(path)["version"] == 2)
        post(owner, observation(owner.call(route), 4))
        post(owner, closure(owner.call(route)))
        picked = submit(owner, fresh(pick, expectedVersion=2))
    else:
        require(counted["code"] == "opening_count_stale" and owner.call(route)["revision"] == 0)
    # The remaining pieces need review. An inspected return is still allowed
    # and invalidates the matching count that preceded it.
    post(owner, observation(owner.call(route), 1))
    require(owner.call("fulfillment/orders?filter=ready")["orders"][0]["nextAction"] == "opening-pack")
    post(owner, observation(owner.call(route), 2))
    old = closure(owner.call(route))
    submit(owner, fresh(put, pickId=picked["entityId"], expectedVersion=3))
    require(post(peer, old, 409)["code"] == "opening_count_stale")
    require(post(peer, closure(owner.call(route)), 409)["code"] == "opening_count_witness")
    post(owner, observation(owner.call(route), 4))
    post(owner, closure(owner.call(route)))
    require(owner.call(path)["sources"][0]["pickable"] == 3)

    # A new bin dispute must not strand pieces already outside that bin.
    picked = submit(owner, fresh(pick, expectedVersion=4))
    short = post(owner, observation(owner.call(route), 1))
    box = parcel(owner, command(pick, picked, quantity=2))["entityId"]
    order = "fulfillment/orders/501"
    require(owner.call(order)["order"]["nextAction"] == "opening-packed")
    prepare_parcel(owner, 501, box, tracking_number="TRAIN-COUNT")
    require(owner.call(order)["order"]["nextAction"] == "opening-handoff")
    handoff(owner, inspection(owner.call(SHIPPING), box))
    require(owner.call(order)["order"]["nextAction"] == "opening-count-review")
    remaining = owner.call(route)
    require(remaining["openShortageId"] == short["entityId"])
    require(remaining["position"]["binQuantity"] == 2 and remaining["position"]["shippedQuantity"] == 2)
    require(remaining["position"]["shippedItemCost"] == "0.002")
    require(owner.call(path)["sources"][0]["pickable"] == 0)


def workbench(lab):
    from verify import run_workbench_tests

    owner, path, pick = mixed(lab)
    page = owner.call(history(pick))
    owner.call("locations/labels", "POST", dict(commandId=str(uuid4()), locationId=page["position"]["locationId"],
               expectedRevision=page["locationRevision"], label="SHELF-LEFT"))
    run_workbench_tests(lab, "opening-counts")
    page = owner.call(history(pick))
    require([e["action"] for e in page["events"]] == ["close", "observe", "observe"])
    require(page["openShortageId"] is None and owner.call(path)["sources"][0]["pickable"] == 3)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--workbench", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="bv-m8-counts-") as root:
        for exercise in ((workbench,) if args.workbench else (verify, movement)):
            with isolated_instance(Path(root), exercise.__name__, local_port(probe_listener)) as instance:
                exercise(instance)
    print("Opening counts Workbench workflow verified." if args.workbench else
          "Opening counts, shortage review, concurrent picks and exact receipts verified.")
