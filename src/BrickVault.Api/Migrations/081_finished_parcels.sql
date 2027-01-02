-- Packing keeps the original pick under the same buyer's protection.
-- Each unpack spends one exact pack. Repacking creates a new identity.
ALTER TABLE brickvault.fulfillment_events
    DROP CONSTRAINT fulfillment_events_kind_check,
    DROP CONSTRAINT finished_custody_fields,
    ADD COLUMN finished_pack_id uuid REFERENCES brickvault.fulfillment_events(id),
    ADD CONSTRAINT fulfillment_events_kind_check CHECK(kind IN
        ('pick','short','substitution','pack','handoff','cancel','recover','return','inspect',
         'finished-pick','finished-restore','finished-pack','finished-unpack')),
    ADD CONSTRAINT finished_custody_fields CHECK (CASE WHEN kind IN
        ('finished-pick','finished-restore','finished-pack','finished-unpack') THEN
        finished_position_id IS NOT NULL AND finished_demand_id IS NOT NULL AND inventory_id IS NOT NULL
        AND position_id IS NULL AND destination_location_id IS NULL AND basis_mode IS NULL
        AND observed_condition IS NOT NULL AND observed_condition IN ('N','U')
        AND bin_code IS NOT NULL AND tote_code IS NOT NULL AND length(tote_code) BETWEEN 1 AND 64
        AND btrim(tote_code)=tote_code AND tote_code !~ '[[:cntrl:]]'
        AND (parcel_id IS NOT NULL)=(kind IN ('finished-pack','finished-unpack'))
        AND (finished_pack_id IS NOT NULL)=(kind='finished-unpack')
        AND (finished_pick_id IS NULL)=(kind='finished-pick')
        AND (kind NOT IN ('finished-restore','finished-unpack') OR coalesce(btrim(reason),'')<>'')
        AND (kind<>'finished-restore' OR coalesce(btrim(evidence),'')<>'')
        ELSE num_nonnulls(finished_position_id,finished_demand_id,finished_pick_id,finished_contents,finished_pack_id)=0 END);
DROP INDEX brickvault.finished_pick_return_once;
CREATE UNIQUE INDEX finished_pick_return_once ON brickvault.fulfillment_events(finished_pick_id)
    WHERE kind='finished-restore';
CREATE UNIQUE INDEX finished_unpack_once ON brickvault.fulfillment_events(finished_pack_id)
    WHERE kind='finished-unpack';
CREATE INDEX finished_pack_by_pick ON brickvault.fulfillment_events(finished_pick_id) WHERE kind='finished-pack';
CREATE INDEX finished_parcel_versions ON brickvault.fulfillment_events(parcel_id,revision)
    WHERE kind IN ('finished-pack','finished-unpack');

CREATE VIEW brickvault.finished_packed_units AS
SELECT e.id AS pack_id,e.finished_pick_id AS pick_id,e.order_id,e.inventory_id,e.finished_position_id AS position_id,
       e.parcel_id,p.label AS parcel_label
FROM brickvault.fulfillment_events e JOIN brickvault.fulfillment_parcels p ON p.id=e.parcel_id
WHERE e.kind='finished-pack' AND NOT EXISTS (
    SELECT FROM brickvault.fulfillment_events u WHERE u.kind='finished-unpack' AND u.finished_pack_id=e.id);
GRANT SELECT ON brickvault.finished_packed_units TO bv_api;

CREATE OR REPLACE VIEW brickvault.finished_totes AS
SELECT e.id AS pick_id,e.order_id,e.inventory_id,e.finished_position_id AS position_id,e.tote_code,
       b.pack_id,b.parcel_id,b.parcel_label
FROM brickvault.fulfillment_events e LEFT JOIN brickvault.finished_packed_units b ON b.pick_id=e.id
WHERE e.kind='finished-pick' AND NOT EXISTS (
    SELECT FROM brickvault.fulfillment_events r WHERE r.kind='finished-restore' AND r.finished_pick_id=e.id);

-- Receipt and finished units share one versioned manifest. Removing a unit
-- invalidates the old slip even if the same build is packed again.
CREATE OR REPLACE VIEW brickvault.fulfillment_parcel_contents AS
SELECT parcel_id,inventory_id,position_id,sum(delta)::integer AS quantity FROM (
    SELECT m.parcel_id,m.inventory_id,m.position_id,CASE WHEN m.to_state='packed' THEN m.quantity ELSE -m.quantity END AS delta
    FROM brickvault.fulfillment_movements m WHERE m.to_state='packed' OR (m.from_state='packed' AND m.to_state<>'shipped')
) entries GROUP BY parcel_id,inventory_id,position_id HAVING sum(delta)>0
UNION ALL
SELECT parcel_id,inventory_id,position_id,1 FROM brickvault.finished_packed_units;

CREATE OR REPLACE VIEW brickvault.fulfillment_packed_lines AS
SELECT m.order_id,m.parcel_id,m.inventory_id,m.position_id,picked.bin_code,picked.item_name,brickvault.fulfillment_variant_details(line,o.set_contents) AS variant_details,line->>'itemNumber' AS item_number,
    (line->>'colorId')::integer AS color_id,line->>'condition' AS condition,
    sum(CASE WHEN m.to_state='packed' THEN m.quantity ELSE -m.quantity END)::integer AS quantity
FROM brickvault.fulfillment_movements m JOIN brickvault.fulfillment_events picked ON picked.id=m.pick_id
JOIN brickvault.offers o ON o.id=m.offer_id
JOIN brickvault.sim_order_revisions r ON r.order_id=picked.order_id AND r.revision=picked.order_revision
JOIN LATERAL jsonb_array_elements(r.evidence->'lines') line ON line->>'inventoryId'=m.inventory_id::text
WHERE m.to_state='packed' OR (m.from_state='packed' AND m.to_state<>'shipped')
GROUP BY m.order_id,m.parcel_id,m.inventory_id,m.position_id,picked.bin_code,picked.item_name,
    line->>'itemNumber',line->>'colorId',line->>'condition',brickvault.fulfillment_variant_details(line,o.set_contents)
HAVING sum(CASE WHEN m.to_state='packed' THEN m.quantity ELSE -m.quantity END)>0
UNION ALL
SELECT b.order_id,b.parcel_id,b.inventory_id,b.position_id,e.bin_code,e.item_name,
    concat_ws(' · ',nullif(o.catalog->>'variant',''),brickvault.fulfillment_variant_details(line,e.finished_contents)),
    o.catalog->>'itemNumber',(o.catalog->>'colorId')::integer,e.observed_condition,1
FROM brickvault.finished_packed_units b JOIN brickvault.fulfillment_events e ON e.id=b.pick_id
JOIN brickvault.project_outputs o ON o.command_id=b.position_id
JOIN brickvault.sim_order_revisions r ON r.order_id=e.order_id AND r.revision=e.order_revision
JOIN LATERAL jsonb_array_elements(r.evidence->'lines') line ON line->>'inventoryId'=e.inventory_id::text;

CREATE OR REPLACE VIEW brickvault.fulfillment_parcel_status AS
SELECT p.id AS parcel_id,p.order_id,greatest(v.version,f.version,0)::integer AS pack_version,coalesce(contents.quantity,0)::integer AS packed_quantity,
    h.id AS handoff_event_id
FROM brickvault.fulfillment_parcels p LEFT JOIN brickvault.fulfillment_events h ON h.parcel_id=p.id AND h.kind='handoff'
LEFT JOIN LATERAL (SELECT sum(quantity) AS quantity FROM brickvault.fulfillment_parcel_contents c WHERE c.parcel_id=p.id) contents ON true
LEFT JOIN LATERAL (SELECT max(e.revision) AS version FROM brickvault.fulfillment_movements m JOIN brickvault.fulfillment_events e ON e.id=m.event_id
    WHERE m.parcel_id=p.id AND (m.to_state='packed' OR (m.from_state='packed' AND m.to_state<>'shipped'))) v ON true
LEFT JOIN LATERAL (SELECT max(revision) AS version FROM brickvault.fulfillment_events
    WHERE parcel_id=p.id AND kind IN ('finished-pack','finished-unpack')) f ON true;

CREATE OR REPLACE VIEW brickvault.fulfillment_line_obligations AS
SELECT d.order_id,d.inventory_id,d.required_quantity,
    CASE WHEN d.finished_reserved THEN 'review' ELSE d.state END AS state,
    CASE WHEN d.finished_reserved THEN coalesce(d.reason,
        CASE WHEN EXISTS (SELECT FROM brickvault.finished_packed_units p
            WHERE p.order_id=d.order_id AND p.inventory_id=d.inventory_id) THEN 'finished_handoff_required'
        WHEN EXISTS (SELECT FROM brickvault.picked_finished_claims t
            WHERE t.order_id=d.order_id AND t.inventory_id=d.inventory_id)
        THEN 'finished_pack_required' ELSE 'finished_pick_required' END) ELSE d.reason END AS reason,
    (coalesce(a.allocated,0)+d.finished_reserved::integer)::integer AS allocated,
    greatest(0,d.protected_quantity-coalesce(a.allocated,0)-d.finished_reserved::integer-coalesce(p.covered_quantity,0))::integer AS shortfall
FROM brickvault.current_customer_demands d
LEFT JOIN LATERAL (SELECT sum(quantity) allocated FROM brickvault.sim_customer_demand_allocations WHERE event_id=d.id) a ON true
LEFT JOIN brickvault.fulfillment_line_progress p ON p.order_id=d.order_id AND p.inventory_id=d.inventory_id;

CREATE FUNCTION brickvault.guard_finished_parcel() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    held brickvault.finished_totes%ROWTYPE;
    packing boolean := NEW.kind='finished-pack';
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed','read uncommitted') THEN
        RAISE check_violation USING CONSTRAINT='finished_custody_stale';
    END IF;
    PERFORM pg_advisory_xact_lock(471139,65);
    PERFORM pg_advisory_xact_lock(471139,66);
    PERFORM 1 FROM brickvault.project_outputs WHERE command_id=NEW.finished_position_id FOR UPDATE;
    SELECT * INTO held FROM brickvault.finished_totes WHERE pick_id=NEW.finished_pick_id;
    IF NOT FOUND OR (held.order_id,held.inventory_id,held.position_id,held.tote_code)
        IS DISTINCT FROM (NEW.order_id,NEW.inventory_id,NEW.finished_position_id,NEW.tote_code)
        OR held.pack_id IS DISTINCT FROM NEW.finished_pack_id
    THEN RAISE check_violation USING CONSTRAINT='finished_custody_stale'; END IF;
    -- A restoration can only spend a loose unit. Its own guard checks the bin.
    IF NEW.kind='finished-restore' THEN RETURN NEW; END IF;
    IF (NOT packing AND held.parcel_id IS DISTINCT FROM NEW.parcel_id)
       OR NEW.order_revision<>(SELECT max(revision) FROM brickvault.sim_order_revisions WHERE order_id=NEW.order_id)
       OR NEW.revision<>1+(SELECT max(revision) FROM brickvault.fulfillment_events WHERE order_id=NEW.order_id)
       OR NOT EXISTS (
          SELECT FROM brickvault.current_customer_demands d
          JOIN brickvault.finished_order_sources s ON s.binding_id=d.finished_binding_id
          WHERE d.id=NEW.finished_demand_id AND d.order_id=NEW.order_id AND d.inventory_id=NEW.inventory_id
            AND s.position_id=held.position_id AND d.finished_reserved
            AND (NOT packing OR (d.state='active' AND d.revision=NEW.order_revision AND s.usable)))
       OR NOT EXISTS (
          SELECT FROM brickvault.fulfillment_parcels p WHERE p.id=NEW.parcel_id AND p.tote_code=NEW.tote_code
            AND p.order_id=NEW.order_id AND NOT EXISTS (SELECT FROM brickvault.fulfillment_events h
                WHERE h.parcel_id=p.id AND h.kind='handoff'))
       OR NOT EXISTS (
          SELECT FROM brickvault.fulfillment_events pick WHERE pick.id=held.pick_id
            AND pick.finished_contents IS NOT DISTINCT FROM NEW.finished_contents
            AND pick.observed_condition=NEW.observed_condition)
    THEN RAISE check_violation USING CONSTRAINT='finished_custody_stale'; END IF;
    NEW.recorded_at:=clock_timestamp();
    RETURN NEW;
END $$;
CREATE TRIGGER guard_finished_parcel BEFORE INSERT ON brickvault.fulfillment_events
    FOR EACH ROW WHEN (NEW.kind IN ('finished-pack','finished-unpack','finished-restore'))
    EXECUTE FUNCTION brickvault.guard_finished_parcel();
CREATE CONSTRAINT TRIGGER require_finished_parcel_receipt AFTER INSERT ON brickvault.fulfillment_events
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.kind IN ('finished-pack','finished-unpack'))
    EXECUTE FUNCTION brickvault.require_finished_custody_receipt();

-- Do not let the receipt-only shipping path dispatch part of a mixed parcel.
CREATE FUNCTION brickvault.protect_finished_parcel() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(471139,65);
    IF EXISTS (SELECT FROM brickvault.finished_packed_units WHERE parcel_id=NEW.parcel_id) THEN
        RAISE check_violation USING CONSTRAINT='finished_handoff_pending';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER protect_finished_parcel BEFORE INSERT ON brickvault.fulfillment_events
    FOR EACH ROW WHEN (NEW.kind='handoff') EXECUTE FUNCTION brickvault.protect_finished_parcel();
CREATE TRIGGER protect_finished_postage BEFORE INSERT ON brickvault.fulfillment_postage
    FOR EACH ROW WHEN (NEW.opening_parcel_id IS NULL) EXECUTE FUNCTION brickvault.protect_finished_parcel();
REVOKE ALL ON FUNCTION brickvault.guard_finished_parcel(),brickvault.protect_finished_parcel() FROM PUBLIC;
