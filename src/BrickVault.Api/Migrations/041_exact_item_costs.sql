-- Cost amounts remain denominated in the purchase currency's minor unit.
-- Preserve the original integer slot boundary on every historical receipt,
-- including still-open slots. Fractional precision belongs to each new layer,
-- even when a group of thousandth-unit costs sums to an integer.
DROP VIEW brickvault.financial_position_basis, brickvault.financial_receipt_basis,
    brickvault.financial_custody_adjustments, brickvault.financial_layer_purchases;
DROP VIEW brickvault.financial_transform_adjustments, brickvault.financial_custody,
    brickvault.financial_invoice_residuals, brickvault.financial_cost_layers;
DROP VIEW brickvault.financial_component_allocations, brickvault.financial_transform_weights;
DROP VIEW brickvault.financial_supplier_layers;
DROP VIEW brickvault.financial_receipt_precision, brickvault.delivery_part_out_balances,
    brickvault.delivery_loss_balances, brickvault.fulfillment_delivery_totals;
DROP VIEW brickvault.figure_consumption, brickvault.fulfillment_shipped_basis;

-- An unrestricted numeric type permits rejecting overly fine inputs before
-- PostgreSQL could round them to the declared scale of a fixed-scale column.
ALTER TABLE brickvault.deliveries
    ALTER COLUMN item_cost_minor TYPE numeric,
    ADD COLUMN item_cost_extra_digits integer NOT NULL DEFAULT 0;
ALTER TABLE brickvault.deliveries ADD CONSTRAINT delivery_item_cost_precision CHECK (
    item_cost_extra_digits BETWEEN 0 AND 3
    AND (item_cost_minor IS NOT NULL OR item_cost_extra_digits=0)
    AND item_cost_minor IS NOT DISTINCT FROM trunc(item_cost_minor,item_cost_extra_digits));
ALTER TABLE brickvault.stock_loss_postings
    ALTER COLUMN allocated_item_cost_minor TYPE numeric,
    ALTER COLUMN remaining_delivery_item_cost_minor TYPE numeric;
ALTER TABLE brickvault.stock_loss_recoveries ALTER COLUMN restored_item_cost_minor TYPE numeric;
ALTER TABLE brickvault.stock_loss_recovery_allocations ALTER COLUMN restored_item_cost_minor TYPE numeric;
ALTER TABLE brickvault.stock_part_outs
    ALTER COLUMN source_item_cost_minor TYPE numeric,
    ALTER COLUMN residual_item_cost_minor TYPE numeric;
ALTER TABLE brickvault.stock_part_out_outputs ALTER COLUMN item_cost_minor TYPE numeric;
ALTER TABLE brickvault.stock_loss_part_out_context ALTER COLUMN prior_transformed_item_cost_minor TYPE numeric;
ALTER TABLE brickvault.fulfillment_movements ALTER COLUMN item_cost_minor TYPE numeric;
ALTER TABLE brickvault.figure_inputs
    ALTER COLUMN source_item_cost_minor TYPE numeric,
    ALTER COLUMN known_item_cost_minor TYPE numeric;

-- Frozen from offer-currency-scales.json. The default currency scale is two.
CREATE FUNCTION brickvault.item_cost_extra_digits(currency text)
RETURNS integer LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE SET search_path=pg_catalog AS $$
    SELECT CASE
        WHEN currency IN ('BIF','CLP','DJF','GNF','ISK','JPY','KMF','KRW','PYG',
                          'RWF','UGX','UYI','VND','VUV','XAF','XOF','XPF') THEN 3
        WHEN currency IN ('BHD','IQD','JOD','KWD','LYD','OMR','TND','CLF','UYW') THEN 0
        ELSE 1 END
$$;

-- The original three-argument function continues to apportion whole-minor
-- invoice charges. For item costs, take the exact cumulative quotient at
-- each endpoint in the receipt's smallest unit. Multiplication by the
-- quantum converts back without carrying a division's artificial scale.
CREATE FUNCTION brickvault.basis_slot_amount(
    slots int4multirange, receipt_quantity integer, receipt_basis numeric, extra_digits integer)
RETURNS numeric LANGUAGE plpgsql IMMUTABLE STRICT PARALLEL SAFE SET search_path=pg_catalog AS $$
DECLARE
    units numeric;
    quantum numeric;
BEGIN
    IF extra_digits NOT BETWEEN 0 AND 3 OR receipt_quantity<1
        OR receipt_basis NOT BETWEEN 0 AND 100000000 OR receipt_basis<>trunc(receipt_basis,extra_digits) THEN
        RAISE check_violation USING CONSTRAINT='delivery_item_cost_precision';
    END IF;
    quantum := (ARRAY[1,0.1,0.01,0.001])[extra_digits+1];
    units := div(receipt_basis,quantum);
    RETURN (
        SELECT coalesce(sum(div(units*upper(span),receipt_quantity)
                           -div(units*lower(span),receipt_quantity)),0)*quantum
        FROM unnest(slots) AS spans(span)
    );
END;
$$;

CREATE VIEW brickvault.delivery_loss_balances AS
SELECT d.id AS delivery_id,lost.quantity AS gross_lost_quantity,recovered.quantity AS recovered_quantity,
    (lost.quantity-recovered.quantity)::integer AS active_lost_quantity,
    CASE WHEN d.item_cost_minor IS NOT NULL THEN lost.basis END AS gross_allocated_item_cost_minor,
    CASE WHEN d.item_cost_minor IS NOT NULL THEN recovered.basis END AS restored_item_cost_minor,
    CASE WHEN d.item_cost_minor IS NOT NULL THEN lost.basis-recovered.basis END AS active_allocated_item_cost_minor
FROM brickvault.deliveries d
CROSS JOIN LATERAL (
    SELECT COALESCE(sum(l.lost_quantity),0) AS quantity,COALESCE(sum(l.allocated_item_cost_minor::numeric),0) AS basis
    FROM brickvault.stock_loss_postings l WHERE l.delivery_id=d.id
) lost
CROSS JOIN LATERAL (
    SELECT COALESCE(sum(r.saleable_quantity+r.quarantine_quantity),0) AS quantity,
        COALESCE(sum(r.restored_item_cost_minor::numeric),0) AS basis
    FROM brickvault.stock_loss_postings l JOIN brickvault.stock_loss_recoveries r ON r.loss_id=l.id
    WHERE l.delivery_id=d.id
) recovered;

CREATE VIEW brickvault.figure_consumption AS
SELECT r.id AS repair_id,r.bag_delivery_id AS source_delivery_id,1 AS quantity,
    int4multirange(int4range(0,1,'[)')) AS basis_slots,d.item_cost_minor AS source_item_cost_minor
FROM brickvault.figure_repairs r JOIN brickvault.deliveries d ON d.id=r.bag_delivery_id
UNION ALL
SELECT repair_id,source_delivery_id,quantity,basis_slots,source_item_cost_minor FROM brickvault.figure_inputs;

CREATE VIEW brickvault.delivery_part_out_balances AS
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
        COALESCE(sum(x.source_item_cost_minor),0) AS basis
    FROM (
        SELECT quantity,source_item_cost_minor FROM brickvault.stock_part_outs WHERE source_delivery_id=d.id
        UNION ALL SELECT quantity,source_item_cost_minor FROM brickvault.figure_consumption WHERE source_delivery_id=d.id
    ) x
) used;

CREATE VIEW brickvault.fulfillment_shipped_basis AS
SELECT position_id,range_agg(basis_slots) FILTER(WHERE to_state='shipped') -
    coalesce(range_agg(basis_slots) FILTER(WHERE from_state='shipped'),'{}'::int4multirange) AS slots,
    sum(CASE WHEN to_state='shipped' THEN quantity ELSE -quantity END)::integer AS net_quantity,
    sum(CASE WHEN to_state='shipped' THEN item_cost_minor ELSE -item_cost_minor END) AS net_item_cost_minor
FROM brickvault.fulfillment_movements WHERE basis_slots IS NOT NULL GROUP BY position_id,pick_id,parcel_id;

CREATE VIEW brickvault.fulfillment_delivery_totals AS
WITH custody AS (
 SELECT p.delivery_id,coalesce(sum(b.quantity) FILTER(WHERE b.state IN ('picked','packed','recovery')),0)::integer AS outside_bin,
    coalesce(sum(b.quantity) FILTER(WHERE b.state IN ('picked','packed')),0)::integer AS buyer_custody,
    coalesce(sum(b.quantity) FILTER(WHERE b.state='recovery'),0)::integer AS recovery
 FROM brickvault.fulfillment_balances b JOIN brickvault.current_placement_stock p ON p.id=b.position_id GROUP BY p.delivery_id
), shipped AS (
 SELECT p.delivery_id,sum(b.net_quantity)::integer AS dispatched,sum(b.net_item_cost_minor) AS cogs
 FROM brickvault.fulfillment_shipped_basis b JOIN brickvault.current_placement_stock p ON p.id=b.position_id GROUP BY p.delivery_id
)
SELECT delivery_id,coalesce(outside_bin,0) AS outside_bin,coalesce(buyer_custody,0) AS buyer_custody,
    coalesce(recovery,0) AS recovery,coalesce(dispatched,0) AS dispatched,cogs
FROM custody FULL JOIN shipped USING(delivery_id);

-- An output allocation inherits the interpretation of its input ledger. An
-- ambiguous nonzero ancestor cannot yield known basis even in a zero-cost child.
CREATE VIEW brickvault.financial_receipt_precision AS
WITH RECURSIVE lineage AS (
    SELECT d.id AS delivery_id,d.id AS root_delivery_id,
        d.item_cost_minor AS raw_item_cost_minor,
        -- The legacy classifier distinguishes absent, zero and nonzero
        -- amounts. Never round a positive fraction to invariant zero.
        brickvault.recorded_money_precision(p.currency,
            CASE WHEN d.item_cost_minor=0 THEN 0 WHEN d.item_cost_minor IS NOT NULL THEN 1 END,
            d.item_cost_scale_verified) AS item_cost_precision
    FROM brickvault.deliveries d JOIN brickvault.purchases p ON p.id=d.purchase_id
    WHERE NOT EXISTS (SELECT FROM brickvault.stock_part_out_outputs o WHERE o.delivery_id=d.id)
    UNION ALL
    SELECT child.id,source.root_delivery_id,child.item_cost_minor,
        CASE WHEN child.item_cost_minor IS NULL THEN 'unrecorded' ELSE source.item_cost_precision END
    FROM lineage source JOIN brickvault.stock_part_outs t ON t.source_delivery_id=source.delivery_id
    JOIN brickvault.stock_part_out_outputs o ON o.part_out_id=t.id JOIN brickvault.deliveries child ON child.id=o.delivery_id
)
SELECT *,CASE WHEN item_cost_precision NOT IN ('unrecorded','precision-unknown') THEN raw_item_cost_minor END AS known_item_cost_minor
FROM lineage;

CREATE VIEW brickvault.financial_supplier_layers AS
SELECT d.id AS delivery_id,d.purchase_id,d.quantity,precision.known_item_cost_minor AS item_cost_minor,p.currency,p.ordered_quantity,d.catalog_id,
    a.occurred_at AS original_receipt_at,precision.raw_item_cost_minor,precision.item_cost_precision
FROM brickvault.deliveries d JOIN brickvault.purchases p ON p.id=d.purchase_id
JOIN brickvault.audit a ON a.command_id=d.command_id
JOIN brickvault.financial_receipt_precision precision ON precision.delivery_id=d.id
WHERE NOT EXISTS (SELECT FROM brickvault.stock_part_out_outputs o WHERE o.delivery_id=d.id)
    AND NOT EXISTS (SELECT FROM brickvault.figure_repairs WHERE output_delivery_id=d.id);

CREATE VIEW brickvault.financial_component_allocations AS
SELECT x.id AS allocation_id,x.component_id,s.delivery_id,s.purchase_id,s.currency,s.quantity,
    CASE WHEN i.amount_minor IS NULL THEN NULL
        WHEN i.component_kind='discount' THEN -x.amount_minor ELSE x.amount_minor END AS amount_minor,
    x.evidence,x.recorded_at,
    CASE WHEN i.effective_date IS NULL THEN x.recorded_at
         ELSE greatest(i.effective_at,s.original_receipt_at) END AS effective_at
FROM brickvault.financial_invoice_allocations x
JOIN brickvault.financial_supplier_layers s USING(delivery_id)
JOIN brickvault.financial_invoice_components i ON i.id=x.component_id
UNION ALL
SELECT i.id,i.id,s.delivery_id,s.purchase_id,s.currency,s.quantity,i.amount_minor,'Single complete supplier receipt',
    greatest(i.recorded_at,s.original_receipt_at),greatest(i.effective_at,s.original_receipt_at)
FROM brickvault.financial_invoice_components i JOIN brickvault.financial_supplier_layers s USING(purchase_id)
WHERE s.quantity=s.ordered_quantity AND s.catalog_id IS NOT NULL AND i.component_kind<>'unclassified'
    AND i.amount_minor IS NOT NULL
    AND NOT EXISTS(SELECT FROM brickvault.financial_invoice_allocations x WHERE x.component_id=i.id);

CREATE VIEW brickvault.financial_invoice_residuals AS
SELECT i.*, p.revision AS purchase_revision,
    i.amount_minor-coalesce(t.allocated_amount_minor,0) AS residual_minor
FROM brickvault.financial_invoice_components i JOIN brickvault.purchases p ON p.id=i.purchase_id
LEFT JOIN LATERAL (
    SELECT sum(a.amount_minor) allocated_amount_minor FROM brickvault.financial_component_allocations a WHERE a.component_id=i.id
) t ON true;

-- Every consumed slot contributes its entire share of any landed charge to
-- one output unit, even for a zero/unknown source price or a later invoice.
-- Coalesce slots picked from different bins of the same receipt.
CREATE VIEW brickvault.financial_transform_weights AS
SELECT p.id AS transformation_id,p.source_delivery_id,p.basis_slots,
    CASE WHEN precision.known_item_cost_minor IS NOT NULL THEN p.source_item_cost_minor END AS denominator,
    p.residual_item_cost_minor,o.delivery_id AS child_delivery_id,o.quantity,o.item_cost_minor AS weight,
    coalesce(sum(o.item_cost_minor) OVER (PARTITION BY p.id ORDER BY o.line_id
        ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING),0) AS preceding_weight
FROM brickvault.stock_part_outs p JOIN brickvault.stock_part_out_outputs o ON o.part_out_id=p.id
JOIN brickvault.financial_receipt_precision precision ON precision.delivery_id=p.source_delivery_id
UNION ALL
SELECT r.id,f.source_delivery_id,range_agg(f.basis_slots),1,0,r.output_delivery_id,1,1,0::numeric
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

-- Child adjustments follow the documented monetary split. An unknown or zero
-- source denominator keeps the charge with the source transform for review.
-- Use div() at both cumulative boundaries so fractional weights retain
-- the original whole-minor rule for both positive charges and discounts.
CREATE VIEW brickvault.financial_cost_layers AS
WITH RECURSIVE layer AS (
    SELECT a.allocation_id,a.component_id,a.delivery_id,a.purchase_id,a.currency,
        a.quantity AS slot_denominator,a.amount_minor AS slot_amount
    FROM brickvault.financial_component_allocations a
    UNION ALL
    SELECT l.allocation_id,l.component_id,t.child_delivery_id,l.purchase_id,l.currency,t.quantity,
        CASE WHEN amount.minor=0 THEN 0
            WHEN t.denominator>0 AND t.weight IS NOT NULL THEN
                (div(amount.minor*(t.preceding_weight+t.weight),t.denominator)
                    -div(amount.minor*t.preceding_weight,t.denominator))::integer END
    FROM layer l JOIN brickvault.financial_transform_weights t ON t.source_delivery_id=l.delivery_id
    CROSS JOIN LATERAL (
        SELECT brickvault.basis_slot_amount(t.basis_slots,l.slot_denominator,l.slot_amount) AS minor
    ) amount
)
SELECT * FROM layer;

CREATE VIEW brickvault.financial_transform_adjustments AS
SELECT p.id AS transformation_id,p.source_delivery_id,l.component_id,l.allocation_id,l.purchase_id,l.currency,
    CASE WHEN precision.known_item_cost_minor IS NOT NULL AND p.source_item_cost_minor>0 THEN source.amount -
        div(source.amount*(p.source_item_cost_minor-coalesce(p.residual_item_cost_minor,0)),p.source_item_cost_minor)::bigint
        WHEN source.amount=0 THEN 0 END AS residual_minor,
    CASE WHEN (precision.known_item_cost_minor IS NULL OR coalesce(p.source_item_cost_minor,0)=0)
        AND source.amount<>0 THEN source.amount END AS unresolved_minor,
    greatest(a.occurred_at,i.effective_at) AS effective_at
FROM brickvault.stock_part_outs p JOIN brickvault.financial_cost_layers l ON l.delivery_id=p.source_delivery_id
JOIN brickvault.financial_receipt_precision precision ON precision.delivery_id=p.source_delivery_id
JOIN brickvault.audit a ON a.command_id=p.command_id JOIN brickvault.financial_component_allocations i ON i.allocation_id=l.allocation_id
CROSS JOIN LATERAL (
    SELECT brickvault.basis_slot_amount(p.basis_slots,l.slot_denominator,l.slot_amount) AS amount
) source;

CREATE VIEW brickvault.financial_position_basis AS
WITH positions AS (
    SELECT p.id AS position_id,p.delivery_id,p.purchase_id,p.quantity,
        (sum(p.quantity) OVER (PARTITION BY p.delivery_id ORDER BY p.id)-p.quantity)::integer AS assigned_before
    FROM brickvault.current_placement_stock p WHERE p.quantity>0
), slices AS (
    SELECT p.*,precision.known_item_cost_minor AS item_cost_minor,precision.item_cost_precision,d.quantity AS delivery_quantity,
        d.item_cost_extra_digits,b.currency,
        brickvault.slice_basis_slots(brickvault.open_stock_basis_slots(d.id),p.assigned_before,p.quantity) AS slots
    FROM positions p JOIN brickvault.deliveries d ON d.id=p.delivery_id JOIN brickvault.purchases b ON b.id=p.purchase_id
    JOIN brickvault.financial_receipt_precision precision ON precision.delivery_id=d.id
)
SELECT p.position_id,p.delivery_id,p.purchase_id,p.quantity,p.currency,
    CASE WHEN size.quantity=p.quantity THEN brickvault.basis_slot_amount(p.slots,p.delivery_quantity,p.item_cost_minor,p.item_cost_extra_digits) END AS basis_minor,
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

CREATE VIEW brickvault.financial_receipt_basis AS
SELECT d.purchase_id,d.id AS delivery_id,d.reference,p.currency,d.quantity AS original_quantity,
    precision.known_item_cost_minor AS original_item_cost_minor,basis.open_count AS open_quantity,
    brickvault.basis_slot_amount(basis.open_slots,d.quantity,precision.known_item_cost_minor,d.item_cost_extra_digits) AS remaining_item_cost_minor,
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

CREATE VIEW brickvault.financial_custody AS
SELECT m.id,m.event_id,m.order_id,m.pick_id,m.inventory_id,m.position_id,m.offer_id,m.parcel_id,
    p.delivery_id,p.purchase_id,b.currency,m.quantity,m.basis_slots,
    CASE WHEN precision.known_item_cost_minor IS NOT NULL THEN m.item_cost_minor END AS item_cost_minor,
    e.recorded_at,e.revision AS custody_revision,e.order_revision,
    original.basis_mode,original.evidence AS fifo_evidence,
    m.to_state='shipped' AS shipped,m.item_cost_minor AS raw_item_cost_minor,precision.item_cost_precision
FROM brickvault.fulfillment_movements m JOIN brickvault.fulfillment_events e ON e.id=m.event_id
JOIN brickvault.fulfillment_events original ON original.id=m.pick_id
JOIN brickvault.current_placement_stock p ON p.id=m.position_id
JOIN brickvault.purchases b ON b.id=p.purchase_id
JOIN brickvault.financial_receipt_precision precision ON precision.delivery_id=p.delivery_id
WHERE m.basis_slots IS NOT NULL;

CREATE VIEW brickvault.financial_custody_adjustments AS
-- An existing invoice component follows the exact handoff/return slots. A later
-- component applies once to the net-dispatched original slots at its own date.
SELECT m.id,l.component_id,l.allocation_id,m.order_id,m.order_revision,m.purchase_id,m.delivery_id,m.position_id,
    m.parcel_id,m.inventory_id,m.offer_id,m.currency,m.recorded_at,m.basis_slots,
    (CASE WHEN m.shipped THEN -1 ELSE 1 END) *
        brickvault.basis_slot_amount(m.basis_slots,l.slot_denominator,l.slot_amount)::bigint AS amount_minor
FROM brickvault.financial_custody m JOIN brickvault.financial_cost_layers l ON l.delivery_id=m.delivery_id
JOIN brickvault.financial_component_allocations i ON i.allocation_id=l.allocation_id
WHERE i.effective_at<=m.recorded_at
UNION ALL
SELECT shipped.id,l.component_id,l.allocation_id,shipped.order_id,shipped.order_revision,shipped.purchase_id,shipped.delivery_id,shipped.position_id,
    shipped.parcel_id,shipped.inventory_id,shipped.offer_id,shipped.currency,i.effective_at,balance.slots,
    -brickvault.basis_slot_amount(balance.slots,l.slot_denominator,l.slot_amount)::bigint
FROM brickvault.financial_custody shipped JOIN brickvault.financial_cost_layers l ON l.delivery_id=shipped.delivery_id
JOIN brickvault.financial_component_allocations i ON i.allocation_id=l.allocation_id
CROSS JOIN LATERAL (
    SELECT shipped.basis_slots-coalesce(range_agg(ret.basis_slots),'{}'::int4multirange) AS slots
    FROM brickvault.financial_custody ret
    WHERE ret.pick_id=shipped.pick_id AND ret.parcel_id=shipped.parcel_id AND NOT ret.shipped AND ret.recorded_at<i.effective_at
) balance
WHERE shipped.shipped AND i.effective_at>shipped.recorded_at AND NOT isempty(balance.slots);

-- Replace the bodies of the existing trigger functions in place. This
-- preserves the guarded column grants, trigger order and deferred timing.

CREATE OR REPLACE FUNCTION brickvault.guard_delivery() RETURNS trigger LANGUAGE plpgsql
    SET search_path=pg_catalog AS $$
DECLARE
    ordered integer;
    repair brickvault.figure_repairs%ROWTYPE;
    assembled_cost numeric;
    assembled_digits integer;
    currency_digits integer;
BEGIN
    SELECT brickvault.item_cost_extra_digits(currency) INTO STRICT currency_digits
    FROM brickvault.purchases WHERE id=NEW.purchase_id;
    IF NEW.item_cost_extra_digits NOT IN (0,currency_digits) THEN
        RAISE check_violation USING CONSTRAINT='delivery_item_cost_precision';
    END IF;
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
            precision.known_item_cost_minor+coalesce(sum(i.known_item_cost_minor),0) END,
            greatest(bag.item_cost_extra_digits,max(donor.item_cost_extra_digits))
        INTO STRICT assembled_cost,assembled_digits
        FROM brickvault.financial_receipt_precision precision
        JOIN brickvault.deliveries bag ON bag.id=precision.delivery_id
        LEFT JOIN brickvault.figure_inputs i ON i.repair_id=repair.id
        LEFT JOIN brickvault.deliveries donor ON donor.id=i.source_delivery_id
        WHERE precision.delivery_id=repair.bag_delivery_id
        GROUP BY precision.known_item_cost_minor,bag.item_cost_extra_digits;
        IF NEW.item_cost_minor IS DISTINCT FROM assembled_cost
            OR (assembled_cost IS NOT NULL AND NEW.item_cost_extra_digits<>assembled_digits)
            OR NEW.item_cost_scale_verified IS DISTINCT FROM (assembled_cost IS NOT NULL) THEN
            RAISE check_violation USING CONSTRAINT='figure_cost';
        END IF;
        RETURN NEW;
    END IF;

    SELECT CASE WHEN source.item_cost_precision='precision-unknown' THEN 0 ELSE currency_digits END
    INTO currency_digits
    FROM brickvault.stock_part_out_outputs o JOIN brickvault.stock_part_outs p ON p.id=o.part_out_id
    JOIN brickvault.commands c ON c.command_id=o.child_command_id
    JOIN brickvault.financial_receipt_precision source ON source.delivery_id=p.source_delivery_id
    WHERE o.delivery_id=NEW.id AND o.child_command_id=NEW.command_id AND c.kind='part-out-output'
        AND c.entity_id=NEW.id AND p.purchase_id=NEW.purchase_id AND o.quantity=NEW.quantity
        AND o.catalog_id=NEW.catalog_id AND o.catalog_revision=NEW.catalog_revision
        AND o.item_cost_minor IS NOT DISTINCT FROM NEW.item_cost_minor;
    IF FOUND THEN
        IF NEW.item_cost_minor IS NOT NULL AND NEW.item_cost_extra_digits<>currency_digits THEN
            RAISE check_violation USING CONSTRAINT='delivery_item_cost_precision';
        END IF;
        RETURN NEW;
    END IF;

    IF NEW.item_cost_extra_digits<>0 AND NOT NEW.item_cost_scale_verified THEN
        RAISE check_violation USING CONSTRAINT='delivery_item_cost_precision';
    END IF;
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

CREATE OR REPLACE FUNCTION brickvault.capture_stock_part_out() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    stock brickvault.current_placement_stock%ROWTYPE;
    catalog brickvault.catalog%ROWTYPE;
    delivery brickvault.deliveries%ROWTYPE;
    committed integer;
BEGIN
    UPDATE brickvault.purchases SET revision=revision+1
    WHERE id=NEW.purchase_id AND revision=NEW.expected_purchase_revision;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='part_out_revision'; END IF;
    SELECT * INTO stock FROM brickvault.current_placement_stock
    WHERE id=NEW.source_position_id AND purchase_id=NEW.purchase_id AND location_id=NEW.source_location_id;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='part_out_scope'; END IF;
    NEW.source_location_code := brickvault.confirm_location_label(
        NEW.source_location_id,NEW.source_location_code,false,'part_out_bin');
    SELECT * INTO catalog FROM brickvault.catalog
    WHERE id=NEW.source_catalog_id AND id=stock.catalog_id AND revision=NEW.source_catalog_revision FOR SHARE;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='part_out_catalog'; END IF;
    IF EXISTS (SELECT 1 FROM brickvault.stock_shortage_cases
        WHERE position_id=stock.id AND resolved_by_command_id IS NULL) THEN
        RAISE check_violation USING CONSTRAINT='stock_shortage_open';
    END IF;
    SELECT COALESCE((SELECT sum(quantity) FROM brickvault.current_offer_backing WHERE placement_id=stock.id),0)
        + COALESCE((SELECT sum(remaining_quantity) FROM brickvault.current_build_holds WHERE position_id=stock.id),0)
        + COALESCE((SELECT quantity FROM brickvault.current_position_quarantine WHERE position_id=stock.id),0) INTO committed;
    IF NEW.quantity>stock.quantity-committed THEN RAISE check_violation USING CONSTRAINT='part_out_amount'; END IF;

    SELECT * INTO STRICT delivery FROM brickvault.deliveries WHERE id=stock.delivery_id;
    NEW.source_delivery_id := delivery.id;
    NEW.recorded_source_catalog := brickvault.part_out_catalog_snapshot(catalog);
    NEW.basis_slots := brickvault.slice_basis_slots(brickvault.open_stock_basis_slots(delivery.id),0,NEW.quantity);
    IF (SELECT COALESCE(sum(upper(span)-lower(span)),0) FROM unnest(NEW.basis_slots) AS spans(span))<>NEW.quantity THEN
        RAISE check_violation USING CONSTRAINT='part_out_amount';
    END IF;
    NEW.source_item_cost_minor := brickvault.basis_slot_amount(NEW.basis_slots,delivery.quantity,delivery.item_cost_minor,delivery.item_cost_extra_digits);
    IF (NEW.source_item_cost_minor IS NULL)<>(NEW.residual_item_cost_minor IS NULL)
        OR NEW.residual_item_cost_minor>NEW.source_item_cost_minor THEN
        RAISE check_violation USING CONSTRAINT='part_out_cost_mismatch';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION brickvault.require_stock_part_out() RETURNS trigger LANGUAGE plpgsql
    SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    source_digest bytea;
    produced bigint;
    same_identity_quantity bigint;
    described bigint;
    allocated numeric;
    child_digits integer;
    known_outputs bigint;
    destination record;
BEGIN
    SELECT c.digest INTO source_digest FROM brickvault.commands c JOIN brickvault.audit a USING(command_id)
    WHERE c.command_id=NEW.command_id AND c.kind='part-out' AND c.entity_id=NEW.id
        AND c.revision-1=NEW.expected_purchase_revision;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='part_out_receipt_required'; END IF;
    SELECT COALESCE(sum(quantity),0),COALESCE(sum(item_cost_minor),0),count(item_cost_minor),
        COALESCE(sum(quantity) FILTER (WHERE catalog_id=NEW.source_catalog_id),0)
    INTO produced,allocated,known_outputs,same_identity_quantity
    FROM brickvault.stock_part_out_outputs WHERE part_out_id=NEW.id;
    SELECT COALESCE(sum(quantity),0) INTO described FROM brickvault.stock_part_out_residuals WHERE part_out_id=NEW.id;
    IF same_identity_quantity>NEW.quantity THEN
        RAISE check_violation USING CONSTRAINT='part_out_identity_gain';
    END IF;
    IF produced NOT BETWEEN 1 AND 1000000 OR described>1000000 THEN
        RAISE check_violation USING CONSTRAINT='part_out_amount';
    END IF;
    -- The parent consumes historical slots at its recorded granularity.
    -- Keep whole raw units throughout an unattested lineage. Only a known
    -- currency scale permits splitting the resulting amount to a thousandth.
    SELECT CASE WHEN source.item_cost_precision='precision-unknown' THEN 0
                ELSE brickvault.item_cost_extra_digits(p.currency) END INTO STRICT child_digits
    FROM brickvault.purchases p CROSS JOIN brickvault.financial_receipt_precision source
    WHERE p.id=NEW.purchase_id AND source.delivery_id=NEW.source_delivery_id;
    IF NEW.residual_item_cost_minor<>trunc(NEW.residual_item_cost_minor,child_digits)
        OR EXISTS (SELECT FROM brickvault.stock_part_out_outputs WHERE part_out_id=NEW.id
                   AND item_cost_minor<>trunc(item_cost_minor,child_digits)) THEN
        RAISE check_violation USING CONSTRAINT='part_out_cost_mismatch';
    END IF;
    IF (NEW.source_item_cost_minor IS NULL AND known_outputs>0)
        OR (NEW.source_item_cost_minor IS NOT NULL AND allocated+NEW.residual_item_cost_minor<>NEW.source_item_cost_minor) THEN
        RAISE check_violation USING CONSTRAINT='part_out_cost_mismatch';
    END IF;

    -- Source and output location locks were taken during capture. Acquire the entire stock
    -- lock set before calculating room so two batches crossing several bins cannot deadlock.
    PERFORM brickvault.lock_location_capacity_fences(ARRAY(
        SELECT NEW.source_location_id
        UNION
        SELECT location_id FROM brickvault.stock_part_out_outputs WHERE part_out_id=NEW.id
    ));
    FOR destination IN
        SELECT location_id,sum(quantity) AS quantity FROM brickvault.stock_part_out_outputs
        WHERE part_out_id=NEW.id GROUP BY location_id ORDER BY location_id
    LOOP
        PERFORM brickvault.check_location_capacity(destination.location_id,destination.quantity,
            CASE WHEN NEW.source_location_id=destination.location_id THEN NEW.quantity ELSE 0 END);
    END LOOP;

    -- Each child receipt is a genuine typed output from this signed transformation.
    INSERT INTO brickvault.commands(command_id,kind,digest,entity_id,revision,correlation_id)
    SELECT child_command_id,'part-out-output',sha256(source_digest||uuid_send(line_id)),delivery_id,
        NEW.expected_purchase_revision+1,gen_random_uuid()
    FROM brickvault.stock_part_out_outputs WHERE part_out_id=NEW.id ORDER BY line_id;
    INSERT INTO brickvault.audit(command_id,actor)
    SELECT child_command_id,'operator' FROM brickvault.stock_part_out_outputs WHERE part_out_id=NEW.id ORDER BY line_id;

    INSERT INTO brickvault.deliveries(id,command_id,purchase_id,reference,quantity,catalog_id,catalog_revision,
        item_cost_minor,item_cost_extra_digits)
    SELECT delivery_id,child_command_id,NEW.purchase_id,'Part-out '||delivery_id::text,
        quantity,catalog_id,catalog_revision,item_cost_minor,CASE WHEN item_cost_minor IS NULL THEN 0 ELSE child_digits END
    FROM brickvault.stock_part_out_outputs WHERE part_out_id=NEW.id ORDER BY line_id;
    INSERT INTO brickvault.placements(id,command_id,purchase_id,delivery_id,catalog_id,catalog_revision,
        confirmed_catalog_revision,location_id,location_code,quantity)
    SELECT position_id,child_command_id,NEW.purchase_id,delivery_id,catalog_id,catalog_revision,
        catalog_revision,location_id,location_code,quantity
    FROM brickvault.stock_part_out_outputs WHERE part_out_id=NEW.id ORDER BY line_id;

    INSERT INTO brickvault.stock_quarantines(id,command_id,purchase_id,position_id,location_id,location_code,
        catalog_id,catalog_revision,recorded_catalog,expected_purchase_revision,quantity,reason)
    SELECT position_id,child_command_id,NEW.purchase_id,position_id,location_id,location_code,catalog_id,catalog_revision,
        recorded_catalog,NEW.expected_purchase_revision,quantity,NEW.reason
    FROM brickvault.stock_part_out_outputs WHERE part_out_id=NEW.id AND disposition='retained' ORDER BY line_id;
    RETURN NULL;
END;
$$;

CREATE OR REPLACE FUNCTION brickvault.capture_stock_loss() RETURNS trigger LANGUAGE plpgsql
    SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    stock brickvault.current_placement_stock%ROWTYPE;
    witness brickvault.stock_count_observations%ROWTYPE;
    delivery brickvault.deliveries%ROWTYPE;
    active_basis numeric;
    had_recovery boolean;
    assigned int4multirange;
    consumed brickvault.delivery_part_out_balances%ROWTYPE;
BEGIN
    UPDATE brickvault.purchases SET revision=revision+1
    WHERE id=NEW.purchase_id AND revision=NEW.expected_purchase_revision;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='stock_loss_revision'; END IF;

    SELECT * INTO stock FROM brickvault.current_placement_stock
    WHERE id=NEW.position_id AND purchase_id=NEW.purchase_id AND location_id=NEW.location_id AND quantity>0;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='stock_loss_position_mismatch'; END IF;
    NEW.location_code := brickvault.confirm_location_label(
        NEW.location_id,NEW.location_code,false,'stock_loss_bin_confirmation_mismatch');
    PERFORM brickvault.lock_location_capacity_fences(ARRAY[NEW.location_id]);
    PERFORM 1 FROM brickvault.stock_shortage_cases
    WHERE id=NEW.case_id AND position_id=NEW.position_id AND resolved_by_command_id IS NULL;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='stock_loss_case_conflict'; END IF;

    SELECT * INTO witness FROM brickvault.stock_count_observations
    WHERE position_id=NEW.position_id ORDER BY expected_purchase_revision DESC LIMIT 1;
    IF witness.id IS DISTINCT FROM NEW.observation_id OR witness.ledger_quantity IS DISTINCT FROM stock.quantity
        OR witness.location_id IS DISTINCT FROM NEW.location_id THEN
        RAISE check_violation USING CONSTRAINT='stock_loss_observation_conflict';
    END IF;
    IF witness.counted_quantity>=stock.quantity THEN RAISE check_violation USING CONSTRAINT='stock_loss_no_loss'; END IF;

    NEW.delivery_id := stock.delivery_id;
    NEW.ledger_quantity_before := stock.quantity;
    NEW.lost_quantity := stock.quantity-witness.counted_quantity;
    SELECT COALESCE(sum(remaining_quantity),0)::integer INTO NEW.protected_project_quantity
    FROM brickvault.current_build_holds WHERE position_id=NEW.position_id;
    IF NEW.protected_project_quantity>witness.counted_quantity THEN
        RAISE check_violation USING CONSTRAINT='stock_loss_protected_shortfall';
    END IF;
    SELECT COALESCE(sum(quantity),0)::integer INTO NEW.offer_backed_quantity_before
    FROM brickvault.current_offer_backing WHERE placement_id=NEW.position_id;

    SELECT * INTO STRICT delivery FROM brickvault.deliveries WHERE id=NEW.delivery_id;
    SELECT active_lost_quantity,active_allocated_item_cost_minor,recovered_quantity>0
    INTO STRICT NEW.prior_delivery_loss_quantity,active_basis,had_recovery
    FROM brickvault.delivery_loss_balances WHERE delivery_id=NEW.delivery_id;
    SELECT * INTO STRICT consumed FROM brickvault.delivery_part_out_balances WHERE delivery_id=NEW.delivery_id;
    assigned := brickvault.slice_basis_slots(brickvault.open_stock_basis_slots(NEW.delivery_id),0,NEW.lost_quantity);
    IF consumed.transformed_out_quantity>0 THEN
        INSERT INTO brickvault.stock_loss_part_out_context(loss_id,prior_transformed_quantity,prior_transformed_item_cost_minor)
        VALUES (NEW.id,consumed.transformed_out_quantity,consumed.transformed_out_item_cost_minor);
    END IF;
    IF (SELECT COALESCE(sum(upper(span)-lower(span)),0) FROM unnest(assigned) AS spans(span))<>NEW.lost_quantity THEN
        RAISE check_violation USING CONSTRAINT='stock_loss_basis_unavailable';
    END IF;
    INSERT INTO brickvault.stock_loss_basis_assignments(loss_id,basis_slots,had_prior_recovery)
    VALUES (NEW.id,assigned,had_recovery);
    NEW.allocated_item_cost_minor := brickvault.basis_slot_amount(assigned,delivery.quantity,delivery.item_cost_minor,delivery.item_cost_extra_digits);
    NEW.remaining_delivery_item_cost_minor := delivery.item_cost_minor-active_basis-consumed.transformed_out_item_cost_minor-NEW.allocated_item_cost_minor;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION brickvault.require_stock_loss_recovery_receipt() RETURNS trigger LANGUAGE plpgsql
    SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    credited_position uuid := NEW.position_id;
    line_count integer;
    updated_lines integer;
    sold integer;
    quarantined integer;
    basis numeric;
    delivery brickvault.deliveries%ROWTYPE;
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM brickvault.commands c JOIN brickvault.audit a USING(command_id)
        WHERE c.command_id=NEW.command_id AND c.kind='stock-loss-recovery' AND c.entity_id=NEW.id
            AND c.revision-1=NEW.expected_purchase_revision
    ) THEN RAISE check_violation USING CONSTRAINT='stock_loss_recovery_receipt_required'; END IF;

    SELECT d.* INTO STRICT delivery FROM brickvault.deliveries d
    JOIN brickvault.stock_loss_postings l ON l.delivery_id=d.id WHERE l.id=NEW.loss_id;
    SELECT count(*)::integer,COALESCE(sum(saleable_quantity),0)::integer,COALESCE(sum(quarantine_quantity),0)::integer
    INTO line_count,sold,quarantined FROM brickvault.stock_loss_recovery_allocations WHERE recovery_id=NEW.id;
    IF line_count=0 OR sold::bigint+quarantined>delivery.quantity THEN
        RAISE check_violation USING CONSTRAINT='stock_loss_recovery_amount';
    END IF;

    WITH prior AS (
        SELECT COALESCE(a.quarantine_id,'00000000-0000-0000-0000-000000000000') AS key,
            sum(a.saleable_quantity+a.quarantine_quantity)::integer AS quantity
        FROM brickvault.stock_loss_recoveries r JOIN brickvault.stock_loss_recovery_allocations a ON a.recovery_id=r.id
        WHERE r.loss_id=NEW.loss_id AND r.id<>NEW.id AND r.saleable_quantity+r.quarantine_quantity>0
        GROUP BY 1
    ), sources AS (
        SELECT COALESCE(s.quarantine_id,'00000000-0000-0000-0000-000000000000') AS key,
            s.original_quantity,s.source_offset
        FROM brickvault.stock_loss_recovery_sources(NEW.loss_id) s
    ), valid AS (
        SELECT a.quarantine_id,brickvault.slice_basis_slots(original.basis_slots,s.source_offset+COALESCE(p.quantity,0),
            a.saleable_quantity+a.quarantine_quantity) AS slots
        FROM brickvault.stock_loss_recovery_allocations a JOIN sources s
            ON s.key=COALESCE(a.quarantine_id,'00000000-0000-0000-0000-000000000000')
        LEFT JOIN prior p ON p.key=s.key
        JOIN brickvault.original_stock_loss_basis original ON original.loss_id=NEW.loss_id
        WHERE a.recovery_id=NEW.id
            AND a.saleable_quantity+a.quarantine_quantity<=s.original_quantity-COALESCE(p.quantity,0)
    )
    UPDATE brickvault.stock_loss_recovery_allocations a
    SET basis_slots=v.slots,restored_item_cost_minor=brickvault.basis_slot_amount(v.slots,delivery.quantity,delivery.item_cost_minor,delivery.item_cost_extra_digits)
    FROM valid v WHERE a.recovery_id=NEW.id
        AND COALESCE(a.quarantine_id,'00000000-0000-0000-0000-000000000000')
            = COALESCE(v.quarantine_id,'00000000-0000-0000-0000-000000000000')
        AND NOT isempty(v.slots);
    GET DIAGNOSTICS updated_lines = ROW_COUNT;
    IF updated_lines<>line_count THEN RAISE check_violation USING CONSTRAINT='stock_loss_recovery_amount'; END IF;

    SELECT sum(restored_item_cost_minor) INTO basis
    FROM brickvault.stock_loss_recovery_allocations WHERE recovery_id=NEW.id;
    IF (SELECT set_contents FROM brickvault.position_set_contents WHERE position_id=NEW.position_id)
            IS DISTINCT FROM NEW.set_contents THEN
        credited_position := NEW.id;
        INSERT INTO brickvault.placement_positions(id,origin_placement_id,purchase_id,catalog_id,catalog_revision,
            location_id,location_code,introduced_quantity)
        SELECT credited_position,p.origin_placement_id,p.purchase_id,p.catalog_id,p.catalog_revision,p.location_id,
            NEW.location_code,sold+quarantined FROM brickvault.placement_positions p WHERE p.id=NEW.position_id;
        IF NEW.set_contents IS NOT NULL THEN
            INSERT INTO brickvault.position_set_contents(position_id,set_contents) VALUES(credited_position,NEW.set_contents);
        END IF;
    END IF;
    UPDATE brickvault.stock_loss_recoveries
    SET result_position_id=credited_position,saleable_quantity=sold,quarantine_quantity=quarantined,restored_item_cost_minor=basis WHERE id=NEW.id;

    IF quarantined>0 THEN
        INSERT INTO brickvault.stock_quarantines(id,command_id,purchase_id,position_id,location_id,location_code,
            catalog_id,catalog_revision,recorded_catalog,expected_purchase_revision,quantity,reason)
        VALUES (NEW.id,NEW.command_id,NEW.purchase_id,credited_position,NEW.location_id,NEW.location_code,
            NEW.catalog_id,NEW.catalog_revision,NEW.recorded_catalog,NEW.expected_purchase_revision,quarantined,NEW.reason);
    END IF;
    RETURN NULL;
END;
$$;

CREATE OR REPLACE FUNCTION brickvault.fulfillment_cost_slots() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE layer brickvault.deliveries%ROWTYPE; available int4multirange; used int4multirange;
BEGIN
    IF NEW.from_state<>'shipped' AND NEW.to_state<>'shipped' THEN RETURN NEW; END IF;
    SELECT d.* INTO STRICT layer FROM brickvault.current_placement_stock p JOIN brickvault.deliveries d ON d.id=p.delivery_id WHERE p.id=NEW.position_id;
    IF NEW.to_state='shipped' THEN available:=brickvault.open_stock_basis_slots(layer.id);
    ELSE
        SELECT range_agg(basis_slots) FILTER(WHERE to_state='shipped'),
            range_agg(basis_slots) FILTER(WHERE from_state='shipped') INTO available,used
        FROM brickvault.fulfillment_movements WHERE pick_id=NEW.pick_id AND parcel_id=NEW.parcel_id;
        available:=available-coalesce(used,'{}'::int4multirange);
    END IF;
    NEW.basis_slots:=brickvault.slice_basis_slots(available,0,NEW.quantity);
    IF (SELECT coalesce(sum(upper(r)-lower(r)),0) FROM unnest(NEW.basis_slots) r)<>NEW.quantity THEN
        RAISE check_violation USING CONSTRAINT='fulfillment_cost_quantity';
    END IF;
    NEW.item_cost_minor:=brickvault.basis_slot_amount(NEW.basis_slots,layer.quantity,layer.item_cost_minor,layer.item_cost_extra_digits);
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION brickvault.capture_figure_input() RETURNS trigger LANGUAGE plpgsql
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
    NEW.source_item_cost_minor := brickvault.basis_slot_amount(NEW.basis_slots,receipt.quantity,receipt.item_cost_minor,receipt.item_cost_extra_digits);
    SELECT brickvault.basis_slot_amount(NEW.basis_slots,receipt.quantity,precision.known_item_cost_minor,receipt.item_cost_extra_digits)
        INTO STRICT NEW.known_item_cost_minor
        FROM brickvault.financial_receipt_precision precision WHERE precision.delivery_id=receipt.id;
    RETURN NEW;
END;
$$;
