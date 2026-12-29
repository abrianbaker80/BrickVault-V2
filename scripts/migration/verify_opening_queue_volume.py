"""Check opening SQL equivalence and time the signed-in order queue in an isolated fictional lab."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from verify_opening_valuation_volume import (Browser, isolated_instance, local_port, populate,
                                             probe_listener, require, ship, signed_in)


MIGRATIONS = Path(__file__).resolve().parents[2] / "src" / "BrickVault.Api" / "Migrations"


def prior_queries():
    source = (MIGRATIONS / "046_opening_picks.sql").read_text(encoding="utf-8")

    def definition(name):
        start = f"\nCREATE VIEW brickvault.{name} AS\n"
        end = f";\nREVOKE ALL ON brickvault.{name} FROM PUBLIC;\n"
        if source.count(start) != 1 or source.count(end) != 1:
            raise ValueError(f"Expected unique schema 46 delimiters for {name}.")
        query, separator, _ = source.split(start)[1].partition(end)
        if not separator:
            raise ValueError(f"Missing schema 46 terminator for {name}.")
        if not query.strip() or ";" in query:
            raise ValueError(f"Expected one schema 46 query for {name}.")
        return query

    scopes = definition("opening_stock_scopes")
    picks = definition("opening_pick_sources")
    # The historical pick definition must also read its historical roster.
    join = "JOIN brickvault.opening_stock_scopes s USING (run_id,position_id)"
    if picks.count(join) != 1 or picks.count("brickvault.opening_stock_scopes") != 1:
        raise ValueError("Expected the original schema 46 stock scope join.")
    return scopes, picks.replace(join, f"JOIN ({scopes}) s USING (run_id,position_id)")


def comparison(previous, current, controls):
    return f"""
        WITH prior AS MATERIALIZED ({previous}), installed AS MATERIALIZED ({current}),
        differences AS (
            (SELECT * FROM prior EXCEPT ALL SELECT * FROM installed)
            UNION ALL
            (SELECT * FROM installed EXCEPT ALL SELECT * FROM prior)
        )
        SELECT (SELECT count(*) FROM differences), {controls} FROM installed;
    """


def compare_views(lab):
    scopes, picks = prior_queries()
    current_scopes = "SELECT * FROM brickvault.opening_stock_scopes"
    current_picks = "SELECT * FROM brickvault.opening_pick_sources"
    checks = [
        comparison(scopes, current_scopes, "count(*),count(DISTINCT (run_id,position_id)),sum(quantity)"),
        comparison(picks, current_picks, "count(*),count(DISTINCT order_id),count(DISTINCT remote_order),sum(reserved)"),
        """SELECT sum(reserved),sum(in_bin),sum(loose),sum(packed),sum(shipped)
           FROM brickvault.opening_pack_sources;"""
    ]
    # The original SQL reads raw admission records under the lab migrator.
    # The API checks use the ordinary signed-in owner.
    plans = [f"EXPLAIN (ANALYZE, TIMING OFF, FORMAT JSON) {query};"
             for query in (scopes, current_scopes, picks, current_picks)]
    statements = "\n\\echo view-boundary\n".join(checks + plans)
    output = lab.sql(f"BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n{statements}\nCOMMIT;",
                     lab.database, "bv_migrator")
    roster, claims, balances, *results = output.split("\nview-boundary\n")
    require(roster == "0|2000|2000|31920")
    require(claims == "0|60|60|60|120")
    require(balances == "118|118|0|0|2")
    return [json.loads(result)[0]["Execution Time"] for result in results]


def check_api(owner):
    totals = {}

    def read(group, path):
        started = monotonic()
        data = owner.call("fulfillment/orders" + path)
        totals[group] = totals.get(group, 0) + (monotonic() - started) * 1000
        return data

    queue = read("queue", "?filter=all&limit=60")
    require(queue["counts"] == dict(all=60, ready=60, review=0, shortage=0, pickup=0, closed=0))
    require(queue["nextBefore"] is None and [r["orderId"] for r in queue["orders"]] ==
            [str(number) for number in range(80100, 80040, -1)])
    for row in queue["orders"]:
        require((row["revision"], row["providerStatus"], row["shortage"], row["review"]) == (1, "PAID", 0, False))
        require(row["nextAction"] == ("opening-dispatch" if row["orderId"] == "80041" else "opening-pick"))

    for item in (41, 42):
        handed = item == 41
        number = str(80000 + item)
        prefix = f"/{number}/"
        custody = read("custody", prefix + "custody")
        shipping = read("shipping", prefix + "shipping")
        dispatch = read("dispatch", prefix + "dispatch")
        opening = custody["opening"]
        require(custody["orderId"] == opening["remoteOrder"] == shipping["orderId"] == number)
        require(custody["orderRevision"] == opening["orderRevision"] == shipping["revision"] == 1)
        require(not custody["sources"] and not custody["events"] and not custody["balances"])
        require(opening["version"] == shipping["openingVersion"] == (3 if handed else 0))
        require(opening["parcels"] == shipping["openingParcels"] and shipping["openingStock"])
        require(shipping["shippingEligible"] is (not handed) and not dispatch["events"])
        source, = opening["sources"]
        require((source["itemNumber"], source["binCode"], source["unitCostUsd"], source["status"]) ==
                (f"Training-{item}", f"B-{item:04d}", "0.001", "ready"))
        require(source["inTote"] == source["packed"] == 0)
        require(source["reserved"] == source["pickable"] == (0 if handed else 2))
        require(source["shipped"] == (2 if handed else 0))
        if handed:
            require(opening["shipmentAction"] == "opening-dispatch" and not shipping["pickLines"])
            require([e["action"] for e in opening["events"]] == ["pick", "pack"])
            parcel, = opening["parcels"]
            require(parcel["handoffId"] and parcel["quantity"] == 2 and parcel["trackingNumber"])
            steps = dispatch["steps"]
            require([s["kind"] for s in steps] == ["tracking", "status", "drive-thru"])
            require(all(s["state"] == "pending" and s["handoffId"] == parcel["handoffId"] and
                        s["parcelId"] == parcel["id"] for s in steps))
            require(steps[0]["trackingNumber"] == parcel["trackingNumber"])
        else:
            require(opening["shipmentAction"] is None and not opening["events"] and not opening["parcels"])
            require(not dispatch["steps"] and not shipping["parcels"] and not shipping["documents"])
            line, = shipping["pickLines"]
            require((line["lotId"], line["positionId"], line["quantity"]) == ("90042", source["positionId"], 2))
    return totals


def verify(lab):
    populate(lab)
    owner = signed_in(Browser, lab)
    ship(lab, owner)
    totals = check_api(owner)
    old_scope, new_scope, old_pick, new_pick = compare_views(lab)
    print(f"Fictional opening views verified for 2,000 positions and 60 orders. "
          f"Scope query {old_scope:.1f} ms before and {new_scope:.1f} ms installed. "
          f"Pick query {old_pick:.1f} ms before and {new_pick:.1f} ms installed.")
    print(f"Signed-in queue {totals['queue']:.1f} ms. Two-order totals in ms for custody {totals['custody']:.1f}, "
          f"shipping {totals['shipping']:.1f} and dispatch {totals['dispatch']:.1f}.")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="bv-m8-queue-volume-") as root:
        with isolated_instance(Path(root), "queue-volume", local_port(probe_listener)) as instance:
            verify(instance)
