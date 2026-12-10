ALTER TABLE brickvault.sim_order_read_attempts DROP CONSTRAINT sim_order_read_attempts_verdict;
ALTER TABLE brickvault.sim_order_read_attempts ADD CONSTRAINT sim_order_read_attempts_verdict CHECK (CASE status
    WHEN 'accepted' THEN reason IS NULL AND stage IS NULL AND revision IS NOT NULL
    WHEN 'unchanged' THEN reason IS NULL AND stage IS NULL AND revision IS NOT NULL
    WHEN 'stale' THEN reason IS NOT DISTINCT FROM 'older-revision' AND stage IS NOT DISTINCT FROM 'coherence'
    WHEN 'interrupted' THEN reason IS NOT DISTINCT FROM 'interrupted' AND stage IS NULL AND items_simulator_revision IS NULL
    WHEN 'deferred' THEN stage IN ('header','items') AND reason IS NOT NULL AND reason IN
        ('admission-budget','admission-policy-review','admission-cooldown','admission-busy','throttled','maintenance') AND items_simulator_revision IS NULL
    ELSE stage IS NOT NULL AND reason IS NOT NULL AND reason IN ('http-error','unavailable','invalid-response','mismatched-order',
        'incoherent-revision','incomplete-batches','count-mismatch','ambiguous-lot','revision-conflict','shipment-store-unverified') END);

CREATE TABLE brickvault.fulfillment_command_closures (
    command_id uuid PRIMARY KEY REFERENCES brickvault.commands(command_id) DEFERRABLE INITIALLY DEFERRED,
    order_id bigint NOT NULL,
    original_kind text NOT NULL,
    client_digest text NOT NULL CHECK (client_digest ~ '^[a-f0-9]{64}$'),
    inspection_reason text NOT NULL CHECK (length(trim(inspection_reason)) BETWEEN 1 AND 500)
);

CREATE TABLE brickvault.fulfillment_refund_reviews (
    id uuid PRIMARY KEY REFERENCES brickvault.commands(command_id) DEFERRABLE INITIALLY DEFERRED,
    order_id bigint NOT NULL, revision integer NOT NULL, sequence_no integer NOT NULL CHECK(sequence_no>0),
    status text NOT NULL CHECK(status IN ('review','no-refund','observed')),
    evidence text NOT NULL, external_reference text, amount numeric, currency text,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE(order_id,sequence_no),
    FOREIGN KEY(order_id,revision) REFERENCES brickvault.sim_order_revisions(order_id,revision),
    CHECK ((status='observed' AND amount>0 AND currency ~ '^[A-Z]{3}$' AND external_reference IS NOT NULL
        AND amount IS NOT NULL AND currency IS NOT NULL) OR
        (status<>'observed' AND amount IS NULL AND currency IS NULL AND external_reference IS NULL))
);

CREATE UNIQUE INDEX fulfillment_observed_refund_reference ON brickvault.fulfillment_refund_reviews(order_id,external_reference)
    WHERE status='observed';

CREATE TABLE brickvault.fulfillment_postage (
    id uuid PRIMARY KEY REFERENCES brickvault.commands(command_id) DEFERRABLE INITIALLY DEFERRED,
    parcel_id uuid NOT NULL REFERENCES brickvault.fulfillment_parcels(id),
    carrier text NOT NULL CHECK (length(carrier) BETWEEN 1 AND 100),
    service text NOT NULL CHECK (length(service) BETWEEN 1 AND 120),
    purchase_reference text NOT NULL CHECK (length(purchase_reference) BETWEEN 1 AND 160),
    currency text NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
    actual_cost numeric NOT NULL CHECK (actual_cost>=0 AND actual_cost<1000000000 AND scale(actual_cost)<=4),
    tracking_number text NOT NULL CHECK (length(tracking_number) BETWEEN 1 AND 150 AND strpos(tracking_number,',')=0),
    label_pdf bytea CHECK (octet_length(label_pdf) BETWEEN 8 AND 8388608),
    label_digest bytea CHECK (octet_length(label_digest)=32),
    CHECK ((label_pdf IS NULL)=(label_digest IS NULL)),
    UNIQUE(id,parcel_id)
);
CREATE UNIQUE INDEX fulfillment_postage_purchase ON brickvault.fulfillment_postage(lower(carrier),purchase_reference);

CREATE TABLE brickvault.fulfillment_shipping_documents (
    id uuid PRIMARY KEY REFERENCES brickvault.commands(command_id) DEFERRABLE INITIALLY DEFERRED,
    kind text NOT NULL CHECK (kind IN ('pick','packing','postage')),
    order_id bigint NOT NULL,
    revision integer NOT NULL,
    address_review_id uuid,
    parcel_id uuid REFERENCES brickvault.fulfillment_parcels(id),
    pack_version integer,
    postage_id uuid,
    format text NOT NULL CHECK (format IN ('Letter','A4')),
    content bytea NOT NULL CHECK (octet_length(content)>0),
    digest bytea NOT NULL CHECK (octet_length(digest)=32),
    issued_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY(order_id,revision) REFERENCES brickvault.sim_order_revisions(order_id,revision),
    FOREIGN KEY(postage_id,parcel_id) REFERENCES brickvault.fulfillment_postage(id,parcel_id),
    CHECK ((kind='pick')=(parcel_id IS NULL) AND (parcel_id IS NULL)=(pack_version IS NULL)),
    CHECK ((kind='postage')=(postage_id IS NOT NULL))
);
CREATE INDEX fulfillment_shipping_document_order ON brickvault.fulfillment_shipping_documents(order_id,issued_at DESC,id);
CREATE INDEX fulfillment_shipping_document_parcel ON brickvault.fulfillment_shipping_documents(parcel_id,issued_at DESC,id);

CREATE TABLE brickvault.fulfillment_handoff_shipping (
    handoff_id uuid PRIMARY KEY REFERENCES brickvault.fulfillment_events(id) DEFERRABLE INITIALLY DEFERRED,
    parcel_id uuid NOT NULL UNIQUE REFERENCES brickvault.fulfillment_parcels(id),
    document_id uuid NOT NULL REFERENCES brickvault.fulfillment_shipping_documents(id),
    order_id bigint NOT NULL
);
CREATE INDEX fulfillment_handoff_order ON brickvault.fulfillment_handoff_shipping(order_id);
CREATE TABLE brickvault.fulfillment_dispatch_steps (
    id uuid PRIMARY KEY,
    handoff_id uuid NOT NULL REFERENCES brickvault.fulfillment_handoff_shipping(handoff_id),
    kind text NOT NULL CHECK (kind IN ('tracking','status','drive-thru')),
    state text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending','sending','verify','review','rejected','confirmed')),
    version integer NOT NULL DEFAULT 0 CHECK (version>=0),
    reason text NOT NULL DEFAULT 'awaiting_remote_read',
    store_id uuid,
    generation text,
    notice text NOT NULL DEFAULT 'none',
    next_check timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE(handoff_id,kind)
);
CREATE INDEX fulfillment_dispatch_due ON brickvault.fulfillment_dispatch_steps(next_check,id)
    WHERE state IN ('pending','sending','verify');
CREATE TABLE brickvault.fulfillment_dispatch_events (
    event_id uuid NOT NULL DEFAULT gen_random_uuid() UNIQUE,
    step_id uuid NOT NULL REFERENCES brickvault.fulfillment_dispatch_steps(id),
    version integer NOT NULL,
    state text NOT NULL,
    reason text NOT NULL,
    store_id uuid,
    observed_tracking text,
    observed_status text,
    observed_drive_thru boolean,
    evidence_order_revision integer CHECK(evidence_order_revision>0),
    evidence_basis text CHECK(evidence_basis ~ '^[a-f0-9]{64}$'),
    CHECK ((evidence_order_revision IS NULL)=(evidence_basis IS NULL)),
    CHECK (state<>'confirmed' OR evidence_basis IS NOT NULL),
    http_status integer,
    notice text NOT NULL CHECK (notice IN ('none','provider_accepted','provider_marked_sent','outcome_unknown')),
    command_id uuid UNIQUE REFERENCES brickvault.commands(command_id) DEFERRABLE INITIALLY DEFERRED,
    operator_reason text,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(step_id,version),
    UNIQUE(step_id,version,command_id),
    CHECK ((command_id IS NULL)=(operator_reason IS NULL)),
    CHECK (reason<>'revised_shipment_approved' OR command_id IS NOT NULL)
);
CREATE TABLE brickvault.fulfillment_dispatch_approvals (
    command_id uuid PRIMARY KEY REFERENCES brickvault.commands(command_id) DEFERRABLE INITIALLY DEFERRED,
    step_id uuid NOT NULL,
    step_version integer NOT NULL,
    order_id bigint NOT NULL,
    order_revision integer NOT NULL,
    manifest_basis text NOT NULL CHECK (manifest_basis ~ '^[a-f0-9]{64}$'),
    operator_reason text NOT NULL CHECK (length(btrim(operator_reason)) BETWEEN 1 AND 500),
    UNIQUE(step_id,step_version),
    FOREIGN KEY(step_id,step_version,command_id) REFERENCES brickvault.fulfillment_dispatch_events(step_id,version,command_id),
    FOREIGN KEY(order_id,order_revision) REFERENCES brickvault.sim_order_revisions(order_id,revision),
    FOREIGN KEY(command_id) REFERENCES brickvault.audit(command_id) DEFERRABLE INITIALLY DEFERRED
);
CREATE FUNCTION brickvault.record_shipment_evidence() RETURNS trigger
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
    INSERT INTO brickvault.fulfillment_handoff_shipping VALUES(NEW.id,NEW.parcel_id,selected,NEW.order_id);
    INSERT INTO brickvault.fulfillment_dispatch_steps(id,handoff_id,kind,generation)
        SELECT gen_random_uuid(),NEW.id,k,nullif(current_setting('brickvault.publication_generation',true),'')
        FROM (VALUES ('tracking'),('status'),('drive-thru')) AS steps(k)
        WHERE k='tracking' OR NOT EXISTS(
            SELECT 1 FROM brickvault.fulfillment_dispatch_steps s
            JOIN brickvault.fulfillment_handoff_shipping h ON h.handoff_id=s.handoff_id
            WHERE h.order_id=NEW.order_id AND s.kind=k
        );
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION brickvault.record_shipment_evidence() FROM PUBLIC;
CREATE TRIGGER require_current_postage BEFORE INSERT ON brickvault.fulfillment_events
FOR EACH ROW EXECUTE FUNCTION brickvault.record_shipment_evidence();

-- One status step belongs to the order. A new canonical revision, destination decision
-- or carrier handoff supersedes its settled receipt, but never retracts a sent notice.
CREATE FUNCTION brickvault.requalify_shipment_status() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    WITH reopened AS (
        UPDATE brickvault.fulfillment_dispatch_steps s
        SET state='pending',reason='shipment_manifest_changed',version=version+1,next_check=clock_timestamp()
        FROM brickvault.fulfillment_handoff_shipping h
        WHERE h.handoff_id=s.handoff_id AND h.order_id=NEW.order_id AND s.kind='status' AND s.state='confirmed'
        RETURNING s.id,s.version,s.state,s.reason,s.store_id,s.notice
    )
    INSERT INTO brickvault.fulfillment_dispatch_events(step_id,version,state,reason,store_id,notice)
        SELECT id,version,state,reason,store_id,notice FROM reopened;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION brickvault.requalify_shipment_status() FROM PUBLIC;
CREATE TRIGGER qualify_status_for_order_revision AFTER INSERT ON brickvault.sim_order_revisions
    FOR EACH ROW EXECUTE FUNCTION brickvault.requalify_shipment_status();
CREATE TRIGGER qualify_status_for_destination AFTER INSERT ON brickvault.fulfillment_address_reviews
    FOR EACH ROW EXECUTE FUNCTION brickvault.requalify_shipment_status();
CREATE TRIGGER qualify_status_for_parcel AFTER INSERT ON brickvault.fulfillment_events FOR EACH ROW WHEN(NEW.kind='handoff')
    EXECUTE FUNCTION brickvault.requalify_shipment_status();

-- A SHIPPED intake is safe for buyer demand only when this very collection witnessed
-- the same store and handed manifest as an earlier acknowledged write or a lost response on a connected local status request.
CREATE TABLE brickvault.fulfillment_shipped_revisions (
    order_id bigint NOT NULL,revision integer NOT NULL,store_id uuid NOT NULL,provider_token text NOT NULL,
    tracking text NOT NULL CHECK(length(tracking)>0),status_event_id uuid NOT NULL REFERENCES brickvault.fulfillment_dispatch_events(event_id),
    confirmed_event_id uuid REFERENCES brickvault.fulfillment_dispatch_events(event_id),
    PRIMARY KEY(order_id,revision),FOREIGN KEY(order_id,revision) REFERENCES brickvault.sim_order_revisions(order_id,revision),
    CHECK(provider_token ~ '^[a-f0-9]{64}$')
);
-- Limit the marketplace worker to the facts authorized by an actual parcel handoff.
CREATE VIEW brickvault.fulfillment_dispatch_targets AS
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
JOIN brickvault.fulfillment_events handoff ON handoff.id=h.handoff_id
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
        JOIN brickvault.fulfillment_events e ON e.id=other.handoff_id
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
        SELECT u.inventory_id,u.quantity,original.line FROM brickvault.fulfillment_movements u
        JOIN brickvault.fulfillment_handoff_shipping sh ON sh.handoff_id=u.event_id
        JOIN brickvault.fulfillment_events picked ON picked.id=u.pick_id
        JOIN brickvault.sim_order_revisions accepted ON accepted.order_id=picked.order_id AND accepted.revision=picked.order_revision
        LEFT JOIN LATERAL (SELECT line FROM jsonb_array_elements(accepted.evidence->'lines') line
            WHERE (line->>'inventoryId')::bigint=u.inventory_id) original ON true
        WHERE sh.order_id=h.order_id AND u.to_state='shipped'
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
    SELECT (SELECT max(v.revision) FROM brickvault.fulfillment_events v WHERE v.order_id=h.order_id) custody_revision,
        (SELECT string_agg(x.handoff_id::text,',' ORDER BY x.handoff_id)
            FROM brickvault.fulfillment_handoff_shipping x WHERE x.order_id=h.order_id) handoffs
) scope
CROSS JOIN LATERAL (
    SELECT max(digest) FILTER(WHERE revision=q.revision) basis,max(digest) FILTER(WHERE revision=q.revision-1) prior_revision_basis
    FROM (SELECT v.revision,encode(sha256(convert_to(concat_ws('/',q.order_id,v.revision,coalesce(q.review_id::text,'original'),
        scope.custody_revision,scope.handoffs),'UTF8')),'hex') digest FROM (VALUES(q.revision),(q.revision-1)) v(revision)) fingerprints
) evidence;

CREATE FUNCTION brickvault.witness_local_shipment(target_order bigint,target_revision integer,observed_store uuid,
    observed_tracking text,provider_token text) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog AS $$
    INSERT INTO brickvault.fulfillment_shipped_revisions(order_id,revision,store_id,provider_token,tracking,status_event_id,confirmed_event_id)
    SELECT r.order_id,r.revision,$3,$5,$4,outcome.event_id,readback.event_id
    FROM brickvault.sim_order_revisions r JOIN brickvault.sim_order_read_requests req ON req.id=r.request_id
    JOIN brickvault.sim_order_read_attempts intake ON intake.request_id=req.id AND intake.status='accepted' AND intake.revision=r.revision
    JOIN brickvault.fulfillment_order_terms terms ON terms.order_id=r.order_id AND terms.revision=r.revision
    JOIN brickvault.fulfillment_order_terms prior ON prior.order_id=r.order_id AND prior.revision=r.revision-1 AND prior.terms_digest=terms.terms_digest
    JOIN brickvault.fulfillment_dispatch_targets t ON t.order_id=r.order_id AND t.revision=r.revision
    JOIN brickvault.fulfillment_dispatch_steps status ON status.handoff_id=t.handoff_id AND status.kind='status'
    -- Use the latest attempt. A prepared-but-never-sent claim, definite rejection,
    -- transport connection failure, or superseding decision cannot borrow an older send.
    JOIN LATERAL(SELECT c.* FROM brickvault.fulfillment_dispatch_events c WHERE c.step_id=status.id
        AND c.reason='wire_claimed' AND c.recorded_at<req.started_at ORDER BY c.version DESC LIMIT 1) claim
        ON claim.store_id=$3 AND claim.evidence_order_revision=r.revision-1 AND claim.evidence_basis=t.prior_revision_basis
        AND claim.observed_tracking=$4 AND claim.observed_status IN ('PAID','PACKED')
    JOIN brickvault.fulfillment_dispatch_events outcome ON outcome.step_id=status.id AND outcome.version=claim.version+1
        AND outcome.store_id=$3 AND outcome.evidence_order_revision=claim.evidence_order_revision
        AND outcome.evidence_basis=claim.evidence_basis AND outcome.recorded_at<req.started_at
        AND (outcome.reason='write_acknowledged' AND outcome.http_status=200 OR
             outcome.reason='write_outcome_unknown' AND outcome.http_status IS NULL)
    LEFT JOIN LATERAL(SELECT e.* FROM brickvault.fulfillment_dispatch_events e WHERE e.step_id=status.id
        AND e.version>outcome.version AND e.recorded_at<req.started_at ORDER BY e.version DESC LIMIT 1) readback ON true
    WHERE r.order_id=$1 AND r.revision=$2 AND r.status='SHIPPED'
        AND r.xmin=pg_current_xact_id()::xid AND t.eligible AND t.order_complete AND t.all_confirmed
        AND t.full_tracking=$4
        AND (readback.event_id IS NULL OR (readback.version=outcome.version+1 AND readback.state='confirmed'
            AND readback.evidence_basis=claim.evidence_basis AND readback.evidence_order_revision=claim.evidence_order_revision
            AND readback.store_id=$3 AND readback.observed_status='SHIPPED' AND readback.observed_tracking=$4));
$$;
REVOKE ALL ON FUNCTION brickvault.witness_local_shipment(bigint,integer,uuid,text,text) FROM PUBLIC;

CREATE VIEW brickvault.fulfillment_work_queue AS
SELECT q.*,action.work_action,
    action.work_action IN ('pick','pack','handoff','dispatch') work_ready,
    action.work_action NOT IN ('pick','pack','handoff','dispatch','closed') work_review
FROM brickvault.fulfillment_order_queue q
LEFT JOIN LATERAL (
    SELECT bool_or(s.state IN ('rejected','review')) problem,
        bool_and(s.state='confirmed') settled
    FROM brickvault.fulfillment_dispatch_steps s JOIN brickvault.fulfillment_handoff_shipping h ON h.handoff_id=s.handoff_id
    WHERE h.order_id=q.order_id
) steps ON true
LEFT JOIN LATERAL (SELECT status FROM brickvault.fulfillment_refund_reviews WHERE order_id=q.order_id
    ORDER BY sequence_no DESC LIMIT 1) refund ON true
CROSS JOIN LATERAL (SELECT CASE
    WHEN q.next_action IN ('recover','review-contents','review-restock','review-amendment') THEN q.next_action
    WHEN steps.problem THEN 'review-dispatch'
    WHEN refund.status='review' THEN 'review-refund'
    WHEN q.next_action='closed' AND q.provider_status IN ('SHIPPED','RECEIVED','COMPLETED') AND NOT steps.settled THEN 'dispatch'
    WHEN steps.settled AND q.next_action='dispatch' THEN 'closed'
    ELSE q.next_action END work_action) action;
