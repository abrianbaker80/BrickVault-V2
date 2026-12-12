ALTER TABLE brickvault.commands DROP CONSTRAINT commands_kind_check;
ALTER TABLE brickvault.commands ADD CONSTRAINT commands_kind_check CHECK (kind IN
    ('catalog','location','purchase','delivery','putaway','offer','transfer','count','hold','hold-release',
     'stock-loss','recount','offer-withdrawal','quarantine','quarantine-release','shortage-closure','stock-loss-recovery',
     'part-out','part-out-output','location-label','location-archive','location-capacity','set-inspection',
     'pooled-offer-unapplied','invoice-component','sim-lot-bind','sim-lot-retire','sim-order-lot-resolve',
     'fulfillment-custody','fulfillment-address','fulfillment-document','fulfillment-postage','fulfillment-dispatch',
     'fulfillment-closure','fulfillment-refund','financial-settlement','financial-invoice-allocation','financial-invoice-allocation-closed',
     'intake-unit-weight','catalog-visual-color','catalog-visual-image'));

-- Retain the selected catalog revision as evidence even if a different part
-- later updates the same source/color pair. A null name is a recorded clear.
CREATE TABLE brickvault.catalog_visual_colors (
    id uuid PRIMARY KEY,
    command_id uuid NOT NULL UNIQUE REFERENCES brickvault.commands(command_id) DEFERRABLE INITIALLY DEFERRED,
    catalog_id uuid NOT NULL REFERENCES brickvault.catalog(id),
    catalog_revision integer NOT NULL CHECK (catalog_revision > 0),
    catalog_source varchar(80) NOT NULL CHECK (length(btrim(catalog_source)) > 0),
    color_id integer NOT NULL CHECK (color_id >= 0),
    version integer NOT NULL CHECK (version > 0),
    name varchar(80) CHECK (length(btrim(name)) > 0),
    rgb varchar(7) CHECK (rgb ~ '^#[0-9A-F]{6}$'),
    source varchar(80) NOT NULL CHECK (length(btrim(source)) > 0),
    license text NOT NULL CHECK (license IN ('operator-owned','permitted')),
    CHECK (name IS NOT NULL OR rgb IS NULL),
    UNIQUE (catalog_source, color_id, version)
);

-- Store only a fixed-size RGB raster or an explicit clear, never file bytes,
-- file paths, EXIF metadata, URLs or provider credentials.
CREATE TABLE brickvault.catalog_visual_images (
    id uuid PRIMARY KEY,
    command_id uuid NOT NULL UNIQUE REFERENCES brickvault.commands(command_id) DEFERRABLE INITIALLY DEFERRED,
    catalog_id uuid NOT NULL REFERENCES brickvault.catalog(id),
    catalog_revision integer NOT NULL CHECK (catalog_revision > 0),
    version integer NOT NULL CHECK (version > 0),
    pixels bytea CHECK (octet_length(pixels) = 160 * 160 * 3),
    source varchar(80) NOT NULL CHECK (length(btrim(source)) > 0),
    license text NOT NULL CHECK (license IN ('operator-owned','permitted')),
    UNIQUE (catalog_id, catalog_revision, version)
);
