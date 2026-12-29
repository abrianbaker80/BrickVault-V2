"""Run opening ledger qualification in an empty, disposable foundation."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from decimal import Decimal

from examples import example, history_and_pending, reloaded_shipments
from ledger import _apply, _apply_with_custody, _transaction, rehearsal_cluster
from opening import TABLES, opening_plan, receipt
from shipment_links import ShipmentReview
from snapshot import digest, encode
from values import require
from verify_fulfillment_basis import verify_fulfillment_basis
from verify_opening_cost import verify_declared_cost, verify_durable_cost
from verify_opening_custody import verify_custody
from verify_pair import verify_pair
from verify_volume import verify_volume


def rejected(action):
    try:
        action()
    except RuntimeError as error:
        # Instance.sql redacts statements, paths and diagnostics by design.
        require("psql" in str(error) and "failed" in str(error))
        return
    raise AssertionError("database accepted a prohibited operation")


def sql_check(lab, database, query):
    return lab.sql(query, database, "bv_migrator")


def check_empty(lab, database):
    counts = [f"(SELECT count(*) FROM brickvault.opening_{table})" for table in TABLES]
    require(sql_check(lab, database, "SELECT " + "+".join(counts)) == "0")


def verify():
    data = [encode(example(interrupted=value)).encode() for value in (False, True)]
    ordinary, interrupted = [opening_plan(raw) for raw in data]
    with rehearsal_cluster() as lab:
        first = lab.database
        # Check rollback on a late failure and on a missing seal independently.
        for name in ("claim", "split", "cost", "seal", "publish", "currency", "price", "binding"):
            broken = deepcopy(ordinary)
            if name == "claim":
                broken["claims"][0]["quantity"] += 1
            elif name == "split":
                broken["positions"].pop()
            elif name == "cost":
                broken["positions"][0]["extended_cost"] = "0.0199"
            elif name == "currency":
                next(r for r in broken["lots"] if r["paid_currency"] == "CAD")["paid_currency"] = "USD"
            elif name == "price":
                broken["lines"][0].update(unit_price="7.0000", line_total="7.0000")
            elif name == "binding":
                claim = broken["claims"][0]
                claim["placement"] = next(p["placement"] for p in broken["positions"]
                                          if p["placement"] != claim["placement"])
            elif name == "seal":
                broken["seals"].clear()
            else:
                broken["runs"][0]["publish_allowed"] = True
            rejected(lambda: sql_check(lab, first, _transaction(broken)))
            check_empty(lab, first)
        # Two independent clients race to import the same source.
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: _apply(lab, first, ordinary), (1, 2)))
        require(results[0] == results[1] == receipt(ordinary))
        verify_declared_cost(lab, first, data[0])
        require(sql_check(lab, first, """
            SELECT count(*),sum(quantity),sum(extended_cost),
                   sum(quantity) FILTER (WHERE extended_cost IS NULL)
            FROM brickvault.opening_positions
        """) == "4|5|3.6960|2")
        for role in ("bv_api", "bv_worker"):
            for name in TABLES:
                check = (f"SELECT has_table_privilege('{role}','brickvault.opening_{name}',"
                         "'SELECT,INSERT,UPDATE,DELETE,TRUNCATE')")
                require(sql_check(lab, first, check) == "f")
        rejected(lambda: sql_check(lab, first, "DELETE FROM brickvault.opening_claims;"))
        rejected(lambda: sql_check(lab, first, "UPDATE brickvault.opening_positions SET quantity=100;"))
        rejected(lambda: sql_check(lab, first, """
            INSERT INTO brickvault.opening_sources
            SELECT run_id, id, 'parts', 'later', 'recorded', jsonb_build_object('source', id)
            FROM brickvault.opening_runs CROSS JOIN (SELECT gen_random_uuid() AS id) extra;
        """))
        rejected(lambda: _apply(lab, first, interrupted))
        changed = deepcopy(ordinary)
        changed["orders"][0]["order_total"] = "0.01"
        rejected(lambda: _apply(lab, first, changed))
        require(_apply(lab, first, ordinary) == results[0])
        released = example()
        streams = released["sources"]
        streams["orders"]["rows"][0]["order_status"] = "cancelled"
        streams["order_items"]["rows"][0]["quantity_reserved"] = 0
        streams["order_item_allocations"]["rows"][0].update(
            released_at="2026-01-02T10:00:00", is_substitution=True, inventory_location_id=33)
        for name in ("orders", "order_items", "order_item_allocations"):
            streams[name]["checksum"] = digest(streams[name]["rows"])
        released["controls"]["custody"]["active_reservations"] = 0
        plan = opening_plan(encode(released).encode())
        require(plan["lines"][0]["reasons"] == ["cancelled"])
        require(plan["runs"][0]["exceptions"] == [] and plan["runs"][0]["fenced_lines"] == 1)
        db = "bv_m2_opening_cancelled"
        lab.create_db(db)
        lab.migrate(db)
        lab.grants(db)
        require(_apply(lab, db, plan)["fenced_lines"] == 1)
        history = example()
        for name, rows in history_and_pending().items():
            if name == "bricklink_store_inventory_cache":
                rows[-1]["last_refreshed_at"] = "2030-01-01T00:00:00Z"
            history["sources"][name].update(rows=rows, count=len(rows), checksum=digest(rows))
        db = "bv_m2_opening_history"
        lab.create_db(db)
        lab.migrate(db)
        lab.grants(db)
        result = _apply(lab, db, opening_plan(encode(history).encode()))
        cached = verify_declared_cost(lab, db, encode(history).encode())
        require(cached == dict(same=1, different=3, after_capture=1))
        require(result["exception_counts"] == dict(pending_price_review=1, cached_quantity_difference=1,
                                                    unsettled_notification=1))
        require(sql_check(lab, db, """
            SELECT string_agg(original_key || '=' || disposition || '/' ||
                   coalesce(fact->>'new_price', fact->>'processing_status'), ',' ORDER BY original_key)
            FROM brickvault.opening_sources
            WHERE stream IN ('price_history', 'bricklink_notification_events')
        """) == "81=historical/4.0000,84=fenced/received,85=historical/processed")
        bundle, proof = reloaded_shipments()
        reviewed = ShipmentReview(data=encode(proof).encode(), expected_sha256=digest(proof))
        raw = encode(bundle).encode()
        plan = opening_plan(raw, shipment_review=reviewed)
        db = "bv_m2_opening_reload"
        lab.create_db(db)
        lab.migrate(db)
        lab.grants(db)
        report, custody = _apply_with_custody(lab, db, plan)
        require(report["fenced_lines"] == 2)
        require((custody["review_units"], custody["build_units"], custody["customer_units"],
                 custody["unclaimed_units"]) == (0, 1, 1, 3))
        rejected(lambda: _apply(lab, db, opening_plan(raw)))
        require(_apply(lab, db, plan) == receipt(plan))
        require(sql_check(lab, db, """
            SELECT string_agg(s.original_key || '=' || old.original_key || '/' ||
                   coalesce(dest.original_key, 'absent') || '/' || (s.fact#>>'{shipment_link,resolution}'),
                   ',' ORDER BY s.original_key)
            FROM brickvault.opening_sources s
            JOIN brickvault.opening_lines l ON l.line_id=s.source
            JOIN brickvault.opening_sources old ON old.source=(s.fact#>>'{shipment_link,reported_lot}')::uuid
            LEFT JOIN brickvault.opening_sources dest ON dest.source=l.lot
            WHERE l.reasons ? 'verify_historical_deduction'
              AND l.reserved+l.picked+l.bridge+l.historical+l.uncovered=0
        """) == "62=12/11/matched,63=13/absent/history_only")
        for index, raw in enumerate(data):
            case = opening_plan(raw)
            for repeat in range(index + 1):
                db = f"bv_m2_opening_{index}_{repeat}"
                lab.create_db(db)
                lab.migrate(db)
                lab.grants(db)
                result = _apply(lab, db, case)
                require(result == _apply(lab, db, opening_plan(raw)))
                require(result["custody"]["bridge"] == index)
                if index:
                    require(sql_check(lab, db, """
                        SELECT coverage,claim_slots IS NULL,item_cost_minor IS NULL
                        FROM brickvault.opening_fulfillment_basis
                    """) == "review|t|t")
                    rejected(lambda: sql_check(lab, db, """
                        SELECT b.* FROM brickvault.opening_fulfillment_sources s
                        CROSS JOIN LATERAL brickvault.fulfillment_basis_slice(
                            s.run_id,s.position_id,s.claim_id,'{[1,2)}',1) b
                    """))
                else:
                    require(sql_check(lab, db, """
                        SELECT s.coverage,b.basis_slots=s.claim_slots,b.item_cost_minor IS NULL
                        FROM brickvault.opening_fulfillment_sources s
                        CROSS JOIN LATERAL brickvault.fulfillment_basis_slice(
                            s.run_id,s.position_id,s.claim_id,s.claim_slots,1) b
                    """) == "undeclared|t|t")
                require(result["custody"]["reserved"] == 1)
                require(result["rows"]["sources"] == (30 if index else 22))
                require(Decimal(sql_check(lab, db, "SELECT sum(extended_cost) FROM brickvault.opening_lots")) ==
                        Decimal("3.6960"))
                expected = "CAD=3.69,USD=4.00"
                require(sql_check(lab, db, """
                    SELECT string_agg(c || '=' || paid, ',' ORDER BY c) FROM
                      (SELECT paid_currency c, sum(paid_value) paid
                       FROM brickvault.opening_lots GROUP BY paid_currency) t;
                """) == expected)
        verify_durable_cost(lab, rejected)
        verify_custody(lab)
        verify_fulfillment_basis(lab)
        verify_pair(lab, rejected)
        verify_volume(lab, rejected)
    print("Opening ledgers passed. Two independent databases per case, simultaneous retries, "
          "immutable seals, rollback, exact costs, isolated permissions and no operational postings.")


if __name__ == "__main__":
    verify()
