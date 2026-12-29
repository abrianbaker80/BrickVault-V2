"""Exercise a mixed recount with sealed fictional openings and an independent receipt."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from effect_boundary import assess, capture
from ledger import local_port
from values import require
from verify_batch import Browser, isolated_instance, probe_listener, signed_in, start, stop
from verify_opening_counts import closure, history, mixed, observation, post
from verify_opening_picks import fresh, sale, setup, submit
from verify_opening_stock import rejects
from verify_recounts import read_rows

PREVIEWS = "inventory/recounts/previews"
BATCHES = "inventory/recounts/batches"
QUEUE = "inventory/recounts/queue"


def request(*selected, **filters):
    return dict(previewId=str(uuid4()), includeOpening=True, scope="selected" if selected else "matching",
                positionIds=list(selected), **dict(dict(q=None, itemType=None, locationId=None), **filters))


def preview(owner, body):
    return owner.call(PREVIEWS, "POST", body)


def confirm(owner, page):
    return owner.call(BATCHES, "POST", dict(previewId=page["previewId"], commandId=str(uuid4())))["entityId"]


def outcomes(owner, batch):
    return {r["target"]["positionId"]: r for r in read_rows(owner, BATCHES + "/" + batch)}


def verify(lab):
    owner, path, pick = mixed(lab)
    peer = signed_in(Browser, lab)
    opening = pick["positionId"]
    state = owner.call(history(pick))
    a = state["position"]["locationId"]
    register = owner.call("inventory/positions?opening=true")
    receipt = register["rows"][0]["layer"]["placementId"]
    other, = [p["positionId"] for p in register["opening"]["rows"] if p["positionId"] != opening]
    baseline = capture(lab)
    original = request()
    wrong = {"X-Workspace-Id": str(uuid4())}
    owner.call(PREVIEWS, "POST", original, headers=wrong, expected=409)
    owner.call(PREVIEWS, "POST", request(opening, opening), expected=400)
    owner.call(PREVIEWS, "POST", dict(original, includeOpening=False), expected=409)
    # Two simultaneous requests for the same ID see one immutable mixed snapshot.
    with ThreadPoolExecutor(2) as pool:
        first, retry = pool.map(lambda client: preview(client, original), (owner, peer))
    require(first == retry and first["total"] == 3 and first["complete"])
    page = PREVIEWS + "/" + first["previewId"]
    for headers in (wrong, {"X-Workspace-Id": ""}):
        owner.call(page, headers=headers, expected=409)
    require(read_rows(owner, page) == first["rows"])
    require([row["positionId"] for row in first["rows"]] == sorted([receipt, opening, other]))
    require(owner.call(PREVIEWS, "POST", dict(original, includeOpening=False), expected=409)["code"]
            == "recount_preview_mismatch")
    targets = {r["positionId"]: r for r in first["rows"]}
    item = targets[opening]
    require(item["quantity"] == 4 and item["locationId"] == a and item["locationCode"] == "A-01")
    require(item["opening"] == dict(runId=pick["runId"], inventoryId="999", itemNumber="Fiction-1",
                                    colorId=2, condition="U", countRevision=0, movementVersion=0))
    require(all(item[key] is None for key in ("purchaseId", "purchaseReference", "purchaseRevision", "deliveryReference")))
    require("opening" not in targets[receipt] and targets[receipt]["quantity"] == 3)
    for filters, ids in ((dict(locationId=a), [opening, receipt]), (dict(q="999"), [opening, other]),
                         (dict(itemType="part", q="Training plate"), [opening, other, receipt]),
                         (dict(q="Separate receipt"), [receipt]), (dict(q="A-02"), [other]),
                         (dict(q=other), [other]), (dict(itemType="set"), [])):
        matches = preview(owner, request(**filters))
        require(matches["rows"] == [targets[k] for k in sorted(ids)])
    unknown = str(uuid4())
    selected = request(unknown, opening, receipt)
    checked = preview(owner, selected)
    require(preview(owner, dict(selected, positionIds=list(reversed(selected["positionIds"])))) == checked)
    require([row["positionId"] for row in checked["rows"]] == sorted([opening, unknown, receipt]))
    require(not read_rows(owner, QUEUE))
    # A count predating confirmation cannot satisfy a later task.
    post(owner, observation(state, 4))
    require(preview(owner, original) == first)
    stale = outcomes(owner, confirm(owner, checked))
    require(stale[opening]["outcome"] == "changed" and stale[unknown]["outcome"] == "unavailable")
    require(stale[receipt]["outcome"] == "queued")
    current = preview(owner, request(receipt, opening))
    command = dict(commandId=str(uuid4()), previewId=current["previewId"])
    with ThreadPoolExecutor(2) as pool:
        left, right = pool.map(lambda client: client.call(BATCHES, "POST", command), (owner, peer))
    batch = left["entityId"]
    require(left == right and batch == current["previewId"])
    owner.call(BATCHES, "POST", fresh(command), expected=409)
    owner.call(BATCHES, "POST", dict(command, previewId=original["previewId"]), expected=409)
    for route in (QUEUE, BATCHES + "/" + batch, BATCHES):
        owner.call(route, headers=wrong, expected=409)
    tasks = outcomes(owner, batch)
    require(tasks[opening]["outcome"] == "queued" and tasks[receipt]["outcome"] == "already-queued")
    require(tasks[opening]["target"]["opening"]["countRevision"] == 1)
    alias = confirm(owner, preview(owner, request(opening)))
    require(outcomes(owner, alias)[opening]["queueBatchId"] == batch)
    require([r["target"]["positionId"] for r in read_rows(owner, QUEUE)] == sorted([receipt, opening]))
    observed = post(owner, observation(owner.call(history(pick)), 2))
    require(submit(owner, pick, 409)["code"] == "opening_pick_shortage")
    # A closure is not a witnessed count. A prior queued witness always keeps its own receipt.
    post(owner, observation(owner.call(history(pick)), 4))
    after = confirm(owner, preview(owner, request(opening)))
    post(owner, closure(owner.call(history(pick))))
    require(outcomes(owner, after)[opening]["taskState"] == "pending")
    later = post(owner, observation(owner.call(history(pick)), 4))
    require(outcomes(owner, after)[opening]["observationId"] == later["entityId"])
    stop(lab)
    start(lab)
    owner = signed_in(Browser, lab)
    require(owner.call(BATCHES, "POST", command) == left)
    require(owner.call(page) == first)
    for key in (batch, alias):
        row = outcomes(owner, key)[opening]
        require(row["taskState"] == "witnessed" and row["observationId"] == observed["entityId"])
        require(row["observationCommandId"] == observed["commandId"])
        event, = owner.call(history(pick) + "?commandId=" + row["observationCommandId"])["events"]
        require(event["countedQuantity"] == 2 and event["id"] == row["observationId"])
    remaining, = read_rows(owner, QUEUE)
    require(remaining["target"] == targets[receipt] and remaining["available"])
    require(owner.call(path)["sources"][0]["pickable"] == 3)
    require(owner.call(history(pick))["position"] == state["position"])
    final = capture(lab)
    require(final["gates"]["opening_recount_resolutions"] == 2)
    require({"opening_recount_resolutions", "opening_recount_targets"} <= set(assess(baseline, final)["changed"]))

    def sql(query):
        return lab.sql(query, lab.database, "bv_migrator")

    for table in ("opening_recount_targets", "opening_recount_resolutions"):
        for change in ("UPDATE brickvault.{} SET position_id=position_id", "DELETE FROM brickvault.{}",
                       "TRUNCATE brickvault.{} CASCADE"):
            rejects(sql, change.format(table), "immutable_opening_recount")


def movement(lab):
    owner, _, _, _, pick = setup(lab, hold=False)
    sale(lab)
    key = pick["positionId"]
    stale = preview(owner, request(key))
    batch = confirm(owner, preview(owner, request(key)))
    moved = submit(owner, fresh(pick, quantity=3))
    empty = preview(owner, request(q=key))
    require(empty["total"] == 1 and empty["rows"][0]["quantity"] == 0)
    require(outcomes(owner, confirm(owner, empty))[key]["outcome"] == "unavailable")
    require(not read_rows(owner, QUEUE))
    submit(owner, fresh(pick, action="inspect-return", pickId=moved["entityId"], expectedVersion=1, quantity=3))
    require(outcomes(owner, confirm(owner, stale))[key]["outcome"] == "changed")
    # A bin that emptied first remains depleted even after the quantity returns.
    require(outcomes(owner, batch)[key]["taskState"] == "depleted" and not read_rows(owner, QUEUE))
    peer = signed_in(Browser, lab)
    pair = [preview(owner, request(key)), preview(peer, request(key))]
    with ThreadPoolExecutor(2) as pool:
        ids = list(pool.map(confirm, (owner, peer), pair))
    require(sorted(outcomes(owner, bid)[key]["outcome"] for bid in ids) == ["already-queued", "queued"])
    require(len(read_rows(owner, QUEUE)) == 1)
    proof = post(owner, observation(owner.call(history(pick)), 3))
    for bid in ids:
        require(outcomes(owner, bid)[key]["observationId"] == proof["entityId"])
    require(outcomes(owner, batch)[key]["taskState"] == "depleted")
    require(not read_rows(owner, QUEUE))
    # The count either precedes confirmation or fulfills the new task. It must
    # never leave the queue waiting on a witness that has already committed.
    waiting = preview(owner, request(key))
    count = observation(owner.call(history(pick)), 3)
    with ThreadPoolExecutor(2) as pool:
        job = pool.submit(confirm, owner, waiting)
        result = post(peer, count)
        row = outcomes(owner, job.result())[key]
    require(row["outcome"] == "changed" or (row["outcome"] == "queued" and
            row["taskState"] == "witnessed" and row["observationId"] == result["entityId"]))
    require(not read_rows(owner, QUEUE))


def workbench(lab):
    from verify import run_workbench_tests

    owner, _, pick = mixed(lab)
    run_workbench_tests(lab, "opening-recounts")
    receipt, = read_rows(owner, QUEUE)
    require(receipt["target"]["purchaseId"] and "opening" not in receipt["target"])
    require(owner.call(history(pick))["revision"] == 1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--workbench", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="bv-m8-recounts-") as root:
        for exercise in ((workbench,) if args.workbench else (verify, movement)):
            with isolated_instance(Path(root), exercise.__name__, local_port(probe_listener)) as instance:
                exercise(instance)
    print("Opening recounts Workbench workflow verified." if args.workbench else
          "Mixed recount previews, queue races, exact witnesses and permanent depletion verified.")
