"""Preserve a schema-60 project and a same-name hold through the stopped-copy upgrade."""

from uuid import uuid4

from recovery import row_signatures


def history(instance):
    return row_signatures(instance, instance.database, (
        "build_project_revisions", "stock_build_holds", "stock_build_hold_releases", "commands", "audit"
    ), source_version=60)


def seed_project_hold(instance, original_position):
    # Use a separate purchase so the historical count and withdrawal on the existing position stay intact.
    purchase, delivery, position, project, hold, release = (uuid4() for _ in range(6))
    facts = [(kind, uuid4(), entity, revision) for kind, entity, revision in (
        ("purchase", purchase, 1), ("delivery", delivery, 2), ("putaway", position, 3),
        ("build-project", project, 1), ("hold", hold, 4), ("hold-release", release, 5)
    )]
    commands = {kind: command for kind, command, _, _ in facts}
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
                jsonb_build_array(jsonb_build_object('catalogId',catalog_id,'catalogRevision',catalog_revision,'quantity',2))
            FROM brickvault.placements WHERE id='{position}';
        INSERT INTO brickvault.stock_build_holds(id,command_id,purchase_id,position_id,location_id,
            location_code,expected_purchase_revision,quantity,purpose,reason)
            SELECT '{hold}','{commands["hold"]}','{purchase}',id,location_id,location_code,3,2,'Training bridge','Owner selected two'
            FROM brickvault.placements WHERE id='{position}';
        INSERT INTO brickvault.stock_build_hold_releases(id,command_id,purchase_id,hold_id,expected_purchase_revision,quantity,reason)
            VALUES ('{release}','{commands["hold-release"]}','{purchase}','{hold}',4,1,'Owner released one');
        COMMIT;
    """, role="bv_migrator")
    return project, hold, history(instance)


def check_project_hold(instance, evidence, *, upgraded):
    project, hold, expected = evidence
    assert instance.sql(f"""
        SELECT p.name=h.purpose AND p.revision=1 AND p.lines#>>'{{0,quantity}}'='2'
            AND h.quantity=2 AND h.released_quantity=1 AND h.remaining_quantity=1
        FROM brickvault.build_project_revisions p CROSS JOIN brickvault.current_build_holds h
        WHERE p.project_id='{project}' AND h.id='{hold}'
    """, role="bv_api") == "t", "Prior plan, same-name hold or partial release changed."
    assert history(instance) == expected, "Project, hold, release or journal history changed."
    if upgraded:
        assert instance.sql(f"""
            SELECT project_id IS NULL AND project_revision IS NULL
            FROM brickvault.stock_build_holds WHERE id='{hold}'
        """, role="bv_api") == "t", "A historical free-text hold acquired a project link."
    else:
        assert instance.sql("""
            SELECT count(*) FROM pg_attribute WHERE attrelid='brickvault.stock_build_holds'::regclass
                AND attname IN ('project_id','project_revision') AND NOT attisdropped
        """) == "0", "The rollback source acquired project-link columns."
