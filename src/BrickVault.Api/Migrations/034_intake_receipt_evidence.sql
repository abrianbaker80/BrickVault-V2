ALTER TABLE brickvault.commands DROP CONSTRAINT commands_kind_check;
ALTER TABLE brickvault.commands ADD CONSTRAINT commands_kind_check CHECK (kind IN
    ('catalog','location','purchase','delivery','putaway','offer','transfer','count','hold','hold-release',
     'stock-loss','recount','offer-withdrawal','quarantine','quarantine-release','shortage-closure','stock-loss-recovery',
     'part-out','part-out-output','location-label','location-archive','location-capacity','set-inspection',
     'pooled-offer-unapplied','invoice-component','sim-lot-bind','sim-lot-retire','sim-order-lot-resolve',
     'fulfillment-custody','fulfillment-address','fulfillment-document','fulfillment-postage','fulfillment-dispatch',
     'fulfillment-closure','fulfillment-refund','financial-settlement','financial-invoice-allocation','financial-invoice-allocation-closed',
     'intake-unit-weight'));

CREATE TABLE brickvault.intake_unit_weights (
    id uuid PRIMARY KEY,
    command_id uuid NOT NULL UNIQUE REFERENCES brickvault.commands(command_id) DEFERRABLE INITIALLY DEFERRED,
    catalog_id uuid NOT NULL REFERENCES brickvault.catalog(id),
    catalog_revision integer NOT NULL CHECK (catalog_revision>0),
    version integer NOT NULL CHECK (version>0),
    grams_per_piece numeric NOT NULL CHECK (grams_per_piece>0 AND grams_per_piece<1000000 AND scale(grams_per_piece)<=6),
    source text NOT NULL CHECK (length(btrim(source)) BETWEEN 1 AND 160),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (catalog_id,catalog_revision,version)
);

CREATE TABLE brickvault.intake_receipt_evidence (
    delivery_id uuid PRIMARY KEY REFERENCES brickvault.deliveries(id),
    draft_id uuid NOT NULL UNIQUE,
    camera_job_id uuid UNIQUE,
    tare_job_id uuid UNIQUE,
    sample_job_id uuid UNIQUE,
    weight_id uuid REFERENCES brickvault.intake_unit_weights(id),
    camera jsonb,
    scale jsonb,
    CHECK ((camera_job_id IS NULL) = (camera IS NULL)),
    CHECK ((sample_job_id IS NULL) = (scale IS NULL) AND (tare_job_id IS NULL) = (scale IS NULL)
        AND (weight_id IS NULL) = (scale IS NULL)),
    CHECK (camera IS NOT NULL OR scale IS NOT NULL)
);

CREATE TABLE brickvault.intake_receipt_label_intents (
    delivery_id uuid NOT NULL REFERENCES brickvault.deliveries(id),
    revision integer NOT NULL CHECK (revision>0),
    job_id uuid NOT NULL UNIQUE,
    station_id uuid NOT NULL REFERENCES brickvault.intake_stations(id),
    replaces_job_id uuid REFERENCES brickvault.intake_station_jobs(id),
    mode text NOT NULL CHECK (mode IN ('direct','queued')),
    label_notes text CHECK (length(btrim(label_notes)) BETWEEN 1 AND 80),
    label_price numeric CHECK (label_price>=0 AND label_price<=1000000 AND scale(label_price)<=4),
    label_currency varchar(3) CHECK (label_currency ~ '^[A-Z]{3}$'),
    snapshot jsonb NOT NULL,
    PRIMARY KEY (delivery_id,revision),
    CHECK ((label_price IS NULL) = (label_currency IS NULL))
);
