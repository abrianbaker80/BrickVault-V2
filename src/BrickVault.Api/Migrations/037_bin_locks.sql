ALTER TABLE brickvault.commands DROP CONSTRAINT commands_kind_check;
ALTER TABLE brickvault.commands ADD CONSTRAINT commands_kind_check CHECK (kind IN
    ('catalog','location','purchase','delivery','putaway','offer','transfer','count','hold','hold-release',
     'stock-loss','recount','offer-withdrawal','quarantine','quarantine-release','shortage-closure','stock-loss-recovery',
     'part-out','part-out-output','location-label','location-archive','location-capacity','set-inspection',
     'pooled-offer-unapplied','invoice-component','sim-lot-bind','sim-lot-retire','sim-order-lot-resolve',
     'fulfillment-custody','fulfillment-address','fulfillment-document','fulfillment-postage','fulfillment-dispatch',
     'fulfillment-closure','fulfillment-refund','financial-settlement','financial-invoice-allocation','financial-invoice-allocation-closed',
     'intake-unit-weight','catalog-visual-color','catalog-visual-image','bin-lock-policy','bin-lock'));

-- Changing the workspace policy never edits a bin. Version zero means enforcement
-- is enabled with no configured locks on a fresh or upgraded workspace.
CREATE TABLE brickvault.bin_lock_policy_events (
    id uuid PRIMARY KEY,
    command_id uuid NOT NULL UNIQUE REFERENCES brickvault.audit(command_id) DEFERRABLE INITIALLY DEFERRED,
    version integer NOT NULL UNIQUE CHECK (version>0),
    enabled boolean NOT NULL
);
CREATE TABLE brickvault.bin_lock_policy_fence (singleton boolean PRIMARY KEY CHECK (singleton));
INSERT INTO brickvault.bin_lock_policy_fence VALUES (true);

-- Retain the exact physical identity at the time of locking. An edit to a
-- catalog row cannot silently retarget a bin. A null catalog ID is an unlock.
CREATE TABLE brickvault.bin_lock_events (
    id uuid PRIMARY KEY,
    command_id uuid NOT NULL UNIQUE REFERENCES brickvault.audit(command_id) DEFERRABLE INITIALLY DEFERRED,
    location_id uuid NOT NULL REFERENCES brickvault.locations(id),
    version integer NOT NULL CHECK (version>0),
    catalog_id uuid REFERENCES brickvault.catalog(id),
    catalog_revision integer CHECK (catalog_revision>0),
    source text,
    item_number text,
    variant text,
    color_id integer CHECK (color_id>=0),
    UNIQUE (location_id,version),
    CHECK ((catalog_id IS NULL AND num_nonnulls(catalog_revision,source,item_number,variant,color_id)=0)
        OR (catalog_id IS NOT NULL AND num_nonnulls(catalog_revision,source,item_number,color_id)=4))
);

CREATE FUNCTION brickvault.write_bin_lock_policy() RETURNS trigger LANGUAGE plpgsql
    SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    -- Give repeatable-read writers an observable row version when the policy
    -- changes. Shared placement readers can proceed concurrently on other bins.
    UPDATE brickvault.bin_lock_policy_fence SET singleton=true WHERE singleton;
    IF NOT FOUND OR NEW.version-1<>COALESCE((SELECT max(version) FROM brickvault.bin_lock_policy_events),0) THEN
        RAISE check_violation USING CONSTRAINT='bin_lock_policy_stale';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER write_bin_lock_policy BEFORE INSERT ON brickvault.bin_lock_policy_events
    FOR EACH ROW EXECUTE FUNCTION brickvault.write_bin_lock_policy();
REVOKE ALL ON FUNCTION brickvault.write_bin_lock_policy() FROM PUBLIC;

CREATE FUNCTION brickvault.write_bin_lock() RETURNS trigger LANGUAGE plpgsql
    SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    previous brickvault.bin_lock_events%ROWTYPE;
BEGIN
    PERFORM 1 FROM brickvault.locations WHERE id=NEW.location_id FOR SHARE;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='bin_lock_archived'; END IF;
    PERFORM brickvault.lock_location_capacity_fences(ARRAY[NEW.location_id]);
    PERFORM 1 FROM brickvault.bin_lock_policy_fence WHERE singleton FOR SHARE;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='bin_lock_policy_stale'; END IF;
    SELECT * INTO previous FROM brickvault.bin_lock_events
        WHERE location_id=NEW.location_id ORDER BY version DESC LIMIT 1;
    IF NEW.version-1<>COALESCE(previous.version,0) THEN
        RAISE check_violation USING CONSTRAINT='bin_lock_stale';
    END IF;
    IF (NEW.catalog_id IS NULL)=(previous.catalog_id IS NULL) THEN
        RAISE check_violation USING CONSTRAINT='bin_lock_state';
    END IF;
    IF NEW.catalog_id IS NOT NULL THEN
        IF NOT COALESCE((SELECT enabled FROM brickvault.bin_lock_policy_events ORDER BY version DESC LIMIT 1),true) THEN
            RAISE check_violation USING CONSTRAINT='bin_lock_disabled';
        END IF;
        IF EXISTS (SELECT FROM brickvault.location_registry_events WHERE location_id=NEW.location_id AND kind='archived') THEN
            RAISE check_violation USING CONSTRAINT='bin_lock_archived';
        END IF;
        SELECT source,item_number,variant,color_id INTO NEW.source,NEW.item_number,NEW.variant,NEW.color_id
            FROM brickvault.catalog WHERE id=NEW.catalog_id AND revision=NEW.catalog_revision
                AND integration_eligible AND item_type='part' AND color_state='known' FOR SHARE;
        IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='bin_lock_identity'; END IF;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER write_bin_lock BEFORE INSERT ON brickvault.bin_lock_events
    FOR EACH ROW EXECUTE FUNCTION brickvault.write_bin_lock();
REVOKE ALL ON FUNCTION brickvault.write_bin_lock() FROM PUBLIC;

CREATE FUNCTION brickvault.require_bin_lock_receipt() RETURNS trigger LANGUAGE plpgsql
    SET search_path=pg_catalog AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM brickvault.commands c
        WHERE c.command_id=NEW.command_id AND c.entity_id=NEW.id AND c.revision=NEW.version AND c.kind=TG_ARGV[0]) THEN
        RAISE check_violation USING CONSTRAINT='bin_lock_receipt_required';
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER require_bin_lock_receipt AFTER INSERT ON brickvault.bin_lock_events
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.require_bin_lock_receipt('bin-lock');
CREATE CONSTRAINT TRIGGER require_bin_lock_policy_receipt AFTER INSERT ON brickvault.bin_lock_policy_events
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.require_bin_lock_receipt('bin-lock-policy');
CREATE FUNCTION brickvault.require_bin_lock_event() RETURNS trigger LANGUAGE plpgsql
    SET search_path=pg_catalog AS $$
BEGIN
    IF NEW.kind='bin-lock' THEN
        PERFORM 1 FROM brickvault.bin_lock_events WHERE command_id=NEW.command_id;
    ELSE
        PERFORM 1 FROM brickvault.bin_lock_policy_events WHERE command_id=NEW.command_id;
    END IF;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='bin_lock_receipt_required'; END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER require_bin_lock_event AFTER INSERT ON brickvault.commands
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.kind IN ('bin-lock','bin-lock-policy'))
    EXECUTE FUNCTION brickvault.require_bin_lock_event();

-- The same predicate governs suggestions and committed incoming stock. A
-- transfer may carry an earlier revision whose original identity is unavailable.
CREATE FUNCTION brickvault.bin_allows_part(bin uuid, item uuid, recorded_revision integer DEFAULT NULL)
RETURNS boolean LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT NOT COALESCE((SELECT enabled FROM brickvault.bin_lock_policy_events ORDER BY version DESC LIMIT 1),true)
        OR NOT EXISTS (
            SELECT FROM (SELECT * FROM brickvault.bin_lock_events
                WHERE location_id=bin ORDER BY version DESC LIMIT 1) e
            WHERE e.catalog_id IS NOT NULL AND NOT EXISTS (
                SELECT FROM brickvault.catalog c WHERE c.id=item AND c.integration_eligible
                AND (recorded_revision IS NULL OR c.revision=recorded_revision)
                AND c.item_type='part' AND c.color_state='known' AND c.source=e.source AND c.item_number=e.item_number
                AND c.variant IS NOT DISTINCT FROM e.variant AND c.color_id=e.color_id))
$$;
REVOKE ALL ON FUNCTION brickvault.bin_allows_part(uuid,uuid,integer) FROM PUBLIC;

-- Existing placement/transfer/return guards hold the destination capacity
-- fence before these triggers run. Never block outgoing stock, physical counts,
-- inspections, or an in-place quarantine release on an already occupied bin.
CREATE FUNCTION brickvault.enforce_bin_lock() RETURNS trigger LANGUAGE plpgsql
    SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    bin uuid;
    item uuid;
    recorded integer;
    destination uuid;
BEGIN
    IF TG_TABLE_NAME='placements' THEN
        bin:=NEW.location_id;
        item:=NEW.catalog_id;
        recorded:=NEW.catalog_revision;
    ELSE
        IF TG_TABLE_NAME='placement_transfers' THEN
            destination:=NEW.id;
        ELSE
            destination:=COALESCE(NEW.returned_position_id,NEW.position_id);
        END IF;
        SELECT location_id,catalog_id,catalog_revision INTO STRICT bin,item,recorded
            FROM brickvault.placement_positions WHERE id=destination;
    END IF;
    PERFORM 1 FROM brickvault.bin_lock_policy_fence WHERE singleton FOR SHARE;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='bin_lock_policy_stale'; END IF;
    IF (SELECT catalog_id IS NOT NULL FROM brickvault.bin_lock_events
            WHERE location_id=bin ORDER BY version DESC LIMIT 1) THEN
        PERFORM 1 FROM brickvault.catalog WHERE id=item FOR SHARE;
        IF NOT brickvault.bin_allows_part(bin,item,recorded) THEN
            RAISE check_violation USING CONSTRAINT='bin_lock_conflict';
        END IF;
    END IF;
    RETURN NULL;
END;
$$;
CREATE TRIGGER enforce_incoming_bin_lock AFTER INSERT ON brickvault.placements
    FOR EACH ROW EXECUTE FUNCTION brickvault.enforce_bin_lock();
CREATE TRIGGER enforce_transfer_bin_lock AFTER INSERT ON brickvault.placement_transfers
    FOR EACH ROW EXECUTE FUNCTION brickvault.enforce_bin_lock();
CREATE TRIGGER enforce_return_bin_lock AFTER INSERT ON brickvault.fulfillment_movements
    FOR EACH ROW WHEN (NEW.to_state IN ('bin','quarantine') AND NEW.from_state<>'quarantine')
    EXECUTE FUNCTION brickvault.enforce_bin_lock();
REVOKE ALL ON FUNCTION brickvault.enforce_bin_lock() FROM PUBLIC;
