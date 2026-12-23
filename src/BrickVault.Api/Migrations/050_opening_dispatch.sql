-- Only handoffs witnessed after this upgrade may create simulator work.
-- Retain original references for receipt stock and the exact four-part
-- relationship between an opening receipt, its parcel, document and order.
ALTER TABLE brickvault.opening_handoffs ADD UNIQUE(id,parcel_id,document_id,remote_order);
ALTER TABLE brickvault.fulfillment_handoff_shipping
    DROP CONSTRAINT fulfillment_handoff_shipping_handoff_id_fkey,
    DROP CONSTRAINT fulfillment_handoff_shipping_parcel_id_fkey,
    ADD COLUMN opening_handoff_id uuid,
    ADD COLUMN receipt_handoff_id uuid GENERATED ALWAYS AS
        (CASE WHEN opening_handoff_id IS NULL THEN handoff_id END) STORED
        REFERENCES brickvault.fulfillment_events(id) DEFERRABLE INITIALLY DEFERRED,
    ADD COLUMN receipt_parcel_id uuid GENERATED ALWAYS AS
        (CASE WHEN opening_handoff_id IS NULL THEN parcel_id END) STORED REFERENCES brickvault.fulfillment_parcels(id),
    ADD CONSTRAINT handoff_origin CHECK (opening_handoff_id IS NULL OR opening_handoff_id=handoff_id),
    ADD FOREIGN KEY (opening_handoff_id,parcel_id,document_id,order_id)
        REFERENCES brickvault.opening_handoffs(id,parcel_id,document_id,remote_order);

-- Both origins serialize against the same order collector before enqueueing.
-- One tracking receipt per parcel, one status and one notice per order.
CREATE FUNCTION brickvault.enqueue_shipment(handoff_key uuid, customer_order bigint) RETURNS void
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    INSERT INTO brickvault.fulfillment_dispatch_steps(id,handoff_id,kind,generation)
        SELECT gen_random_uuid(),handoff_key,k,nullif(current_setting('brickvault.publication_generation',true),'')
        FROM (VALUES ('tracking'),('status'),('drive-thru')) AS steps(k)
        WHERE k='tracking' OR NOT EXISTS(
            SELECT 1 FROM brickvault.fulfillment_dispatch_steps s
            JOIN brickvault.fulfillment_handoff_shipping h ON h.handoff_id=s.handoff_id
            WHERE h.order_id=customer_order AND s.kind=k
        );
END $$;
REVOKE ALL ON FUNCTION brickvault.enqueue_shipment(uuid,bigint) FROM PUBLIC;

CREATE OR REPLACE FUNCTION brickvault.record_shipment_evidence() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE selected uuid;
BEGIN
    IF NEW.kind<>'handoff' THEN RETURN NEW; END IF;
    SELECT d.id INTO selected FROM brickvault.fulfillment_order_queue q
    JOIN brickvault.fulfillment_parcel_status p ON p.order_id=q.order_id
    JOIN brickvault.fulfillment_shipping_documents d ON d.parcel_id=p.parcel_id AND d.order_id=q.order_id
    WHERE q.order_id=NEW.order_id AND p.parcel_id=NEW.parcel_id AND p.packed_quantity>0
      AND p.handoff_event_id IS NULL AND d.kind='postage' AND d.pack_version=p.pack_version
      AND d.revision=q.revision AND q.review_id IS NOT DISTINCT FROM d.address_review_id
      AND q.contents_trusted AND q.address_state IN ('original','approved') AND NOT q.pickup
      AND NULLIF(trim(q.shipping_method),'') IS NOT NULL
    ORDER BY d.issued_at DESC,d.id DESC LIMIT 1;
    IF selected IS NULL THEN
        RAISE check_violation USING CONSTRAINT='current_postage_required',
            MESSAGE='Review tracking and postage for the current parcel and destination before handoff.';
    END IF;
    INSERT INTO brickvault.fulfillment_handoff_shipping(handoff_id,parcel_id,document_id,order_id)
        VALUES(NEW.id,NEW.parcel_id,selected,NEW.order_id);
    PERFORM brickvault.enqueue_shipment(NEW.id,NEW.order_id);
    RETURN NEW;
END $$;

CREATE FUNCTION brickvault.record_opening_dispatch() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    -- Do not adopt old local-only receipts or publish just the later part of
    -- such an order. All of its handoffs stay available for reconciliation.
    IF EXISTS (SELECT FROM brickvault.opening_handoffs earlier
               WHERE earlier.remote_order=NEW.remote_order AND earlier.id<>NEW.id
                 AND NOT EXISTS (SELECT FROM brickvault.fulfillment_handoff_shipping sh
                                 WHERE sh.opening_handoff_id=earlier.id)) THEN
        RETURN NEW;
    END IF;
    INSERT INTO brickvault.fulfillment_handoff_shipping(handoff_id,parcel_id,document_id,order_id,opening_handoff_id)
        VALUES(NEW.id,NEW.parcel_id,NEW.document_id,NEW.remote_order,NEW.id);
    PERFORM brickvault.enqueue_shipment(NEW.id,NEW.remote_order);
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION brickvault.record_opening_dispatch() FROM PUBLIC;
CREATE TRIGGER opening_dispatch AFTER INSERT ON brickvault.opening_handoffs
    FOR EACH ROW EXECUTE FUNCTION brickvault.record_opening_dispatch();

-- The manifest always compares the current revision to the revision at
-- picking. A later SHIPPED intake must still be verifiable after PAID ends.
CREATE VIEW brickvault.dispatch_handoff_sequence AS
SELECT id,revision FROM brickvault.fulfillment_events WHERE kind='handoff'
UNION ALL
SELECT id,version FROM brickvault.opening_handoffs;

CREATE VIEW brickvault.dispatch_shipped_lines AS
SELECT u.event_id,u.inventory_id,u.quantity,p.order_id,p.order_revision
FROM brickvault.fulfillment_movements u JOIN brickvault.fulfillment_events p ON p.id=u.pick_id
WHERE u.to_state='shipped'
UNION ALL
SELECT l.handoff_id,s.listing::bigint,l.quantity,l.remote_order,p.order_revision
FROM brickvault.opening_handoff_lines l JOIN brickvault.opening_stock_scopes s USING(run_id,position_id)
JOIN brickvault.opening_pick_events p ON p.id=l.pick_id;

REVOKE ALL ON brickvault.dispatch_handoff_sequence,brickvault.dispatch_shipped_lines FROM PUBLIC;

CREATE OR REPLACE VIEW brickvault.fulfillment_dispatch_targets AS
SELECT h.handoff_id,h.order_id,h.parcel_id,po.tracking_number,q.revision,
    coalesce((SELECT max(a.simulator_revision) FROM brickvault.sim_order_read_attempts a
        WHERE a.order_id=q.order_id AND a.revision=q.revision AND a.status IN ('accepted','unchanged')),r.simulator_revision) AS provider_revision,
    q.contents_trusted AND q.address_state IN ('original','approved') AND NOT q.pickup AS eligible,
    evidence.basis,evidence.prior_revision_basis,
    NOT EXISTS(SELECT FROM brickvault.fulfillment_handoff_shipping prior
        JOIN brickvault.fulfillment_shipping_documents doc ON doc.id=prior.document_id
        WHERE prior.order_id=h.order_id AND (doc.revision<>q.revision OR doc.address_review_id IS DISTINCT FROM q.review_id))
        AS all_documents_current,
    q.contents_trusted AND q.address_state IN ('original','approved') AND NOT q.pickup
        AND q.revision=d.revision AND q.review_id IS NOT DISTINCT FROM d.address_review_id AS current_basis,
    q.provider_status AS local_status,
    manifest.complete AS order_complete,
    manifest.compatible_subset AND coalesce(
      (CASE q.address_state WHEN 'approved' THEN q.approved_address WHEN 'original' THEN q.current_address END)
        = coalesce(used_review.address,used_terms.terms->'address'),false) AS tracking_eligible,
    handoff.revision AS handoff_sequence,tracking.predecessor,tracking.prefix,tracking.full_tracking,
    tracking.prior_confirmed,tracking.all_confirmed,tracking.status_confirmed,
    EXISTS(SELECT FROM brickvault.fulfillment_dispatch_steps step
        JOIN brickvault.fulfillment_handoff_shipping shipped ON shipped.handoff_id=step.handoff_id
        JOIN brickvault.fulfillment_dispatch_events fact ON fact.step_id=step.id
        WHERE shipped.order_id=h.order_id AND fact.observed_drive_thru IS TRUE) AS notice_seen_sent,
    (SELECT w.store_id FROM brickvault.fulfillment_shipped_revisions w
        JOIN brickvault.fulfillment_dispatch_events sent ON sent.event_id=w.status_event_id
        WHERE w.order_id=q.order_id AND w.revision=q.revision AND w.tracking=tracking.full_tracking
          AND sent.evidence_basis=evidence.prior_revision_basis) AS witnessed_shipment_store
FROM brickvault.fulfillment_handoff_shipping h
JOIN brickvault.fulfillment_shipping_documents d ON d.id=h.document_id
JOIN brickvault.fulfillment_postage po ON po.id=d.postage_id
JOIN brickvault.dispatch_handoff_sequence handoff ON handoff.id=h.handoff_id
JOIN brickvault.fulfillment_order_queue q ON q.order_id=h.order_id
JOIN brickvault.sim_order_revisions r ON r.order_id=q.order_id AND r.revision=q.revision
JOIN brickvault.fulfillment_order_terms used_terms ON used_terms.order_id=d.order_id AND used_terms.revision=d.revision
LEFT JOIN brickvault.fulfillment_address_reviews used_review ON used_review.command_id=d.address_review_id
CROSS JOIN LATERAL (
    SELECT coalesce(string_agg(number,', ' ORDER BY sequence) FILTER(WHERE first_use AND sequence<handoff.revision),'') predecessor,
        string_agg(number,', ' ORDER BY sequence) FILTER(WHERE first_use AND sequence<=handoff.revision) prefix,
        string_agg(number,', ' ORDER BY sequence) FILTER(WHERE first_use) full_tracking,
        coalesce(bool_and(tracked) FILTER(WHERE sequence<handoff.revision),true) prior_confirmed,
        bool_and(tracked) all_confirmed,coalesce(bool_or(status_done),false) status_confirmed
    FROM (
        SELECT e.revision AS sequence,p.tracking_number AS number,ts.state='confirmed' AS tracked,
            ss.state='confirmed' AS status_done,
            row_number() OVER(PARTITION BY p.tracking_number COLLATE "C" ORDER BY e.revision)=1 AS first_use
        FROM brickvault.fulfillment_handoff_shipping other
        JOIN brickvault.dispatch_handoff_sequence e ON e.id=other.handoff_id
        JOIN brickvault.fulfillment_shipping_documents doc ON doc.id=other.document_id
        JOIN brickvault.fulfillment_postage p ON p.id=doc.postage_id
        JOIN brickvault.fulfillment_dispatch_steps ts ON ts.handoff_id=other.handoff_id AND ts.kind='tracking'
        LEFT JOIN brickvault.fulfillment_dispatch_steps ss ON ss.handoff_id=other.handoff_id AND ss.kind='status'
        WHERE other.order_id=h.order_id
    ) handed
) tracking
CROSS JOIN LATERAL (
    WITH ordered AS (
        SELECT (line->>'inventoryId')::bigint inventory_id,line FROM jsonb_array_elements(r.evidence->'lines') line
    ), handed AS (
        SELECT u.inventory_id,u.quantity,original.line FROM brickvault.dispatch_shipped_lines u
        JOIN brickvault.fulfillment_handoff_shipping sh ON sh.handoff_id=u.event_id
        JOIN brickvault.sim_order_revisions accepted ON accepted.order_id=u.order_id AND accepted.revision=u.order_revision
        LEFT JOIN LATERAL (SELECT line FROM jsonb_array_elements(accepted.evidence->'lines') line
            WHERE (line->>'inventoryId')::bigint=u.inventory_id) original ON true
        WHERE sh.order_id=h.order_id AND u.order_id=sh.order_id
    ), compared AS (
        SELECT (o.line->>'quantity')::integer required,sum(u.quantity) shipped,
            bool_and(u.line IS NOT NULL AND o.line IS NOT NULL AND
                u.line-ARRAY['quantity','batch','line','unitPrice','currencyCode']=
                o.line-ARRAY['quantity','batch','line','unitPrice','currencyCode']) identity_matches
        FROM ordered o FULL JOIN handed u USING(inventory_id)
        GROUP BY coalesce(o.inventory_id,u.inventory_id),o.line
    )
    SELECT coalesce(bool_and(coalesce(shipped=required AND identity_matches,false)),false) complete,
        coalesce(bool_and(coalesce(shipped<=required AND identity_matches,false)) FILTER(WHERE shipped>0),false) compatible_subset
    FROM compared
) manifest
CROSS JOIN LATERAL (
    SELECT CASE WHEN h.opening_handoff_id IS NULL
           THEN (SELECT max(v.revision) FROM brickvault.fulfillment_events v WHERE v.order_id=h.order_id)
           ELSE (SELECT max(v.version) FROM brickvault.opening_custody_versions v WHERE v.remote_order=h.order_id)
           END AS custody_revision,
        (SELECT string_agg(x.handoff_id::text,',' ORDER BY x.handoff_id)
            FROM brickvault.fulfillment_handoff_shipping x WHERE x.order_id=h.order_id) handoffs
) scope
CROSS JOIN LATERAL (
    SELECT max(digest) FILTER(WHERE revision=q.revision) basis,max(digest) FILTER(WHERE revision=q.revision-1) prior_revision_basis
    FROM (SELECT v.revision,encode(sha256(convert_to(concat_ws('/',q.order_id,v.revision,coalesce(q.review_id::text,'original'),
        scope.custody_revision,scope.handoffs),'UTF8')),'hex') digest FROM (VALUES(q.revision),(q.revision-1)) v(revision)) fingerprints
) evidence;

-- Present one result in the order queue and custody detail. A previous
-- local-only receipt is not a publication instruction. Even a provider status
-- of SHIPPED cannot close an order without the exact local write witness.
CREATE VIEW brickvault.opening_dispatch_status AS
SELECT h.remote_order,
       CASE WHEN bool_or(t.handoff_id IS NULL) THEN 'opening-local'
            WHEN bool_or(s.state IN ('rejected','review')) AND bool_and(t.local_status='PAID'
                 AND t.eligible AND t.current_basis AND t.tracking_eligible AND NOT t.order_complete)
                 THEN 'opening-dispatch-review'
            WHEN bool_or(s.state IN ('rejected','review')) THEN 'opening-reconcile'
            WHEN bool_and(t.local_status='SHIPPED' AND t.eligible AND t.order_complete
                          AND t.witnessed_shipment_store IS NOT NULL
                          -- An untouched notice inherits the status step's commissioned store.
                          -- Confirmed steps always need their own matching store evidence.
                          AND (CASE WHEN s.kind='drive-thru' AND s.state='pending'
                                    THEN coalesce(s.store_id,order_status.store_id) ELSE s.store_id END)
                              IS NOT DISTINCT FROM t.witnessed_shipment_store)
                 THEN CASE WHEN bool_and(s.state='confirmed') THEN 'opening-closed' ELSE 'opening-dispatch' END
            WHEN bool_and(t.local_status='PAID' AND t.order_complete AND t.eligible)
                 THEN CASE WHEN bool_and(s.state='confirmed') THEN 'opening-sent' ELSE 'opening-dispatch' END
            ELSE 'opening-reconcile' END AS action
FROM brickvault.opening_handoffs h
LEFT JOIN brickvault.fulfillment_dispatch_targets t ON t.handoff_id=h.id
LEFT JOIN brickvault.fulfillment_dispatch_steps s ON s.handoff_id=t.handoff_id
LEFT JOIN brickvault.fulfillment_dispatch_steps order_status ON s.kind='drive-thru'
    AND order_status.handoff_id=s.handoff_id AND order_status.kind='status'
GROUP BY h.remote_order;
REVOKE ALL ON brickvault.opening_dispatch_status FROM PUBLIC;
