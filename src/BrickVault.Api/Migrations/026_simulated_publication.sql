CREATE TABLE brickvault.sim_publication_intents (
    id uuid PRIMARY KEY,
    offer_id uuid NOT NULL REFERENCES brickvault.offers(id),
    binding_id uuid REFERENCES brickvault.sim_lot_bindings(id),
    command jsonb NOT NULL CHECK(jsonb_typeof(command) = 'object'),
    basis jsonb NOT NULL CHECK(jsonb_typeof(basis) = 'object'),
    desired jsonb,
    observed jsonb,
    before_image jsonb,
    affected jsonb NOT NULL DEFAULT '[]' CHECK(jsonb_typeof(affected) = 'array'),
    attempt_id uuid UNIQUE,
    outcome jsonb,
    state text NOT NULL DEFAULT 'queued' CHECK(state IN ('queued','superseded','blocked','dispatching','uncertain',
        'confirmed','rejected','observed-converged','cancelled')),
    reason text NOT NULL,
    revision integer NOT NULL DEFAULT 1 CHECK(revision > 0),
    fenced boolean NOT NULL DEFAULT false,
    refresh_requested boolean NOT NULL DEFAULT false,
    next_eligible_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (NOT fenced OR (attempt_id IS NOT NULL AND state IN ('dispatching','uncertain','observed-converged')))
);

CREATE UNIQUE INDEX sim_publication_open_wire ON brickvault.sim_publication_intents ((1)) WHERE fenced;
CREATE INDEX sim_publication_queue ON brickvault.sim_publication_intents (created_at,id) WHERE state='queued';
CREATE INDEX sim_publication_offer_history ON brickvault.sim_publication_intents (offer_id,created_at DESC,id);

CREATE TABLE brickvault.sim_publication_events (
    intent_id uuid NOT NULL REFERENCES brickvault.sim_publication_intents(id),
    revision integer NOT NULL CHECK(revision > 0),
    state text NOT NULL,
    reason text NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    command_id uuid UNIQUE,
    command_hash text,
    operator_reason text,
    attempt_id uuid,
    outcome jsonb,
    PRIMARY KEY(intent_id,revision),
    CHECK ((command_id IS NULL) = (command_hash IS NULL))
);

CREATE TABLE brickvault.sim_publication_reads (
    id uuid PRIMARY KEY,
    intent_id uuid NOT NULL REFERENCES brickvault.sim_publication_intents(id),
    purpose text NOT NULL CHECK(purpose IN ('preflight','readback','review','settlement')),
    store_id uuid,
    received_writes bigint CHECK(received_writes >= 0),
    complete boolean NOT NULL,
    evidence jsonb NOT NULL CHECK(jsonb_typeof(evidence) = 'array'),
    failure text,
    observed_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX sim_publication_recent_reads ON brickvault.sim_publication_reads (observed_at DESC,id);

-- The worker may inspect listing terms only while it is processing an operator-authorized offer.
CREATE FUNCTION brickvault.read_offer_evidence(p_offers uuid[])
RETURNS TABLE(id uuid,purchase_id uuid,catalog_id uuid,catalog_revision integer,item_number text,item_type text,
    condition text,color_state text,color_id integer,completeness text,currency text,unit_price_minor integer,
    set_contents smallint,integration_eligible boolean,current_revision boolean,confirmed_origin boolean,
    variant text,price_scale_verified boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT o.id,o.purchase_id,o.catalog_id,o.catalog_revision,c.item_number::text,c.item_type::text,c.condition::text,
        c.color_state::text,c.color_id,c.completeness::text,o.currency::text,o.unit_price_minor,o.set_contents,
        c.integration_eligible,c.revision=o.catalog_revision,
        EXISTS (SELECT FROM brickvault.commands cmd JOIN brickvault.audit a ON a.command_id=cmd.command_id
                WHERE cmd.command_id=o.command_id AND cmd.entity_id=o.id AND cmd.kind='offer'),
        c.variant::text,o.price_scale_verified
    FROM brickvault.offers o JOIN brickvault.catalog c ON c.id=o.catalog_id
    WHERE o.id=ANY(p_offers) AND (session_user='bv_api' OR
        (session_user='bv_worker' AND EXISTS (SELECT FROM brickvault.sim_publication_intents i WHERE i.offer_id=o.id
            AND (i.state IN ('queued','dispatching') OR i.fenced OR i.refresh_requested))))
$$;
REVOKE ALL ON FUNCTION brickvault.read_offer_evidence(uuid[]) FROM PUBLIC;

CREATE FUNCTION brickvault.lock_publication_offer(p_offer uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    PERFORM p.id FROM brickvault.purchases p WHERE p.id IN (
        SELECT purchase_id FROM brickvault.offer_backing WHERE offer_id=p_offer UNION
        SELECT purchase_id FROM brickvault.offers WHERE id=p_offer
    ) ORDER BY p.id FOR UPDATE;
    PERFORM c.id FROM brickvault.catalog c JOIN brickvault.offers o ON o.catalog_id=c.id WHERE o.id=p_offer FOR SHARE OF c;
END;
$$;

CREATE FUNCTION brickvault.finish_publication_binding(p_attempt uuid, p_binding uuid, p_sweep uuid, p_inventory bigint,
    p_contents smallint, p_offer_evidence jsonb, p_digest bytea) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE live brickvault.sim_publication_intents%ROWTYPE;
BEGIN
    SELECT * INTO STRICT live FROM brickvault.sim_publication_intents WHERE attempt_id=p_attempt AND fenced
        AND state IN ('dispatching','uncertain','observed-converged');
    IF live.outcome->>'code' IS DISTINCT FROM 'acknowledged' OR p_inventory<=0 OR octet_length(p_digest)<>32 THEN
        RAISE check_violation USING CONSTRAINT='publication_binding_unverified';
    END IF;
    IF live.command->>'operation' = 'create' AND live.binding_id IS NULL
        AND live.outcome->>'returnedInventoryId' = p_inventory::text THEN
        INSERT INTO brickvault.commands(command_id,kind,digest,entity_id,revision,correlation_id)
            VALUES (p_attempt,'sim-lot-bind',p_digest,p_binding,1,p_attempt);
        INSERT INTO brickvault.audit(command_id,actor) VALUES (p_attempt,'operator');
        INSERT INTO brickvault.sim_lot_bindings(id,command_id,sweep_id,inventory_id,offer_id,reason,set_contents,offer_evidence)
            VALUES(p_binding,p_attempt,p_sweep,p_inventory,live.offer_id,'Confirmed simulator publication',p_contents,p_offer_evidence);
    ELSIF live.command->>'operation' = 'delete' AND live.binding_id=p_binding AND
        EXISTS(SELECT FROM brickvault.current_sim_lot_bindings WHERE id=p_binding AND offer_id=live.offer_id AND inventory_id=p_inventory) THEN
        INSERT INTO brickvault.commands(command_id,kind,digest,entity_id,revision,correlation_id)
            VALUES (p_attempt,'sim-lot-retire',p_digest,p_binding,2,p_attempt);
        INSERT INTO brickvault.audit(command_id,actor) VALUES (p_attempt,'operator');
        INSERT INTO brickvault.sim_lot_binding_retirements(binding_id,command_id,reason)
            VALUES(p_binding,p_attempt,'Confirmed simulator deletion');
    ELSE
        RAISE check_violation USING CONSTRAINT='publication_binding_unverified';
    END IF;
END;
$$;

REVOKE ALL ON FUNCTION brickvault.lock_publication_offer(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION brickvault.finish_publication_binding(uuid,uuid,uuid,bigint,smallint,jsonb,bytea) FROM PUBLIC;
