-- The confirmation document identifies the exact packed units and their
-- current buyer decisions. Reusing a paid label creates a new confirmation.
ALTER TABLE brickvault.fulfillment_shipping_documents ADD COLUMN finished_packs jsonb,
    ADD CONSTRAINT finished_postage_kind CHECK (finished_packs IS NULL OR
        (kind='postage' AND opening_parcel_id IS NULL AND jsonb_typeof(finished_packs)='array'
         AND jsonb_array_length(finished_packs)>0));

-- Every paid record must have its original confirmation in the same transaction.
-- The carrier handoff trigger remains in force independently of this check.
DROP TRIGGER protect_finished_postage ON brickvault.fulfillment_postage;
CREATE FUNCTION brickvault.require_postage_document() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM brickvault.fulfillment_shipping_documents d
                   WHERE d.id=NEW.id AND d.postage_id=NEW.id AND d.parcel_id=NEW.parcel_id AND d.kind='postage')
    THEN RAISE check_violation USING CONSTRAINT='postage_confirmation_required'; END IF;
    RETURN NEW;
END $$;
CREATE CONSTRAINT TRIGGER require_postage_document AFTER INSERT ON brickvault.fulfillment_postage
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.require_postage_document();

CREATE FUNCTION brickvault.check_finished_postage() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE expected jsonb;
        eligible boolean;
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed','read uncommitted') THEN
        RAISE check_violation USING CONSTRAINT='finished_postage_stale';
    END IF;
    PERFORM pg_advisory_xact_lock(471139,65);
    PERFORM pg_advisory_xact_lock(471139,66);
    SELECT jsonb_agg(jsonb_build_object('packId',p.pack_id,'positionId',p.position_id,
               'eventId',d.id,'bindingId',d.finished_binding_id) ORDER BY p.pack_id),
           bool_and(coalesce(d.state='active' AND d.finished_reserved AND d.revision=NEW.revision AND s.usable,false))
    INTO expected,eligible
    FROM brickvault.finished_packed_units p
    LEFT JOIN brickvault.current_customer_demands d ON d.order_id=p.order_id AND d.inventory_id=p.inventory_id
    LEFT JOIN brickvault.finished_order_sources s ON s.binding_id=d.finished_binding_id
        AND s.position_id=p.position_id AND s.inventory_id=p.inventory_id
    WHERE p.parcel_id=NEW.parcel_id;
    IF expected IS DISTINCT FROM NEW.finished_packs THEN
        RAISE check_violation USING CONSTRAINT='finished_postage_stale';
    END IF;
    IF expected IS NULL THEN RETURN NEW; END IF;
    IF eligible IS DISTINCT FROM true OR EXISTS (
        SELECT FROM brickvault.fulfillment_balances b WHERE b.parcel_id=NEW.parcel_id AND b.state='recovery'
    ) OR NOT EXISTS (
        SELECT FROM brickvault.fulfillment_parcel_status p JOIN brickvault.fulfillment_order_queue q USING(order_id)
        WHERE p.parcel_id=NEW.parcel_id AND p.order_id=NEW.order_id AND p.pack_version=NEW.pack_version
          AND p.packed_quantity>0 AND p.handoff_event_id IS NULL AND q.revision=NEW.revision AND q.contents_trusted
          AND q.provider_status IN ('PENDING','UPDATED','PROCESSING','READY','PAID')
          AND q.address_state IN ('original','approved') AND q.review_id IS NOT DISTINCT FROM NEW.address_review_id
          AND NOT q.pickup AND nullif(trim(q.shipping_method),'') IS NOT NULL
    ) THEN RAISE check_violation USING CONSTRAINT='finished_postage_stale'; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER check_finished_postage BEFORE INSERT ON brickvault.fulfillment_shipping_documents
    FOR EACH ROW WHEN (NEW.kind='postage') EXECUTE FUNCTION brickvault.check_finished_postage();
REVOKE ALL ON FUNCTION brickvault.require_postage_document(),brickvault.check_finished_postage() FROM PUBLIC;
