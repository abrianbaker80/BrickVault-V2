ALTER TABLE brickvault.commands DROP CONSTRAINT commands_kind_check;
ALTER TABLE brickvault.commands ADD CONSTRAINT commands_kind_check CHECK (kind IN
    ('catalog','location','purchase','delivery','putaway','offer','transfer','count','hold','hold-release',
     'stock-loss','recount','offer-withdrawal','quarantine','quarantine-release','shortage-closure','stock-loss-recovery',
     'part-out','part-out-output','location-label','location-archive','location-capacity','set-inspection',
     'pooled-offer-unapplied','invoice-component','sim-lot-bind','sim-lot-retire','sim-order-lot-resolve',
     'fulfillment-custody','fulfillment-address','fulfillment-document','fulfillment-postage','fulfillment-dispatch',
     'fulfillment-closure','fulfillment-refund','financial-settlement','financial-invoice-allocation','financial-invoice-allocation-closed'));

CREATE TABLE brickvault.financial_settlement_entries (
    id uuid PRIMARY KEY REFERENCES brickvault.commands(command_id) DEFERRABLE INITIALLY DEFERRED,
    order_id bigint NOT NULL,
    revision integer NOT NULL,
    kind text NOT NULL CHECK (kind IN ('marketplace-fee','payment-fee','seller-other','other-expense','pass-through')),
    currency varchar(3) NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
    amount numeric NOT NULL CHECK (amount>=0 AND amount<1000000000 AND scale(amount)<=4),
    effective_date date NOT NULL,
    external_reference varchar(160) NOT NULL CHECK (length(btrim(external_reference)) BETWEEN 1 AND 160),
    evidence varchar(500) NOT NULL CHECK (length(btrim(evidence)) BETWEEN 1 AND 500),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (order_id,kind,external_reference),
    FOREIGN KEY (order_id,revision) REFERENCES brickvault.sim_order_revisions(order_id,revision)
);
CREATE INDEX financial_settlement_entries_date ON brickvault.financial_settlement_entries(effective_date,order_id);

CREATE TABLE brickvault.financial_invoice_allocations (
    id uuid PRIMARY KEY REFERENCES brickvault.commands(command_id) DEFERRABLE INITIALLY DEFERRED,
    component_id uuid NOT NULL REFERENCES brickvault.purchase_invoice_components(id),
    delivery_id uuid NOT NULL REFERENCES brickvault.deliveries(id),
    amount_minor integer NOT NULL CHECK(amount_minor BETWEEN 1 AND 100000000),
    evidence varchar(500) NOT NULL CHECK (length(btrim(evidence)) BETWEEN 1 AND 500),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX financial_invoice_allocations_component ON brickvault.financial_invoice_allocations(component_id);

CREATE TABLE brickvault.financial_invoice_allocation_closures (
    id uuid PRIMARY KEY REFERENCES brickvault.commands(command_id) DEFERRABLE INITIALLY DEFERRED,
    client_digest text NOT NULL CHECK (client_digest ~ '^[a-f0-9]{64}$'),
    inspection_evidence varchar(500) NOT NULL CHECK (length(btrim(inspection_evidence)) BETWEEN 1 AND 500)
);

ALTER TABLE brickvault.fulfillment_events ADD COLUMN basis_mode text;
ALTER TABLE brickvault.fulfillment_events ADD CONSTRAINT fulfillment_fifo_pick_evidence CHECK (
    basis_mode IS NULL OR (basis_mode='fifo' AND kind='pick' AND coalesce(length(btrim(evidence)),0)>0));

-- Older clients could encode the same integer at a different monetary scale.
-- Keep the integers and record evidence only on the original insert.
ALTER TABLE brickvault.deliveries ADD COLUMN item_cost_scale_verified boolean NOT NULL DEFAULT false
    CHECK (NOT item_cost_scale_verified OR item_cost_minor IS NOT NULL);
ALTER TABLE brickvault.purchases ADD COLUMN pending_charge_scale_verified boolean NOT NULL DEFAULT false
    CHECK (NOT pending_charge_scale_verified OR pending_charge_minor IS NOT NULL);
ALTER TABLE brickvault.purchase_invoice_components ADD COLUMN amount_scale_verified boolean NOT NULL DEFAULT false
    CHECK (NOT amount_scale_verified OR amount_minor IS NOT NULL);

-- Frozen currency compatibility from legacy-offer-price-currencies.json.
CREATE FUNCTION brickvault.recorded_money_precision(p_currency text,p_minor integer,p_verified boolean)
RETURNS text LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path=pg_catalog AS $$
    SELECT CASE WHEN p_minor IS NULL THEN 'unrecorded'
        WHEN p_verified THEN 'verified'
        WHEN p_minor=0 THEN 'invariant-zero'
        WHEN p_currency IN (
        'AED','AMD','AOA','ARS','AUD','AWG','AZN','BAM','BBD','BDT','BHD','BIF',
        'BMD','BND','BOB','BOV','BRL','BSD','BTN','BWP','BYN','BZD','CAD','CDF',
        'CHE','CHF','CHW','CLF','CLP','CNY','COU','CRC','CUP','CVE','CZK','DJF',
        'DKK','DOP','DZD','EGP','ERN','ETB','EUR','FJD','FKP','GBP','GEL','GHS',
        'GIP','GMD','GNF','GTQ','GYD','HKD','HNL','HTG','ILS','INR','ISK','JMD',
        'JOD','JPY','KES','KGS','KHR','KMF','KRW','KWD','KYD','KZT','LKR','LRD',
        'LSL','LYD','MAD','MDL','MKD','MNT','MOP','MRU','MUR','MVR','MWK','MXN',
        'MXV','MYR','MZN','NAD','NGN','NIO','NOK','NPR','NZD','OMR','PAB','PEN',
        'PGK','PHP','PLN','PYG','QAR','RON','RUB','RWF','SAR','SBD','SCR','SDG',
        'SEK','SGD','SHP','SLE','SRD','SSP','STN','SVC','SZL','THB','TJS','TMT',
        'TND','TOP','TRY','TTD','TWD','TZS','UAH','UGX','USD','USN','UYI','UYU',
        'UYW','UZS','VED','VES','VND','VUV','WST','XAD','XAF','XCD','XCG','XOF',
        'XPF','ZAR','ZMW','ZWG'
        ) THEN 'legacy-compatible'
        ELSE 'precision-unknown' END
$$;

-- An output allocation inherits the interpretation of its input ledger. An
-- ambiguous nonzero ancestor cannot yield known basis even in a zero-cost child.
CREATE VIEW brickvault.financial_receipt_precision AS
WITH RECURSIVE lineage AS (
    SELECT d.id AS delivery_id,d.id AS root_delivery_id,
        d.item_cost_minor AS raw_item_cost_minor,
        brickvault.recorded_money_precision(p.currency,d.item_cost_minor,d.item_cost_scale_verified) AS item_cost_precision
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

-- Supplier receipts remain distinct from output layers from part-out.
CREATE VIEW brickvault.financial_receipt_fifo AS
SELECT d.id AS delivery_id,a.occurred_at AS acquired_at
FROM brickvault.deliveries d JOIN brickvault.audit a ON a.command_id=d.command_id;

CREATE VIEW brickvault.financial_supplier_layers AS
SELECT d.id AS delivery_id,d.purchase_id,d.quantity,precision.known_item_cost_minor AS item_cost_minor,p.currency,p.ordered_quantity,d.catalog_id,
    a.occurred_at AS original_receipt_at,precision.raw_item_cost_minor,precision.item_cost_precision
FROM brickvault.deliveries d JOIN brickvault.purchases p ON p.id=d.purchase_id
JOIN brickvault.audit a ON a.command_id=d.command_id
JOIN brickvault.financial_receipt_precision precision ON precision.delivery_id=d.id
WHERE NOT EXISTS (SELECT FROM brickvault.stock_part_out_outputs o WHERE o.delivery_id=d.id);

ALTER TABLE brickvault.purchase_invoice_components ADD COLUMN effective_date date;

CREATE VIEW brickvault.financial_invoice_components AS
SELECT source.id,source.purchase_id,source.currency,source.component_kind,
    CASE WHEN source.amount_precision NOT IN ('unrecorded','precision-unknown') THEN
        CASE WHEN source.component_kind='discount' THEN -source.raw_amount_minor ELSE source.raw_amount_minor END
    END AS amount_minor,
    source.source,a.occurred_at AS recorded_at,c.revision,source.raw_amount_minor,source.amount_precision,source.effective_date,
    CASE WHEN source.effective_date IS NULL OR source.effective_date=(a.occurred_at AT TIME ZONE 'UTC')::date
         THEN a.occurred_at ELSE source.effective_date::timestamp AT TIME ZONE 'UTC' END AS effective_at
FROM (
    SELECT i.id,i.purchase_id,i.currency,i.component_kind,i.amount_minor AS raw_amount_minor,
        i.source,i.command_id,brickvault.recorded_money_precision(i.currency,i.amount_minor,i.amount_scale_verified) AS amount_precision,i.effective_date
    FROM brickvault.purchase_invoice_components i
    UNION ALL
    SELECT p.id,p.id,p.currency,'unclassified',p.pending_charge_minor,p.source,p.command_id,
        brickvault.recorded_money_precision(p.currency,p.pending_charge_minor,p.pending_charge_scale_verified),NULL::date
    FROM brickvault.purchases p WHERE p.pending_charge_minor IS NOT NULL
) source JOIN brickvault.audit a USING(command_id) JOIN brickvault.commands c USING(command_id);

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

CREATE FUNCTION brickvault.verify_financial_invoice_allocation() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE component brickvault.purchase_invoice_components%ROWTYPE; remaining bigint;
BEGIN
    SELECT * INTO STRICT component FROM brickvault.purchase_invoice_components WHERE id=NEW.component_id;
    PERFORM FROM brickvault.purchases p WHERE p.id=component.purchase_id FOR UPDATE;
    SELECT r.residual_minor INTO remaining FROM brickvault.financial_invoice_residuals r WHERE r.id=NEW.component_id;
    IF remaining IS NULL OR abs(remaining)<NEW.amount_minor OR
       NOT EXISTS (SELECT FROM brickvault.financial_supplier_layers s WHERE s.delivery_id=NEW.delivery_id
           AND s.purchase_id=component.purchase_id) THEN
        RAISE check_violation USING CONSTRAINT='financial_invoice_allocation_invalid';
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION brickvault.verify_financial_invoice_allocation() FROM PUBLIC;
CREATE TRIGGER verify_financial_invoice_allocation BEFORE INSERT ON brickvault.financial_invoice_allocations
    FOR EACH ROW EXECUTE FUNCTION brickvault.verify_financial_invoice_allocation();

CREATE VIEW brickvault.financial_transform_weights AS
SELECT p.id AS transformation_id,p.source_delivery_id,p.basis_slots,
    CASE WHEN precision.known_item_cost_minor IS NOT NULL THEN p.source_item_cost_minor END AS denominator,
    p.residual_item_cost_minor,o.delivery_id AS child_delivery_id,o.quantity,o.item_cost_minor AS weight,
    coalesce(sum(o.item_cost_minor) OVER (PARTITION BY p.id ORDER BY o.line_id
        ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING),0) AS preceding_weight
FROM brickvault.stock_part_outs p JOIN brickvault.stock_part_out_outputs o ON o.part_out_id=p.id
JOIN brickvault.financial_receipt_precision precision ON precision.delivery_id=p.source_delivery_id;

-- Child adjustments follow the documented monetary split. An unknown or zero
-- source denominator keeps the charge with the source transform for review.
CREATE VIEW brickvault.financial_cost_layers AS
WITH RECURSIVE layer AS (
    SELECT a.allocation_id,a.component_id,a.delivery_id,a.purchase_id,a.currency,
        a.quantity AS slot_denominator,a.amount_minor AS slot_amount
    FROM brickvault.financial_component_allocations a
    UNION ALL
    SELECT l.allocation_id,l.component_id,t.child_delivery_id,l.purchase_id,l.currency,t.quantity,
        CASE WHEN amount.minor=0 THEN 0
            WHEN t.denominator>0 AND t.weight IS NOT NULL THEN
                (amount.minor*(t.preceding_weight+t.weight)/t.denominator
                    -amount.minor*t.preceding_weight/t.denominator)::integer END
    FROM layer l JOIN brickvault.financial_transform_weights t ON t.source_delivery_id=l.delivery_id
    CROSS JOIN LATERAL (
        SELECT brickvault.basis_slot_amount(t.basis_slots,l.slot_denominator,l.slot_amount) AS minor
    ) amount
)
SELECT * FROM layer;

CREATE VIEW brickvault.financial_transform_adjustments AS
SELECT p.id AS transformation_id,p.source_delivery_id,l.component_id,l.allocation_id,l.purchase_id,l.currency,
    CASE WHEN precision.known_item_cost_minor IS NOT NULL AND p.source_item_cost_minor>0 THEN source.amount -
        source.amount::bigint*(p.source_item_cost_minor-coalesce(p.residual_item_cost_minor,0))/p.source_item_cost_minor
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
            SELECT FROM brickvault.financial_invoice_residuals i WHERE i.purchase_id=p.purchase_id
                AND (i.residual_minor IS NULL OR i.residual_minor<>0)) AS complete
    FROM brickvault.financial_cost_layers l WHERE l.delivery_id=p.delivery_id
) totals;

CREATE VIEW brickvault.financial_receipt_basis AS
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
            SELECT FROM brickvault.financial_invoice_residuals i WHERE i.purchase_id=d.purchase_id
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
