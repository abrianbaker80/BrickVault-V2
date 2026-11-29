ALTER TABLE brickvault.commands DROP CONSTRAINT commands_kind_check;
ALTER TABLE brickvault.commands ADD CONSTRAINT commands_kind_check CHECK (kind IN
    ('catalog','location','purchase','delivery','putaway','offer','transfer','count','hold','hold-release',
     'stock-loss','recount','offer-withdrawal','quarantine','quarantine-release','shortage-closure','stock-loss-recovery',
     'part-out','part-out-output','location-label','location-archive','location-capacity','set-inspection',
     'pooled-offer-unapplied','invoice-component'));

-- Historical pending charges stay on their original purchase. Only new, separately sourced
-- entries are stored here. A NULL amount records that the amount is explicitly unknown.
CREATE TABLE brickvault.purchase_invoice_components (
    id uuid PRIMARY KEY,
    command_id uuid NOT NULL UNIQUE REFERENCES brickvault.commands(command_id) DEFERRABLE INITIALLY DEFERRED,
    purchase_id uuid NOT NULL REFERENCES brickvault.purchases(id),
    expected_revision integer NOT NULL CHECK (expected_revision > 0 AND expected_revision < 2147483647),
    component_kind text NOT NULL CHECK (component_kind IN ('freight','fee','discount')),
    amount_minor integer CHECK (amount_minor BETWEEN 0 AND 100000000),
    currency varchar(3) NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
    source varchar(160) NOT NULL CHECK (length(source) > 0 AND source=btrim(source) AND source !~ '[[:cntrl:]]'),
    UNIQUE (purchase_id,expected_revision)
);

CREATE FUNCTION brickvault.record_invoice_component() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE purchase_currency text;
BEGIN
    UPDATE brickvault.purchases SET revision=revision+1
    WHERE id=NEW.purchase_id AND revision=NEW.expected_revision RETURNING currency INTO purchase_currency;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='invoice_revision_conflict'; END IF;
    IF NEW.currency<>purchase_currency THEN RAISE check_violation USING CONSTRAINT='invoice_currency_mismatch'; END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER record_invoice_component BEFORE INSERT ON brickvault.purchase_invoice_components
    FOR EACH ROW EXECUTE FUNCTION brickvault.record_invoice_component();

CREATE FUNCTION brickvault.require_invoice_component_receipt() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM brickvault.purchase_invoice_components i JOIN brickvault.commands c USING(command_id)
        JOIN brickvault.audit a USING(command_id) WHERE i.command_id=NEW.command_id AND c.entity_id=i.id
        AND c.kind='invoice-component' AND c.revision=i.expected_revision+1) THEN
        RAISE check_violation USING CONSTRAINT='invoice_component_receipt_required';
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER require_invoice_component_receipt AFTER INSERT ON brickvault.purchase_invoice_components
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.require_invoice_component_receipt();
CREATE CONSTRAINT TRIGGER require_invoice_component_command AFTER INSERT ON brickvault.commands
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.kind='invoice-component')
    EXECUTE FUNCTION brickvault.require_invoice_component_receipt();
REVOKE ALL ON FUNCTION brickvault.record_invoice_component(), brickvault.require_invoice_component_receipt() FROM PUBLIC;
