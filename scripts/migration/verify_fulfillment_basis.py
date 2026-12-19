"""Fictional orders sharing one opening bin. No receipt or parcel is posted."""

from examples import example
from ledger import _apply_with_custody
from opening import opening_plan
from values import require
from verify_opening_cost import _terms
from verify_opening_custody import snapshot


def shared_bin():
    bundle = example()
    src = bundle["sources"]
    src["inventory_items"]["rows"][0]["quantity"] = 9
    src["inventory_locations"]["rows"][0]["quantity"] = 8
    orders = src["orders"]["rows"]
    lines = src["order_items"]["rows"]
    claims = src["order_item_allocations"]["rows"]
    orders[0]["total_amount"] = "12.00"
    orders.append(dict(orders[0], order_id=16, bl_order_id=502, total_amount="8.00"))
    lines[0].update(quantity=3, quantity_reserved=3, quantity_picked=1)
    lines.append(dict(lines[0], order_item_id=62, order_id=16, quantity=2, quantity_reserved=2, quantity_picked=0))
    claims[0].update(quantity_reserved=3, quantity_picked=1)
    claims.append(dict(claims[0], allocation_id=72, order_item_id=62, quantity_reserved=2, quantity_picked=0))
    return snapshot(bundle)


def verify_fulfillment_basis(lab):
    db = "bv_m2_order_basis"
    lab.create_db(db)
    lab.migrate(db)
    lab.grants(db)
    plan = opening_plan(shared_bin())
    decision = _terms(plan, "parts", "0.001")
    report, custody = _apply_with_custody(lab, db, plan, opening_cost=decision)
    basis = custody["fulfillment_basis"]
    require((basis["claims"], basis["reserved_units"], basis["declared_units"],
             basis["declared_usd"], basis["picked_within_declared_usd"]) == (2, 5, 5, "0.005", "0.001"))
    require(custody["declared_usd"] == dict(recorded="0.009", customer="0.005", build="0.001",
                                           review="0.000", picked="0.001", unclaimed="0.003"))

    def query(sql):
        return lab.sql(sql, db, "bv_migrator")

    # One order is split across two parcels. Quote a one-piece return from
    # the first parcel and verify exact conservation against its original slots.
    selection = """
        WITH parent AS MATERIALIZED (
            SELECT * FROM brickvault.opening_fulfillment_basis WHERE quantity=3
        ), first AS (
            SELECT b.* FROM parent p CROSS JOIN LATERAL brickvault.fulfillment_basis_slice(
                p.run_id,p.position_id,p.claim_id,p.claim_slots,2) b
        ), second AS (
            SELECT b.* FROM parent p CROSS JOIN first f CROSS JOIN LATERAL brickvault.fulfillment_basis_slice(
                p.run_id,p.position_id,p.claim_id,p.claim_slots-f.basis_slots,1) b
        ), returned AS (
            SELECT b.* FROM parent p CROSS JOIN first f CROSS JOIN LATERAL brickvault.fulfillment_basis_slice(
                p.run_id,p.position_id,p.claim_id,f.basis_slots,1) b
        )
        SELECT p.item_cost_minor,f.item_cost_minor,s.item_cost_minor,r.item_cost_minor,
               f.item_cost_minor+s.item_cost_minor-r.item_cost_minor,
               f.basis_slots+s.basis_slots=p.claim_slots,NOT(f.basis_slots && s.basis_slots),
               r.basis_slots <@ f.basis_slots,NOT(r.basis_slots && s.basis_slots),
               NOT (p.claim_slots && other.claim_slots),NOT (0 <@ (p.claim_slots+other.claim_slots))
        FROM parent p,first f,second s,returned r,brickvault.opening_fulfillment_basis other
        WHERE other.quantity=2
    """
    expected = ["0.300", "0.200", "0.100", "0.100", "0.200"] + ["t"] * 6
    require(query(selection).split("|") == expected)
    # The same calculation must reject a different claim, bin, run, a held
    # slot, an already exhausted pool, and a partial origin key.
    for arguments in (
        "p.run_id,p.position_id,q.claim_id,p.claim_slots,1",
        "p.run_id,p.location_id,p.claim_id,p.claim_slots,1",
        "p.order_id,p.position_id,p.claim_id,p.claim_slots,1",
        "p.run_id,p.position_id,p.claim_id,'{[0,1)}',1",
        "p.run_id,p.position_id,p.claim_id,'{}',1",
        "p.run_id,p.position_id,p.claim_id,p.claim_slots,4",
        "p.run_id,p.position_id,p.claim_id,p.claim_slots,0",
        "p.run_id,p.position_id,NULL,p.claim_slots,1",
        "NULL,p.position_id,p.claim_id,p.claim_slots,1",
    ):
        query(f"""
            DO $test$
            DECLARE failure text;
            BEGIN
                PERFORM b.item_cost_minor FROM brickvault.opening_fulfillment_basis p
                CROSS JOIN brickvault.opening_fulfillment_basis q
                CROSS JOIN LATERAL brickvault.fulfillment_basis_slice({arguments}) b
                WHERE p.quantity=3 AND q.quantity=2;
                RAISE EXCEPTION 'Unexpected basis acceptance';
            EXCEPTION WHEN check_violation THEN
                GET STACKED DIAGNOSTICS failure = CONSTRAINT_NAME;
                IF failure NOT IN ('fulfillment_cost_origin','fulfillment_cost_quantity') THEN RAISE; END IF;
            END $test$;
        """)
    lab.pg_stop()
    lab.pg_start()
    require(query(selection).split("|") == expected)
    require(_apply_with_custody(lab, db, plan, opening_cost=decision) == (report, custody))
    print("Opening fulfillment basis verified for two orders, a split shipment and a partial return. "
          "The build hold stayed separate. No movements posted.", flush=True)
