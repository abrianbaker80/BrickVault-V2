-- Keep a single immutable purchase register and the original document-to-postage
-- foreign key. Every parcel belongs to exactly one of the two custody journals.
ALTER TABLE brickvault.fulfillment_postage
    DROP CONSTRAINT fulfillment_postage_parcel_id_fkey,
    ADD COLUMN opening_parcel_id uuid REFERENCES brickvault.opening_pick_events(id),
    ADD COLUMN receipt_parcel_id uuid GENERATED ALWAYS AS
        (CASE WHEN opening_parcel_id IS NULL THEN parcel_id END) STORED REFERENCES brickvault.fulfillment_parcels(id),
    ADD CONSTRAINT fulfillment_postage_origin CHECK
        (opening_parcel_id IS NULL OR opening_parcel_id IS NOT DISTINCT FROM parcel_id);
ALTER TABLE brickvault.fulfillment_shipping_documents
    DROP CONSTRAINT fulfillment_shipping_documents_parcel_id_fkey,
    ADD COLUMN opening_parcel_id uuid REFERENCES brickvault.opening_pick_events(id),
    ADD COLUMN receipt_parcel_id uuid GENERATED ALWAYS AS
        (CASE WHEN opening_parcel_id IS NULL THEN parcel_id END) STORED REFERENCES brickvault.fulfillment_parcels(id),
    ADD CONSTRAINT fulfillment_shipping_documents_origin CHECK
        (opening_parcel_id IS NULL OR opening_parcel_id IS NOT DISTINCT FROM parcel_id);

-- A changed order still has a document history. Only an unambiguous, current
-- and fully matched paid order can issue a new document for an opening.
CREATE VIEW brickvault.opening_shipping_orders AS
SELECT remote_order AS order_id, bool_and(ready) AND count(DISTINCT (run_id,order_id))=1 AS ready
FROM brickvault.opening_pack_sources WHERE remote_order IS NOT NULL GROUP BY remote_order;

-- Count every movement when computing the version, including a complete unpack.
CREATE VIEW brickvault.opening_shipping_parcels AS
SELECT e.remote_order AS order_id,e.parcel_id AS id,e.parcel_label AS label,e.tote_code,
       max(e.version) AS pack_version,
       sum(CASE WHEN e.action='pack' THEN e.quantity ELSE -e.quantity END)::integer AS packed_quantity
FROM brickvault.opening_pick_events e WHERE e.parcel_id IS NOT NULL
GROUP BY e.remote_order,e.parcel_id,e.parcel_label,e.tote_code;

CREATE VIEW brickvault.opening_shipping_lines AS
SELECT s.remote_order AS order_id,b.parcel_id,s.listing,s.bin_code,s.item_number,c.name AS item_name,
       s.color_id,s.condition_code,b.quantity,s.position_id,s.claim_id
FROM brickvault.opening_pack_sources s JOIN brickvault.catalog c ON c.id=s.catalog_id
CROSS JOIN LATERAL (
    SELECT NULL::uuid AS parcel_id,s.in_bin AS quantity WHERE s.in_bin>0
    UNION ALL
    SELECT p.parcel_id,sum(p.quantity)::integer FROM brickvault.opening_parcel_balances p
    WHERE (p.run_id,p.order_id,p.claim_id,p.position_id)=(s.run_id,s.order_id,s.claim_id,s.position_id)
    GROUP BY p.parcel_id
) b
WHERE s.ready;
REVOKE ALL ON brickvault.opening_shipping_orders,brickvault.opening_shipping_parcels,
    brickvault.opening_shipping_lines FROM PUBLIC;

-- The original immutable parcel id is the first pack event, never an unpack
-- or a later addition. Keep receipt-only dispatch in its own journal.
CREATE FUNCTION brickvault.guard_shipping_origin() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    target brickvault.opening_shipping_parcels%ROWTYPE;
BEGIN
    NEW.opening_parcel_id:=NULL;
    IF NEW.parcel_id IS NULL OR NOT EXISTS (
        SELECT FROM brickvault.opening_pick_events WHERE id=NEW.parcel_id AND parcel_id=id
    ) THEN RETURN NEW; END IF;
    PERFORM pg_advisory_xact_lock(471139,65);
    PERFORM pg_advisory_xact_lock(471139,66);
    SELECT p.* INTO target FROM brickvault.opening_shipping_parcels p
    JOIN brickvault.opening_shipping_orders o USING(order_id)
    WHERE p.id=NEW.parcel_id AND p.packed_quantity>0 AND o.ready;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='opening_shipping_stale'; END IF;
    IF TG_TABLE_NAME='fulfillment_shipping_documents' THEN
        IF NEW.order_id IS DISTINCT FROM target.order_id OR NEW.pack_version IS DISTINCT FROM target.pack_version
           OR NOT EXISTS (SELECT FROM brickvault.fulfillment_order_queue q
                          WHERE q.order_id=target.order_id AND q.revision=NEW.revision
                            AND q.review_id IS NOT DISTINCT FROM NEW.address_review_id) THEN
            RAISE check_violation USING CONSTRAINT='opening_shipping_stale';
        END IF;
    END IF;
    NEW.opening_parcel_id:=NEW.parcel_id;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION brickvault.guard_shipping_origin() FROM PUBLIC;
CREATE TRIGGER verify_postage_origin BEFORE INSERT ON brickvault.fulfillment_postage
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_shipping_origin();
CREATE TRIGGER verify_document_origin BEFORE INSERT ON brickvault.fulfillment_shipping_documents
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_shipping_origin();
