"""Preserve historical project holds and buyer release evidence through stopped-copy upgrades."""

import json
from uuid import uuid4

from recovery import row_signatures


def history(instance, source_version):
    return row_signatures(instance, instance.database, (
        "build_project_revisions", "stock_build_holds", "stock_build_hold_releases",
        "sim_customer_demand_events", "sim_customer_demand_allocations", "commands", "audit"
    ), source_version=source_version)


def seed_project_hold(instance, original_position, source_version):
    # Use a separate purchase so the historical count and withdrawal on the existing position stay intact.
    purchase, delivery, position, project, hold, release = (uuid4() for _ in range(6))
    facts = [(kind, uuid4(), entity, revision) for kind, entity, revision in (
        ("purchase", purchase, 1), ("delivery", delivery, 2), ("putaway", position, 3),
        ("build-project", project, 1), ("hold", hold, 4), ("hold-release", release, 5)
    )]
    commands = {kind: command for kind, command, _, _ in facts}
    linked = source_version >= 61
    link_columns = ",project_id,project_revision" if linked else ""
    link_values = f",'{project}',1" if linked else ""
    quantity = 3 if linked else 2
    journal = ",".join(
        f"('{command}','{kind}',decode(repeat('00',32),'hex'),'{entity}',{revision},gen_random_uuid())"
        for kind, command, entity, revision in facts
    )
    instance.sql(f"""
        BEGIN;
        INSERT INTO brickvault.commands(command_id,kind,digest,entity_id,revision,correlation_id) VALUES {journal};
        INSERT INTO brickvault.audit(command_id,actor)
            SELECT command_id,'operator' FROM brickvault.commands
            WHERE entity_id IN ('{purchase}','{delivery}','{position}','{project}','{hold}','{release}');
        INSERT INTO brickvault.purchases(id,command_id,revision,reference,source,currency,ordered_quantity)
            VALUES ('{purchase}','{commands["purchase"]}',3,'MIG-60','Training purchase','USD',3);
        INSERT INTO brickvault.deliveries(id,command_id,purchase_id,reference,quantity,catalog_id,item_cost_minor,set_contents)
            SELECT '{delivery}','{commands["delivery"]}','{purchase}','Project carton',3,catalog_id,300,set_contents
            FROM brickvault.placements WHERE id='{original_position}';
        INSERT INTO brickvault.placements(id,command_id,purchase_id,delivery_id,catalog_id,location_id,location_code,quantity,set_contents)
            SELECT '{position}','{commands["putaway"]}','{purchase}','{delivery}',catalog_id,location_id,location_code,3,set_contents
            FROM brickvault.placements WHERE id='{original_position}';
        INSERT INTO brickvault.build_project_revisions(project_id,revision,command_id,name,priority,notes,archived,lines)
            SELECT '{project}',1,'{commands["build-project"]}','Training bridge',5,'Original plan',false,
                jsonb_build_array(jsonb_build_object('catalogId',catalog_id,'catalogRevision',catalog_revision,'quantity',{quantity}))
            FROM brickvault.placements WHERE id='{position}';
        INSERT INTO brickvault.stock_build_holds(id,command_id,purchase_id,position_id,location_id,
            location_code,expected_purchase_revision,quantity,purpose,reason{link_columns})
            SELECT '{hold}','{commands["hold"]}','{purchase}',id,location_id,location_code,3,{quantity},'Training bridge','Owner selected pieces'{link_values}
            FROM brickvault.placements WHERE id='{position}';
        INSERT INTO brickvault.stock_build_hold_releases(id,command_id,purchase_id,hold_id,expected_purchase_revision,quantity,reason)
            VALUES ('{release}','{commands["hold-release"]}','{purchase}','{hold}',4,1,'Owner released one');
        COMMIT;
    """, role="bv_migrator")
    buyer_release = seed_buyer_release(instance, purchase, position, hold) if linked else None
    return project, hold, buyer_release, history(instance, source_version)


def seed_buyer_release(instance, purchase, position, hold):
    """The schema-61 owner released one linked piece to fill a two-piece buyer obligation."""
    offer, binding, sweep, request, first, last, release = (uuid4() for _ in range(7))
    offer_command, bind_command, release_command = (uuid4() for _ in range(3))
    order, lot = 71620, 41620
    line = dict(inventoryId=str(lot), itemNumber="FIX-17", itemType="SET", colorId=0, quantity=2,
                condition="U", completeness="C", description="Box and manual", unitPrice="1.5000",
                currencyCode="USD", batch=1, line=1)
    instance.sql(f"""
        BEGIN;
        UPDATE brickvault.purchases SET revision=6 WHERE id='{purchase}' AND revision=5;
        INSERT INTO brickvault.offers(id,command_id,purchase_id,catalog_id,catalog_revision,unit_price_minor,
            currency,price_scale_verified,set_contents)
            SELECT '{offer}','{offer_command}',purchase_id,catalog_id,catalog_revision,150,'USD',true,set_contents
            FROM brickvault.placements WHERE id='{position}';
        INSERT INTO brickvault.offer_backing(purchase_id,offer_id,placement_id,catalog_id,catalog_revision,quantity)
            SELECT purchase_id,'{offer}',id,catalog_id,catalog_revision,1 FROM brickvault.placements WHERE id='{position}';
        INSERT INTO brickvault.commands(command_id,kind,digest,entity_id,revision,correlation_id) VALUES
            ('{offer_command}','offer',decode(repeat('00',32),'hex'),'{offer}',6,gen_random_uuid()),
            ('{bind_command}','sim-lot-bind',decode(repeat('00',32),'hex'),'{binding}',1,gen_random_uuid());
        INSERT INTO brickvault.audit(command_id,actor) VALUES ('{offer_command}','operator'),('{bind_command}','operator');
        INSERT INTO brickvault.sim_inventory_sweeps(id,sequence_no) VALUES ('{sweep}',1);
        INSERT INTO brickvault.sim_inventory_scopes(sweep_id,scope,status) VALUES ('{sweep}','Y','read'),('{sweep}','S','read');
        INSERT INTO brickvault.sim_inventory_lots(sweep_id,scope,inventory_id,item_number,item_type,condition,completeness,
            color_id,quantity,description,unit_price)
            VALUES ('{sweep}','Y',{lot},'FIX-17','SET','U','C',0,1,'Box and manual','1.5000');
        INSERT INTO brickvault.sim_lot_bindings(id,command_id,sweep_id,inventory_id,offer_id,reason,set_contents,offer_evidence)
            VALUES ('{binding}','{bind_command}','{sweep}',{lot},'{offer}','Verified training lot',3,
                jsonb_build_object('backing',jsonb_build_array(jsonb_build_object('positionId','{position}','quantity',1))));
        INSERT INTO brickvault.sim_order_read_requests(id,order_id,sequence_no) VALUES ('{request}',{order},1);
        INSERT INTO brickvault.sim_order_read_headers(request_id,simulator_revision) VALUES ('{request}',1);
        INSERT INTO brickvault.sim_order_revisions(order_id,revision,simulator_revision,request_id,status,total_count,
            unique_count,batch_count,evidence)
            SELECT {order},1,1,'{request}','PAID',2,1,1,jsonb_build_object('dateOrdered',effective_at,
                'cost',jsonb_build_object('currencyCode','USD'),'lines','{json.dumps([line])}'::jsonb)
            FROM brickvault.sim_lot_bindings WHERE id='{binding}';
        INSERT INTO brickvault.sim_order_read_attempts(request_id,order_id,status,simulator_revision,
            header_simulator_revision,items_simulator_revision,revision) VALUES ('{request}',{order},'accepted',1,1,1,1);
        INSERT INTO brickvault.sim_customer_demand_frontiers(order_id,revision) VALUES ({order},1);
        INSERT INTO brickvault.sim_customer_demand_events(id,sequence_no,order_id,revision,inventory_id,binding_id,state,
            required_quantity,protected_quantity) VALUES ('{first}',1,{order},1,{lot},'{binding}','active',2,2);
        INSERT INTO brickvault.sim_customer_demand_allocations(event_id,position_id,quantity,from_offer_quantity)
            VALUES ('{first}','{position}',1,1);
        COMMIT;
        BEGIN;
        INSERT INTO brickvault.stock_build_hold_releases(id,command_id,purchase_id,hold_id,expected_purchase_revision,quantity,reason)
            VALUES ('{release}','{release_command}','{purchase}','{hold}',6,1,'Release one piece to the training order');
        INSERT INTO brickvault.commands(command_id,kind,digest,entity_id,revision,correlation_id)
            VALUES ('{release_command}','hold-release',decode(repeat('00',32),'hex'),'{release}',7,gen_random_uuid());
        INSERT INTO brickvault.audit(command_id,actor) VALUES ('{release_command}','operator');
        INSERT INTO brickvault.sim_customer_demand_events(id,sequence_no,order_id,revision,inventory_id,binding_id,state,
            required_quantity,protected_quantity,command_id,hold_release_id)
            VALUES ('{last}',2,{order},1,{lot},'{binding}','active',2,2,'{release_command}','{release}');
        INSERT INTO brickvault.sim_customer_demand_allocations(event_id,position_id,quantity,from_offer_quantity)
            VALUES ('{last}','{position}',2,1);
        COMMIT;
    """, role="bv_migrator")
    return release


def check_project_hold(instance, evidence, source_version, *, upgraded):
    project, hold, buyer_release, expected = evidence
    quantity = 3 if source_version >= 61 else 2
    assert instance.sql(f"""
        SELECT p.name=h.purpose AND p.revision=1 AND p.lines#>>'{{0,quantity}}'='{quantity}'
            AND h.quantity={quantity} AND h.released_quantity={quantity - 1} AND h.remaining_quantity=1
        FROM brickvault.build_project_revisions p CROSS JOIN brickvault.current_build_holds h
        WHERE p.project_id='{project}' AND h.id='{hold}'
    """, role="bv_api") == "t", "Prior plan, same-name hold or partial release changed."
    assert history(instance, source_version) == expected, "Project, hold, buyer allocation, release or journal history changed."
    if buyer_release:
        assert instance.sql(f"""
            SELECT h.project_id='{project}' AND h.project_revision=1 AND e.command_id=r.command_id
                AND r.quantity=1 AND a.position_id=h.position_id AND a.quantity=2 AND a.from_offer_quantity=1
            FROM brickvault.stock_build_holds h JOIN brickvault.stock_build_hold_releases r ON r.hold_id=h.id
            JOIN brickvault.sim_customer_demand_events e ON e.hold_release_id=r.id
            JOIN brickvault.sim_customer_demand_allocations a ON a.event_id=e.id
            WHERE h.id='{hold}' AND r.id='{buyer_release}'
        """, role="bv_api") == "t", "The original project link or the buyer's release receipt changed."
        if source_version >= 62:
            assert instance.sql(f"""
                SELECT reviewed_project_revision=1 FROM brickvault.sim_customer_demand_events
                WHERE hold_release_id='{buyer_release}'
            """, role="bv_api") == "t", "The confirmed buyer release revision changed."
            if source_version == 71:
                if upgraded:
                    assert instance.sql("SELECT count(*) FROM brickvault.project_opening_reservations", role="bv_api") == "0", \
                        "The upgrade inferred an opening project reservation."
                else:
                    assert instance.sql("SELECT to_regclass('brickvault.project_opening_reservations') IS NULL") == "t", \
                        "The rollback source acquired opening project reservations."
            elif source_version == 70:
                if upgraded:
                    assert instance.sql("SELECT count(*) FROM brickvault.project_opening_links", role="bv_api") == "0", \
                        "The upgrade inferred an opening project association."
                else:
                    assert instance.sql("SELECT to_regclass('brickvault.project_opening_links') IS NULL") == "t", \
                        "The rollback source acquired opening project associations."
            elif source_version == 69:
                if upgraded:
                    assert instance.sql("SELECT count(*) FROM brickvault.project_output_dispositions", role="bv_api") == "0", \
                        "The upgrade inferred a finished item disposition."
                else:
                    assert instance.sql("SELECT to_regclass('brickvault.project_output_dispositions') IS NULL") == "t", \
                        "The rollback source acquired finished item dispositions."
            elif source_version == 68:
                if upgraded:
                    assert instance.sql("SELECT count(*) FROM brickvault.project_output_inspections", role="bv_api") == "0", \
                        "The upgrade inferred a finished item inspection."
                else:
                    assert instance.sql("SELECT to_regclass('brickvault.project_output_inspections') IS NULL") == "t", \
                        "The rollback source acquired finished item inspections."
            elif source_version == 67:
                if upgraded:
                    assert instance.sql("SELECT count(*) FROM brickvault.project_output_transfers", role="bv_api") == "0", \
                        "The upgrade inferred a finished item movement."
                else:
                    assert instance.sql("SELECT to_regclass('brickvault.project_output_transfers') IS NULL") == "t", \
                        "The rollback source acquired finished item movements."
            elif source_version == 66:
                if upgraded:
                    assert instance.sql("SELECT count(*) FROM brickvault.project_outputs", role="bv_api") == "0", \
                        "The upgrade inferred a finished item from an existing project."
                else:
                    assert instance.sql("SELECT to_regclass('brickvault.project_outputs') IS NULL") == "t", \
                        "The rollback source acquired finished items."
            elif source_version == 65:
                if upgraded:
                    assert instance.sql("""
                        SELECT (SELECT count(*) FROM brickvault.project_consumptions)
                             + (SELECT count(*) FROM brickvault.project_consumption_inputs)
                    """, role="bv_api") == "0", "The upgrade inferred permanent use from a project hold."
                else:
                    assert instance.sql("""
                        SELECT to_regclass('brickvault.project_consumptions') IS NULL
                           AND to_regclass('brickvault.project_consumption_inputs') IS NULL
                    """) == "t", "The rollback source acquired permanent use tables."
            elif source_version == 64:
                if upgraded:
                    assert instance.sql("""
                        SELECT (SELECT count(*) FROM brickvault.project_custody)
                             + (SELECT count(*) FROM brickvault.project_custody_exceptions)
                    """, role="bv_api") == "0", (
                        "The upgrade inferred custody from a project hold."
                    )
                else:
                    assert instance.sql("""
                        SELECT to_regclass('brickvault.project_custody') IS NULL
                           AND to_regclass('brickvault.project_custody_exceptions') IS NULL
                    """) == "t", (
                        "The rollback source acquired a custody table."
                    )
            elif source_version == 63:
                if upgraded:
                    assert instance.sql(f"""
                        SELECT build_status IS NULL AND permanent_use IS NULL FROM brickvault.build_project_revisions
                        WHERE project_id='{project}'
                    """, role="bv_api") == "t", "The upgrade invented a project decision."
                else:
                    assert instance.sql("""
                        SELECT count(*) FROM pg_attribute WHERE attrelid='brickvault.build_project_revisions'::regclass
                            AND attname IN ('build_status','permanent_use') AND NOT attisdropped
                    """) == "0", "The rollback source acquired workflow columns."
            elif upgraded:
                assert instance.sql(f"""
                    SELECT color_change IS NULL FROM brickvault.build_project_revisions WHERE project_id='{project}'
                """, role="bv_api") == "t", "Upgrade inferred a color change for an older plan."
            else:
                assert instance.sql("""
                    SELECT count(*) FROM pg_attribute WHERE attrelid='brickvault.build_project_revisions'::regclass
                        AND attname='color_change' AND NOT attisdropped
                """) == "0", "The rollback source acquired the color change column."
        elif upgraded:
            assert instance.sql(f"""
                SELECT reviewed_project_revision IS NULL FROM brickvault.sim_customer_demand_events
                WHERE hold_release_id='{buyer_release}'
            """, role="bv_api") == "t", "Upgrade inferred a project review for a schema-61 release."
        else:
            assert instance.sql("""
                SELECT count(*) FROM pg_attribute WHERE attrelid='brickvault.sim_customer_demand_events'::regclass
                    AND attname='reviewed_project_revision' AND NOT attisdropped
            """) == "0", "The rollback source acquired the project review column."
    elif upgraded:
        assert instance.sql(f"""
            SELECT project_id IS NULL AND project_revision IS NULL
            FROM brickvault.stock_build_holds WHERE id='{hold}'
        """, role="bv_api") == "t", "A historical free-text hold acquired a project link."
    else:
        assert instance.sql("""
            SELECT count(*) FROM pg_attribute WHERE attrelid='brickvault.stock_build_holds'::regclass
                AND attname IN ('project_id','project_revision') AND NOT attisdropped
        """) == "0", "The rollback source acquired project-link columns."
