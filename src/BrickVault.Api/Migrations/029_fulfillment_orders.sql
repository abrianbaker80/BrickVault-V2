-- The generic revision and discovery views do not carry shipping addresses or payment details.
CREATE TABLE brickvault.fulfillment_order_terms (
    order_id bigint NOT NULL,
    revision integer NOT NULL,
    request_id uuid NOT NULL UNIQUE,
    terms jsonb NOT NULL CHECK (jsonb_typeof(terms)='object' AND jsonb_typeof(terms->'address')='object'),
    terms_digest bytea NOT NULL CHECK (octet_length(terms_digest)=32),
    PRIMARY KEY (order_id,revision),
    FOREIGN KEY (order_id,revision) REFERENCES brickvault.sim_order_revisions(order_id,revision),
    FOREIGN KEY (request_id,order_id) REFERENCES brickvault.sim_order_read_requests(id,order_id)
);

CREATE TABLE brickvault.fulfillment_address_reviews (
    command_id uuid PRIMARY KEY REFERENCES brickvault.commands(command_id) DEFERRABLE INITIALLY DEFERRED,
    order_id bigint NOT NULL,
    revision integer NOT NULL,
    sequence_no integer NOT NULL CHECK (sequence_no>0),
    action text NOT NULL CHECK (action IN ('approve','correct')),
    address jsonb NOT NULL CHECK (jsonb_typeof(address)='object'),
    reason text NOT NULL CHECK (length(btrim(reason)) BETWEEN 1 AND 500),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (order_id,sequence_no),
    FOREIGN KEY (order_id,revision) REFERENCES brickvault.fulfillment_order_terms(order_id,revision)
);

CREATE VIEW brickvault.fulfillment_line_obligations AS
SELECT d.order_id,d.inventory_id,d.required_quantity,d.state,d.reason,
    coalesce(a.allocated,0)::integer AS allocated,
    greatest(0,d.protected_quantity - coalesce(a.allocated,0) - coalesce(p.covered_quantity,0))::integer AS shortfall
FROM brickvault.current_customer_demands d
LEFT JOIN LATERAL (SELECT sum(quantity) allocated FROM brickvault.sim_customer_demand_allocations WHERE event_id=d.id) a ON true
LEFT JOIN brickvault.fulfillment_line_progress p ON p.order_id=d.order_id AND p.inventory_id=d.inventory_id;

CREATE VIEW brickvault.fulfillment_order_queue AS
WITH discovered AS (
    SELECT DISTINCT id::bigint order_id FROM brickvault.sim_order_scan_scopes s
    CROSS JOIN LATERAL jsonb_array_elements_text(s.order_ids) AS ids(id) WHERE s.status='read'
    UNION SELECT order_id FROM brickvault.sim_order_revisions
), summary AS (
    SELECT d.order_id,v.revision,v.status provider_status,v.total_count,v.terms->>'shippingMethod' shipping_method,
        v.terms->>'paymentStatus' payment_status,v.terms->'address' current_address,review.command_id review_id,
        review.address approved_address,original.address original_address,v.terms,
        coalesce(a.status IN ('accepted','unchanged'),false) contents_trusted,
        coalesce(demand.shortage,0)::bigint shortage,coalesce(demand.uncertain,false) uncertain,
        EXISTS (SELECT FROM brickvault.sim_customer_demand_frontiers f WHERE f.order_id=d.order_id AND f.revision=v.revision) allocated,
        EXISTS (SELECT FROM brickvault.fulfillment_restock_status rs WHERE rs.order_id=d.order_id AND rs.state<>'observed') restock_review,
        coalesce(p.picked_quantity,0) picked,coalesce(p.packed_quantity,0) packed,coalesce(p.shipped_quantity,0) shipped,
        coalesce(p.recovery_quantity,0) recovery,coalesce(p.quarantine_quantity,0) quarantine,coalesce(p.short_quantity,0) short_pick,
        coalesce(changes.changed,false) address_changed
    FROM discovered d
    LEFT JOIN LATERAL (
        SELECT r.revision,r.status,r.total_count,t.terms FROM brickvault.sim_order_revisions r
        LEFT JOIN brickvault.fulfillment_order_terms t USING(order_id,revision)
        WHERE r.order_id=d.order_id ORDER BY r.revision DESC LIMIT 1
    ) v ON true
    LEFT JOIN LATERAL (
        SELECT t.terms->'address' address FROM brickvault.fulfillment_order_terms t WHERE t.order_id=d.order_id
        ORDER BY t.revision LIMIT 1
    ) original ON true
    LEFT JOIN LATERAL (
        SELECT max(t.revision) earlier_revision,true changed FROM brickvault.fulfillment_order_terms t
        WHERE t.order_id=d.order_id AND t.revision<v.revision AND t.terms->'address' IS DISTINCT FROM v.terms->'address'
        HAVING count(*)>0
    ) changes ON true
    LEFT JOIN LATERAL (
        SELECT r.command_id,r.address FROM brickvault.fulfillment_address_reviews r
        WHERE r.order_id=d.order_id AND r.revision>coalesce(changes.earlier_revision,0) AND r.revision<=v.revision
        ORDER BY r.sequence_no DESC LIMIT 1
    ) review ON true
    LEFT JOIN LATERAL (
        SELECT a.status FROM brickvault.sim_order_read_requests r LEFT JOIN brickvault.sim_order_read_attempts a ON a.request_id=r.id
        WHERE r.order_id=d.order_id AND a.status IN ('accepted','unchanged','review','interrupted')
        ORDER BY r.sequence_no DESC LIMIT 1
    ) a ON true
    LEFT JOIN LATERAL (
        SELECT sum(shortfall) shortage,bool_or(state='review') uncertain
        FROM brickvault.fulfillment_line_obligations WHERE order_id=d.order_id
    ) demand ON true
    LEFT JOIN brickvault.fulfillment_order_progress p ON p.order_id=d.order_id
), checked AS (
    SELECT *,coalesce(lower(shipping_method) ~ '\m(pick[ -]?up|collection)\M',false) pickup,
        CASE WHEN review_id IS NOT NULL THEN 'approved'
             WHEN coalesce(btrim(current_address->>'recipient'),'')='' OR current_address->>'recipient' ~ '[[:cntrl:]]'
                 OR coalesce(btrim(current_address->>'full', E' \r\n\t'),'')=''
                 OR coalesce(current_address->>'countryCode','') !~ '^[A-Z]{2}$' THEN 'missing'
             WHEN address_changed THEN 'changed' ELSE 'original' END address_state
    FROM summary
), actions AS (
    SELECT *,CASE
        WHEN revision IS NULL THEN 'await-contents'
        WHEN NOT contents_trusted THEN 'review-contents'
        WHEN recovery>0 OR quarantine>0 THEN 'recover'
        WHEN pickup THEN 'review-pickup'
        WHEN short_pick>0 THEN 'short-pick'
        WHEN NOT allocated THEN 'await-allocation'
        WHEN provider_status IN ('SHIPPED','RECEIVED','COMPLETED') AND (shipped<total_count OR shipped=0) THEN 'review-handoff'
        WHEN uncertain THEN 'review-line'
        WHEN restock_review THEN 'review-restock'
        WHEN provider_status IN ('CANCELLED','CANCELED','COMPLETED','RECEIVED','SHIPPED','ARCHIVED') THEN 'closed'
        WHEN shortage>0 THEN 'resolve-shortage'
        WHEN provider_status NOT IN ('PAID','PENDING','UPDATED','PROCESSING','READY') THEN 'review-status'
        WHEN address_state IN ('changed','missing') OR coalesce(btrim(shipping_method),'')='' THEN 'review-shipping'
        WHEN packed>0 THEN 'handoff'
        WHEN picked>0 THEN 'pack'
        WHEN shipped>=total_count AND shipped>0 THEN 'dispatch'
        WHEN total_count=0 THEN 'review-line'
        ELSE 'pick' END next_action
    FROM checked
)
SELECT *,next_action IN ('pick','pack','handoff','dispatch') ready,
    next_action NOT IN ('pick','pack','handoff','dispatch','closed') needs_review
FROM actions;
