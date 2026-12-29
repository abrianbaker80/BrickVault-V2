ALTER TABLE brickvault.commands DROP CONSTRAINT commands_kind_check;
ALTER TABLE brickvault.commands ADD CONSTRAINT commands_kind_check CHECK (kind IN
    ('catalog','location','purchase','delivery','putaway','offer','transfer','count','hold','hold-release',
     'stock-loss','recount','offer-withdrawal','quarantine','quarantine-release','shortage-closure','stock-loss-recovery',
     'part-out','part-out-output','location-label','location-archive','location-capacity','set-inspection',
     'pooled-offer-unapplied','invoice-component','sim-lot-bind','sim-lot-retire','sim-order-lot-resolve',
     'fulfillment-custody','fulfillment-address','fulfillment-document','fulfillment-postage','fulfillment-dispatch',
     'fulfillment-closure','fulfillment-refund','financial-settlement','financial-invoice-allocation','financial-invoice-allocation-closed',
     'intake-unit-weight','catalog-visual-color','catalog-visual-image','bin-lock-policy','bin-lock','figure-repair','figure-input'));

-- The original, unplaced receipt stays with the purchase. A completed bag
-- produces a new layer, with each donor taken from a specific physical bin.
CREATE TABLE brickvault.figure_bags (
    delivery_id uuid PRIMARY KEY REFERENCES brickvault.deliveries(id),
    holding_location text CHECK (length(btrim(holding_location)) BETWEEN 1 AND 160),
    inspection jsonb NOT NULL CHECK (jsonb_typeof(inspection)='array' AND jsonb_array_length(inspection) BETWEEN 1 AND 64),
    recorded_figure jsonb NOT NULL,
    placed_directly boolean NOT NULL DEFAULT false
);

CREATE TABLE brickvault.figure_repairs (
    id uuid PRIMARY KEY,
    bag_delivery_id uuid NOT NULL UNIQUE REFERENCES brickvault.figure_bags(delivery_id),
    command_id uuid NOT NULL UNIQUE REFERENCES brickvault.audit(command_id) DEFERRABLE INITIALLY DEFERRED,
    output_delivery_id uuid NOT NULL UNIQUE REFERENCES brickvault.deliveries(id) DEFERRABLE INITIALLY DEFERRED,
    destination_location_id uuid NOT NULL REFERENCES brickvault.locations(id),
    replacements jsonb NOT NULL CHECK (jsonb_typeof(replacements)='array' AND jsonb_array_length(replacements) BETWEEN 1 AND 64),
    CHECK (bag_delivery_id<>output_delivery_id)
);

-- Untracked spares have inspection evidence only. Neither their quantity nor a
-- fictitious zero-cost layer enters this ledger. Keep the original raw minor
-- amounts for source reconciliation even if historical precision is uncertain.
CREATE TABLE brickvault.figure_inputs (
    id uuid PRIMARY KEY,
    repair_id uuid NOT NULL REFERENCES brickvault.figure_repairs(id),
    command_id uuid NOT NULL UNIQUE REFERENCES brickvault.audit(command_id) DEFERRABLE INITIALLY DEFERRED,
    source_position_id uuid NOT NULL,
    source_location_id uuid NOT NULL REFERENCES brickvault.locations(id),
    source_location_code varchar(48) NOT NULL,
    source_delivery_id uuid NOT NULL,
    purchase_id uuid NOT NULL,
    purchase_revision integer NOT NULL CHECK (purchase_revision>1),
    catalog_id uuid NOT NULL,
    catalog_revision integer NOT NULL,
    quantity integer NOT NULL CHECK (quantity BETWEEN 1 AND 100),
    basis_slots int4multirange NOT NULL CHECK (NOT isempty(basis_slots)),
    source_item_cost_minor integer CHECK (source_item_cost_minor BETWEEN 0 AND 100000000),
    known_item_cost_minor integer CHECK (known_item_cost_minor IS NULL OR known_item_cost_minor IS NOT DISTINCT FROM source_item_cost_minor),
    FOREIGN KEY (purchase_id,source_delivery_id) REFERENCES brickvault.deliveries(purchase_id,id),
    FOREIGN KEY (purchase_id,source_position_id,catalog_id,catalog_revision)
        REFERENCES brickvault.placement_positions(purchase_id,id,catalog_id,catalog_revision),
    UNIQUE (repair_id,source_position_id)
);
CREATE INDEX figure_inputs_position ON brickvault.figure_inputs(source_position_id);
CREATE INDEX figure_inputs_delivery ON brickvault.figure_inputs(source_delivery_id);

CREATE FUNCTION brickvault.capture_figure_bag() RETURNS trigger LANGUAGE plpgsql
    SET search_path=pg_catalog AS $$
BEGIN
    SELECT brickvault.part_out_catalog_snapshot(c) INTO NEW.recorded_figure
    FROM brickvault.deliveries d JOIN brickvault.purchases p ON p.id=d.purchase_id
    JOIN brickvault.catalog c ON c.id=d.catalog_id AND c.revision=d.catalog_revision
    JOIN brickvault.commands j ON j.command_id=d.command_id AND j.kind='delivery' AND j.entity_id=d.id
    WHERE d.id=NEW.delivery_id AND d.quantity=1 AND c.item_type='minifigure' AND c.integration_eligible AND c.completeness<>'incomplete'
    FOR UPDATE OF p FOR SHARE OF c;
    IF NOT FOUND OR NEW.placed_directly <> EXISTS (SELECT FROM brickvault.placements WHERE delivery_id=NEW.delivery_id)
        OR NEW.placed_directly = EXISTS (SELECT FROM jsonb_array_elements(NEW.inspection) AS rows(piece)
            WHERE piece->'check'->>'required' IS DISTINCT FROM piece->'check'->>'present')
        OR (NEW.placed_directly AND NEW.holding_location IS NOT NULL) THEN
        RAISE check_violation USING CONSTRAINT='figure_bag';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER capture_figure_bag BEFORE INSERT ON brickvault.figure_bags
    FOR EACH ROW EXECUTE FUNCTION brickvault.capture_figure_bag();

-- This runs after guard_placement has obtained the purchase lock. The bag is
-- never eligible for putaway, even after its repaired output has been placed.
CREATE FUNCTION brickvault.prevent_bag_placement() RETURNS trigger LANGUAGE plpgsql
    SET search_path=pg_catalog AS $$
BEGIN
    IF EXISTS (SELECT FROM brickvault.figure_bags WHERE delivery_id=NEW.delivery_id) THEN
        RAISE check_violation USING CONSTRAINT='figure_pending';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER prevent_bag_placement BEFORE INSERT ON brickvault.placements
    FOR EACH ROW EXECUTE FUNCTION brickvault.prevent_bag_placement();
REVOKE ALL ON FUNCTION brickvault.capture_figure_bag(),brickvault.prevent_bag_placement() FROM PUBLIC;

CREATE VIEW brickvault.figure_consumption AS
SELECT r.id AS repair_id,r.bag_delivery_id AS source_delivery_id,1 AS quantity,
    int4multirange(int4range(0,1,'[)')) AS basis_slots,d.item_cost_minor AS source_item_cost_minor
FROM brickvault.figure_repairs r JOIN brickvault.deliveries d ON d.id=r.bag_delivery_id
UNION ALL
SELECT repair_id,source_delivery_id,quantity,basis_slots,source_item_cost_minor FROM brickvault.figure_inputs;

CREATE OR REPLACE VIEW brickvault.delivery_part_out_balances AS
SELECT d.id AS delivery_id,coalesce(child.part_out_id,repair.id) AS parent_transformation_id,
    coalesce(parent.source_delivery_id,repair.bag_delivery_id) AS source_delivery_id,
    parent.source_position_id,used.quantity AS transformed_out_quantity,
    CASE WHEN d.item_cost_minor IS NOT NULL THEN used.basis END AS transformed_out_item_cost_minor
FROM brickvault.deliveries d
LEFT JOIN brickvault.stock_part_out_outputs child ON child.delivery_id=d.id
LEFT JOIN brickvault.stock_part_outs parent ON parent.id=child.part_out_id
LEFT JOIN brickvault.figure_repairs repair ON repair.output_delivery_id=d.id
CROSS JOIN LATERAL (
    SELECT COALESCE(sum(x.quantity),0)::integer AS quantity,
        COALESCE(sum(x.source_item_cost_minor),0)::integer AS basis
    FROM (
        SELECT quantity,source_item_cost_minor FROM brickvault.stock_part_outs WHERE source_delivery_id=d.id
        UNION ALL SELECT quantity,source_item_cost_minor FROM brickvault.figure_consumption WHERE source_delivery_id=d.id
    ) x
) used;

CREATE OR REPLACE VIEW brickvault.current_placement_stock AS
SELECT p.*,o.delivery_id,
    (p.introduced_quantity + COALESCE((SELECT sum(delta) FROM brickvault.fulfillment_bin_deltas fd WHERE fd.position_id=p.id),0)
        - COALESCE((SELECT sum(t.quantity) FROM brickvault.placement_transfers t WHERE t.source_position_id=p.id),0)
        - COALESCE((SELECT sum(l.lost_quantity) FROM brickvault.stock_loss_postings l WHERE l.position_id=p.id),0)
        + COALESCE((SELECT sum(r.saleable_quantity+r.quarantine_quantity)
                    FROM brickvault.stock_loss_recoveries r WHERE r.position_id=p.id AND r.result_position_id=p.id),0)
        - COALESCE((SELECT sum(x.quantity) FROM brickvault.stock_part_outs x WHERE x.source_position_id=p.id),0)
        - COALESCE((SELECT sum(i.quantity) FROM brickvault.figure_inputs i WHERE i.source_position_id=p.id),0)
        - COALESCE((SELECT sum(s.quantity) FROM brickvault.set_position_inspections s
                    WHERE s.source_position_id=p.id AND s.result_position_id<>s.source_position_id),0))::integer AS quantity
FROM brickvault.placement_positions p JOIN brickvault.placements o ON o.id=p.origin_placement_id;

CREATE OR REPLACE VIEW brickvault.stock_position_physical_deltas AS
SELECT t.source_position_id AS position_id,c.revision,-t.quantity AS delta
FROM brickvault.placement_transfers t JOIN brickvault.commands c ON c.command_id=t.command_id
UNION ALL
SELECT l.position_id,c.revision,-l.lost_quantity
FROM brickvault.stock_loss_postings l JOIN brickvault.commands c ON c.command_id=l.command_id
UNION ALL
SELECT r.position_id,c.revision,r.saleable_quantity+r.quarantine_quantity
FROM brickvault.stock_loss_recoveries r JOIN brickvault.commands c ON c.command_id=r.command_id WHERE r.result_position_id=r.position_id
UNION ALL
SELECT p.source_position_id,c.revision,-p.quantity
FROM brickvault.stock_part_outs p JOIN brickvault.commands c ON c.command_id=p.command_id
UNION ALL
SELECT i.source_position_id,i.purchase_revision,-i.quantity FROM brickvault.figure_inputs i
UNION ALL
SELECT s.source_position_id,c.revision,-s.quantity FROM brickvault.set_position_inspections s
JOIN brickvault.commands c ON c.command_id=s.command_id WHERE s.result_position_id<>s.source_position_id
UNION ALL SELECT fd.position_id,rev.revision,fd.delta FROM brickvault.fulfillment_bin_deltas fd
JOIN brickvault.placement_positions p ON p.id=fd.position_id JOIN brickvault.fulfillment_bin_revisions rev
 ON rev.event_id=fd.event_id AND rev.purchase_id=p.purchase_id WHERE fd.delta<>0;

CREATE OR REPLACE FUNCTION brickvault.open_stock_basis_slots(layer uuid)
RETURNS int4multirange LANGUAGE sql STABLE STRICT SET search_path=pg_catalog AS $$
    SELECT int4multirange(int4range(0,d.quantity,'[)'))
        - COALESCE((SELECT range_agg(b.basis_slots) FROM brickvault.active_stock_loss_basis b WHERE b.delivery_id=d.id),'{}'::int4multirange)
        - COALESCE((SELECT range_agg(p.basis_slots) FROM brickvault.stock_part_outs p WHERE p.source_delivery_id=d.id),'{}'::int4multirange)
        - COALESCE((SELECT range_agg(f.basis_slots) FROM brickvault.figure_consumption f WHERE f.source_delivery_id=d.id),'{}'::int4multirange)
        - COALESCE((SELECT range_agg(b.slots) FROM brickvault.fulfillment_shipped_basis b JOIN brickvault.current_placement_stock p
                ON p.id=b.position_id WHERE p.delivery_id=d.id),'{}'::int4multirange)
    FROM brickvault.deliveries d WHERE d.id=layer;
$$;

-- Both the operator's source picker and the write guard use exactly the
-- same free quantity. Open discrepancies and pending customer demand win.
CREATE VIEW brickvault.figure_sources AS
SELECT p.id AS position_id,p.location_id,l.code AS location_code,p.purchase_id,b.revision AS purchase_revision,
    p.delivery_id,p.catalog_id,p.catalog_revision,b.currency,free.quantity AS free_quantity
FROM brickvault.current_placement_stock p
JOIN brickvault.purchases b ON b.id=p.purchase_id
JOIN brickvault.locations l ON l.id=p.location_id
JOIN brickvault.catalog c ON c.id=p.catalog_id AND c.revision=p.catalog_revision
LEFT JOIN brickvault.current_position_quarantine q ON q.position_id=p.id
LEFT JOIN brickvault.current_buyer_reservation_totals buyers ON buyers.position_id=p.id
CROSS JOIN LATERAL (
    SELECT (p.quantity-coalesce(q.quantity,0)-coalesce(buyers.quantity,0)
        -coalesce((SELECT sum(quantity) FROM brickvault.current_offer_backing WHERE placement_id=p.id),0)
        -coalesce((SELECT sum(remaining_quantity) FROM brickvault.current_build_holds WHERE position_id=p.id),0))::integer AS quantity
) free
WHERE p.quantity>0 AND free.quantity>0 AND c.integration_eligible AND c.item_type='part' AND c.color_state='known' AND c.completeness<>'incomplete'
    AND NOT EXISTS (SELECT FROM brickvault.location_registry_events WHERE location_id=p.location_id AND kind='archived')
    AND NOT EXISTS (SELECT FROM brickvault.stock_shortage_cases WHERE position_id=p.id AND resolved_by_command_id IS NULL)
    AND NOT EXISTS (SELECT FROM brickvault.customer_priority_positions WHERE position_id=p.id);

CREATE FUNCTION brickvault.guard_figure_repair() RETURNS trigger LANGUAGE plpgsql
    SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE bins uuid[];
BEGIN
    -- The API has already advanced each distinct purchase once in UUID order.
    PERFORM 1 FROM brickvault.figure_bags b JOIN brickvault.deliveries d ON d.id=b.delivery_id
        JOIN brickvault.purchases p ON p.id=d.purchase_id
        JOIN brickvault.commands j ON j.command_id=NEW.command_id AND j.revision=p.revision
        WHERE b.delivery_id=NEW.bag_delivery_id AND NOT b.placed_directly AND j.entity_id=NEW.output_delivery_id AND j.kind='figure-repair'
        FOR UPDATE OF p;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='figure_revision'; END IF;
    IF EXISTS (SELECT FROM brickvault.deliveries WHERE id=NEW.output_delivery_id) THEN
        RAISE check_violation USING CONSTRAINT='figure_output';
    END IF;

    -- Acquire the whole location lock set before taking any capacity fences.
    -- An input may free a slot in the destination bin in this transaction.
    bins := ARRAY(
        SELECT NEW.destination_location_id
        UNION
        SELECT p.location_id FROM jsonb_array_elements(NEW.replacements) AS parts(line)
        CROSS JOIN LATERAL jsonb_array_elements(line->'sources') AS donors(src)
        JOIN brickvault.placement_positions p ON p.id=(src->>'positionId')::uuid
    );
    PERFORM id FROM brickvault.locations WHERE id=ANY(bins) ORDER BY id FOR SHARE;
    IF NOT EXISTS (SELECT FROM brickvault.locations WHERE id=NEW.destination_location_id) THEN
        RAISE check_violation USING CONSTRAINT='figure_destination';
    END IF;
    PERFORM brickvault.lock_location_capacity_fences(bins);
    RETURN NEW;
END;
$$;
CREATE TRIGGER guard_figure_repair BEFORE INSERT ON brickvault.figure_repairs
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_figure_repair();
REVOKE ALL ON FUNCTION brickvault.guard_figure_repair() FROM PUBLIC;

CREATE FUNCTION brickvault.capture_figure_input() RETURNS trigger LANGUAGE plpgsql
    SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    current_source brickvault.figure_sources%ROWTYPE;
    target_currency text;
    target_condition text;
    receipt brickvault.deliveries%ROWTYPE;
BEGIN
    PERFORM 1 FROM brickvault.purchases p JOIN brickvault.commands j ON j.command_id=NEW.command_id
        WHERE p.id=NEW.purchase_id AND p.revision=NEW.purchase_revision
            AND j.kind='figure-input' AND j.entity_id=NEW.id AND j.revision=NEW.purchase_revision
        FOR UPDATE OF p;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='figure_revision'; END IF;

    -- Closed assemblies cannot accept more inputs. Each position may occur
    -- only once, with the exact quantity and receipt the operator reviewed.
    SELECT b.currency,f.recorded_figure->>'condition' INTO target_currency,target_condition
    FROM brickvault.figure_repairs r JOIN brickvault.figure_bags f ON f.delivery_id=r.bag_delivery_id
    JOIN brickvault.deliveries d ON d.id=r.bag_delivery_id JOIN brickvault.purchases b ON b.id=d.purchase_id
    CROSS JOIN LATERAL jsonb_array_elements(r.replacements) AS parts(line)
    CROSS JOIN LATERAL jsonb_array_elements(line->'sources') AS donors(src)
    WHERE r.id=NEW.repair_id AND NOT EXISTS (SELECT FROM brickvault.deliveries WHERE id=r.output_delivery_id)
        AND (line->>'catalogId')::uuid=NEW.catalog_id AND (line->>'catalogRevision')::integer=NEW.catalog_revision
        AND (src->>'positionId')::uuid=NEW.source_position_id AND (src->>'purchaseId')::uuid=NEW.purchase_id
        AND (src->>'quantity')::integer=NEW.quantity AND (src->>'expectedRevision')::integer=NEW.purchase_revision-1
        AND src->>'confirmedLocationCode'=NEW.source_location_code;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='figure_input'; END IF;

    PERFORM 1 FROM brickvault.catalog WHERE id=NEW.catalog_id AND revision=NEW.catalog_revision
        AND (target_condition='used' OR condition='new') FOR SHARE;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='figure_catalog'; END IF;
    SELECT * INTO current_source FROM brickvault.figure_sources
    WHERE position_id=NEW.source_position_id AND purchase_id=NEW.purchase_id AND catalog_id=NEW.catalog_id
        AND catalog_revision=NEW.catalog_revision AND free_quantity>=NEW.quantity;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='figure_source'; END IF;
    IF current_source.currency<>target_currency THEN RAISE check_violation USING CONSTRAINT='figure_currency'; END IF;
    NEW.source_location_id := current_source.location_id;
    NEW.source_location_code := brickvault.confirm_location_label(
        NEW.source_location_id,NEW.source_location_code,true,'figure_bin');

    SELECT * INTO STRICT receipt FROM brickvault.deliveries WHERE id=current_source.delivery_id;
    NEW.source_delivery_id := receipt.id;
    NEW.basis_slots := brickvault.slice_basis_slots(brickvault.open_stock_basis_slots(receipt.id),0,NEW.quantity);
    IF (SELECT coalesce(sum(upper(span)-lower(span)),0) FROM unnest(NEW.basis_slots) AS spans(span))<>NEW.quantity THEN
        RAISE check_violation USING CONSTRAINT='figure_source';
    END IF;
    NEW.source_item_cost_minor := brickvault.basis_slot_amount(NEW.basis_slots,receipt.quantity,receipt.item_cost_minor);
    SELECT brickvault.basis_slot_amount(NEW.basis_slots,receipt.quantity,precision.known_item_cost_minor)
        INTO STRICT NEW.known_item_cost_minor
        FROM brickvault.financial_receipt_precision precision WHERE precision.delivery_id=receipt.id;
    RETURN NEW;
END;
$$;
CREATE TRIGGER capture_figure_input BEFORE INSERT ON brickvault.figure_inputs
    FOR EACH ROW EXECUTE FUNCTION brickvault.capture_figure_input();
REVOKE ALL ON FUNCTION brickvault.capture_figure_input() FROM PUBLIC;

CREATE OR REPLACE FUNCTION brickvault.guard_delivery() RETURNS trigger LANGUAGE plpgsql
    SET search_path=pg_catalog AS $$
DECLARE
    ordered integer;
    repair brickvault.figure_repairs%ROWTYPE;
    assembled_cost bigint;
BEGIN
    SELECT * INTO repair FROM brickvault.figure_repairs WHERE output_delivery_id=NEW.id;
    IF FOUND THEN
        -- A later catalog revision can be explicitly confirmed only for the
        -- same physical identity. The inspection itself is never rewritten.
        PERFORM 1 FROM brickvault.figure_bags b JOIN brickvault.deliveries original ON original.id=b.delivery_id
        JOIN brickvault.catalog c ON c.id=original.catalog_id AND c.revision=NEW.catalog_revision
        WHERE b.delivery_id=repair.bag_delivery_id AND original.purchase_id=NEW.purchase_id
            AND c.id=NEW.catalog_id AND c.integration_eligible AND c.item_type='minifigure'
            AND c.item_number=b.recorded_figure->>'itemNumber' AND c.source=b.recorded_figure->>'source'
            AND c.completeness=b.recorded_figure->>'completeness' AND c.completeness<>'incomplete'
            AND c.condition=b.recorded_figure->>'condition' AND c.color_state=b.recorded_figure->>'colorState'
            AND c.color_id IS NOT DISTINCT FROM (b.recorded_figure->>'colorId')::integer
            AND c.variant IS NOT DISTINCT FROM (b.recorded_figure->>'variant')
        FOR SHARE OF c;
        IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='figure_catalog'; END IF;
        IF NEW.command_id<>repair.command_id OR NEW.quantity<>1 OR
            (SELECT count(*) FROM brickvault.figure_inputs WHERE repair_id=repair.id) <>
            (SELECT count(*) FROM jsonb_array_elements(repair.replacements) AS parts(line)
                CROSS JOIN LATERAL jsonb_array_elements(line->'sources')) THEN
            RAISE check_violation USING CONSTRAINT='figure_output';
        END IF;

        SELECT CASE WHEN count(i.id)=count(i.known_item_cost_minor) THEN
            precision.known_item_cost_minor+coalesce(sum(i.known_item_cost_minor),0) END INTO STRICT assembled_cost
        FROM brickvault.financial_receipt_precision precision
        LEFT JOIN brickvault.figure_inputs i ON i.repair_id=repair.id
        WHERE precision.delivery_id=repair.bag_delivery_id GROUP BY precision.known_item_cost_minor;
        IF NEW.item_cost_minor IS DISTINCT FROM assembled_cost
            OR NEW.item_cost_scale_verified IS DISTINCT FROM (assembled_cost IS NOT NULL) THEN
            RAISE check_violation USING CONSTRAINT='figure_cost';
        END IF;
        RETURN NEW;
    END IF;

    IF EXISTS (
        SELECT 1 FROM brickvault.stock_part_out_outputs o JOIN brickvault.stock_part_outs p ON p.id=o.part_out_id
        JOIN brickvault.commands c ON c.command_id=o.child_command_id
        WHERE o.delivery_id=NEW.id AND o.child_command_id=NEW.command_id AND c.kind='part-out-output'
            AND c.entity_id=NEW.id AND p.purchase_id=NEW.purchase_id AND o.quantity=NEW.quantity
            AND o.catalog_id=NEW.catalog_id AND o.catalog_revision=NEW.catalog_revision
            AND o.item_cost_minor IS NOT DISTINCT FROM NEW.item_cost_minor
    ) THEN RETURN NEW; END IF;

    UPDATE brickvault.purchases SET revision = revision
    WHERE id = NEW.purchase_id RETURNING ordered_quantity INTO ordered;
    IF NEW.quantity + COALESCE((SELECT sum(d.quantity) FROM brickvault.deliveries d
                               WHERE d.purchase_id=NEW.purchase_id AND NOT EXISTS (
                                   SELECT 1 FROM brickvault.stock_part_out_outputs o WHERE o.delivery_id=d.id)
                               AND NOT EXISTS (SELECT FROM brickvault.figure_repairs WHERE output_delivery_id=d.id)), 0) > ordered THEN
        RAISE check_violation USING CONSTRAINT = 'receiving_quantity';
    END IF;
    IF NEW.catalog_id IS NOT NULL THEN
        SELECT revision INTO NEW.catalog_revision FROM brickvault.catalog
        WHERE id = NEW.catalog_id FOR SHARE;
        IF NOT FOUND THEN
            RAISE check_violation USING CONSTRAINT = 'receiving_catalog';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

-- A repair and its actual putaway share a transaction. No assembly or input
-- journal can outlive its evidence or complete against a different bag.
CREATE FUNCTION brickvault.require_figure_command() RETURNS trigger LANGUAGE plpgsql
    SET search_path=pg_catalog AS $$
BEGIN
    IF NEW.kind='figure-input' THEN
        PERFORM 1 FROM brickvault.figure_inputs i WHERE i.command_id=NEW.command_id AND i.id=NEW.entity_id
            AND i.purchase_revision=NEW.revision;
        IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='figure_input'; END IF;
    ELSE
        PERFORM 1 FROM brickvault.figure_repairs r JOIN brickvault.deliveries d
            ON d.id=r.output_delivery_id AND d.command_id=r.command_id
        JOIN brickvault.placements p ON p.delivery_id=d.id AND p.location_id=r.destination_location_id
        JOIN brickvault.commands j ON j.command_id=p.command_id AND j.entity_id=p.id
        WHERE r.command_id=NEW.command_id AND d.id=NEW.entity_id AND j.kind='putaway'
            AND j.revision=NEW.revision+1 AND p.catalog_revision=d.catalog_revision;
        IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='figure_output'; END IF;
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER require_figure_command AFTER INSERT ON brickvault.commands
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.kind IN ('figure-repair','figure-input'))
    EXECUTE FUNCTION brickvault.require_figure_command();
REVOKE ALL ON FUNCTION brickvault.require_figure_command() FROM PUBLIC;

CREATE OR REPLACE VIEW brickvault.financial_supplier_layers AS
SELECT d.id AS delivery_id,d.purchase_id,d.quantity,precision.known_item_cost_minor AS item_cost_minor,p.currency,p.ordered_quantity,d.catalog_id,
    a.occurred_at AS original_receipt_at,precision.raw_item_cost_minor,precision.item_cost_precision
FROM brickvault.deliveries d JOIN brickvault.purchases p ON p.id=d.purchase_id
JOIN brickvault.audit a ON a.command_id=d.command_id
JOIN brickvault.financial_receipt_precision precision ON precision.delivery_id=d.id
WHERE NOT EXISTS (SELECT FROM brickvault.stock_part_out_outputs o WHERE o.delivery_id=d.id)
    AND NOT EXISTS (SELECT FROM brickvault.figure_repairs WHERE output_delivery_id=d.id);

-- Every consumed slot contributes its entire share of any landed charge to
-- one output unit, even for a zero/unknown source price or a later invoice.
-- Coalesce slots picked from different bins of the same receipt.
CREATE OR REPLACE VIEW brickvault.financial_transform_weights AS
SELECT p.id AS transformation_id,p.source_delivery_id,p.basis_slots,
    CASE WHEN precision.known_item_cost_minor IS NOT NULL THEN p.source_item_cost_minor END AS denominator,
    p.residual_item_cost_minor,o.delivery_id AS child_delivery_id,o.quantity,o.item_cost_minor AS weight,
    coalesce(sum(o.item_cost_minor) OVER (PARTITION BY p.id ORDER BY o.line_id
        ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING),0) AS preceding_weight
FROM brickvault.stock_part_outs p JOIN brickvault.stock_part_out_outputs o ON o.part_out_id=p.id
JOIN brickvault.financial_receipt_precision precision ON precision.delivery_id=p.source_delivery_id
UNION ALL
SELECT r.id,f.source_delivery_id,range_agg(f.basis_slots),1,0,r.output_delivery_id,1,1,0::bigint
FROM brickvault.figure_repairs r JOIN brickvault.figure_consumption f ON f.repair_id=r.id
GROUP BY r.id,r.output_delivery_id,f.source_delivery_id;

-- An unallocated charge on a donor purchase affects the finished figure and
-- all subsequent transformations, even before it has any allocated slots.
CREATE VIEW brickvault.financial_layer_purchases AS
WITH RECURSIVE origins(delivery_id,purchase_id) AS (
    SELECT id,purchase_id FROM brickvault.deliveries
    UNION
    SELECT t.child_delivery_id,o.purchase_id FROM origins o
    JOIN brickvault.financial_transform_weights t ON t.source_delivery_id=o.delivery_id
)
SELECT delivery_id,purchase_id FROM origins;

CREATE OR REPLACE VIEW brickvault.financial_position_basis AS
WITH positions AS (
    SELECT p.id AS position_id,p.delivery_id,p.purchase_id,p.quantity,
        (sum(p.quantity) OVER (PARTITION BY p.delivery_id ORDER BY p.id)-p.quantity)::integer AS assigned_before
    FROM brickvault.current_placement_stock p WHERE p.quantity>0
), slices AS (
    SELECT p.*,precision.known_item_cost_minor AS item_cost_minor,precision.item_cost_precision,d.quantity AS delivery_quantity,b.currency,
        brickvault.slice_basis_slots(brickvault.open_stock_basis_slots(d.id),p.assigned_before,p.quantity) AS slots
    FROM positions p JOIN brickvault.deliveries d ON d.id=p.delivery_id JOIN brickvault.purchases b ON b.id=p.purchase_id
    JOIN brickvault.financial_receipt_precision precision ON precision.delivery_id=d.id
)
SELECT p.position_id,p.delivery_id,p.purchase_id,p.quantity,p.currency,
    CASE WHEN size.quantity=p.quantity THEN brickvault.basis_slot_amount(p.slots,p.delivery_quantity,p.item_cost_minor) END AS basis_minor,
    CASE WHEN size.quantity=p.quantity THEN totals.amount END AS landed_adjustment_minor,
    size.quantity=p.quantity AND totals.complete AS landed_coverage_complete,p.item_cost_precision,
    CASE WHEN size.quantity=p.quantity AND p.item_cost_minor IS NOT NULL THEN p.quantity ELSE 0 END AS known_basis_units
FROM slices p
CROSS JOIN LATERAL (SELECT coalesce(sum(upper(span)-lower(span)),0) quantity FROM unnest(p.slots) span) size
CROSS JOIN LATERAL (
    SELECT sum(brickvault.basis_slot_amount(p.slots,l.slot_denominator,l.slot_amount)) AS amount,
        coalesce(bool_and(l.slot_amount IS NOT NULL),true) AND NOT EXISTS(
            SELECT FROM brickvault.financial_invoice_residuals i WHERE i.purchase_id IN (
                SELECT origin.purchase_id FROM brickvault.financial_layer_purchases origin WHERE origin.delivery_id=p.delivery_id)
                AND (i.residual_minor IS NULL OR i.residual_minor<>0)) AS complete
    FROM brickvault.financial_cost_layers l WHERE l.delivery_id=p.delivery_id
) totals;

CREATE OR REPLACE VIEW brickvault.financial_receipt_basis AS
SELECT d.purchase_id,d.id AS delivery_id,d.reference,p.currency,d.quantity AS original_quantity,
    precision.known_item_cost_minor AS original_item_cost_minor,basis.open_count AS open_quantity,
    brickvault.basis_slot_amount(basis.open_slots,d.quantity,precision.known_item_cost_minor) AS remaining_item_cost_minor,
    adjustment.remaining AS remaining_landed_adjustment_minor,adjustment.lost AS known_lost_adjustment_minor,
    unresolved.amount AS unallocated_transform_adjustment_minor,adjustment.complete AS landed_coverage_complete,parent.source_delivery_id,
    precision.raw_item_cost_minor,precision.item_cost_precision,precision.root_delivery_id,
    CASE WHEN precision.known_item_cost_minor IS NOT NULL THEN basis.open_count ELSE 0 END AS known_basis_units
FROM brickvault.deliveries d JOIN brickvault.purchases p ON p.id=d.purchase_id
JOIN brickvault.financial_receipt_precision precision ON precision.delivery_id=d.id
LEFT JOIN brickvault.delivery_part_out_balances parent ON parent.delivery_id=d.id
CROSS JOIN LATERAL (
    SELECT brickvault.open_stock_basis_slots(d.id) open_slots,
        (SELECT coalesce(range_agg(basis_slots),'{}'::int4multirange)
            FROM brickvault.active_stock_loss_basis b WHERE b.delivery_id=d.id) lost_slots
) slots
CROSS JOIN LATERAL (
    SELECT slots.open_slots,coalesce(sum(upper(span)-lower(span)),0)::integer open_count FROM unnest(slots.open_slots) span
) basis
CROSS JOIN LATERAL (
    SELECT
        sum(brickvault.basis_slot_amount(slots.open_slots,l.slot_denominator,l.slot_amount)) remaining,
        sum(brickvault.basis_slot_amount(slots.lost_slots,l.slot_denominator,l.slot_amount)) lost,
        coalesce(bool_and(l.slot_amount IS NOT NULL),true) AND NOT EXISTS (
            SELECT FROM brickvault.financial_invoice_residuals i WHERE i.purchase_id IN (
                SELECT origin.purchase_id FROM brickvault.financial_layer_purchases origin WHERE origin.delivery_id=d.id)
               AND (i.residual_minor IS NULL OR i.residual_minor<>0)) complete
    FROM brickvault.financial_cost_layers l WHERE l.delivery_id=d.id
) adjustment
CROSS JOIN LATERAL (SELECT sum(a.unresolved_minor)::bigint amount FROM brickvault.financial_transform_adjustments a
    WHERE a.source_delivery_id=d.id) unresolved;
