-- Prior handoffs retain their original ledger and document link. Only a new
-- handoff can attest to an explicit choice of label and manifest version.
ALTER TABLE brickvault.fulfillment_events
    ADD COLUMN handoff_document_id uuid REFERENCES brickvault.fulfillment_shipping_documents(id),
    ADD COLUMN handoff_pack_version integer,
    ADD CONSTRAINT handoff_selection CHECK (
        (handoff_document_id IS NULL AND handoff_pack_version IS NULL) OR
        (kind='handoff' AND handoff_document_id IS NOT NULL AND handoff_pack_version IS NOT NULL AND handoff_pack_version>0)
    );

-- A re-confirmation of the same purchase replaces its prior document.
-- A separate purchase for the same parcel remains a separate choice.
CREATE VIEW brickvault.current_handoff_labels AS
SELECT DISTINCT ON (d.order_id,d.parcel_id,d.postage_id)
    d.order_id,d.parcel_id,d.revision,d.pack_version,d.id AS document_id,
    a.carrier,a.service,a.tracking_number,a.purchase_reference
FROM brickvault.fulfillment_order_queue q
JOIN brickvault.fulfillment_parcel_status p ON p.order_id=q.order_id
JOIN brickvault.fulfillment_shipping_documents d ON d.parcel_id=p.parcel_id AND d.order_id=q.order_id
JOIN brickvault.fulfillment_postage a ON a.id=d.postage_id AND a.parcel_id=d.parcel_id
WHERE p.packed_quantity>0 AND p.handoff_event_id IS NULL AND d.kind='postage' AND d.pack_version=p.pack_version
  AND d.revision=q.revision AND q.review_id IS NOT DISTINCT FROM d.address_review_id
  AND q.contents_trusted AND q.address_state IN ('original','approved') AND NOT q.pickup
  AND NULLIF(trim(q.shipping_method),'') IS NOT NULL
  AND NOT EXISTS (SELECT FROM brickvault.fulfillment_balances b WHERE b.parcel_id=p.parcel_id AND b.state='recovery')
  AND NOT EXISTS (SELECT FROM brickvault.finished_packed_units f WHERE f.parcel_id=p.parcel_id)
ORDER BY d.order_id,d.parcel_id,d.postage_id,d.issued_at DESC,d.id DESC;
GRANT SELECT ON brickvault.current_handoff_labels TO bv_api;

CREATE OR REPLACE FUNCTION brickvault.record_shipment_evidence() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NEW.kind<>'handoff' THEN RETURN NEW; END IF;
    -- The statement following the lock must see any postage confirmation
    -- committed while this writer was waiting.
    IF current_setting('transaction_isolation') NOT IN ('read committed','read uncommitted') THEN
        RAISE check_violation USING CONSTRAINT='current_postage_required';
    END IF;
    PERFORM pg_advisory_xact_lock(471139,65);
    IF NOT EXISTS (
        SELECT FROM brickvault.current_handoff_labels d
        WHERE d.order_id=NEW.order_id AND d.revision=NEW.order_revision AND d.parcel_id=NEW.parcel_id
          AND d.document_id=NEW.handoff_document_id AND d.pack_version=NEW.handoff_pack_version
    ) THEN
        RAISE check_violation USING CONSTRAINT='current_postage_required',
            MESSAGE='Confirm the exact current postage document and parcel contents before handoff.';
    END IF;
    INSERT INTO brickvault.fulfillment_handoff_shipping(handoff_id,parcel_id,document_id,order_id)
        VALUES(NEW.id,NEW.parcel_id,NEW.handoff_document_id,NEW.order_id);
    PERFORM brickvault.enqueue_shipment(NEW.id,NEW.order_id);
    RETURN NEW;
END $$;
