-- Fictional storage settings and layout for a disposable review database.
CREATE TABLE public.locations (
    location_id integer PRIMARY KEY,
    location_code text,
    location_name text,
    location_type text,
    full_path text,
    notes text,
    parent_location_id integer REFERENCES public.locations(location_id),
    is_archived boolean,
    sort_order integer,
    dimensions_length_mm real,
    dimensions_width_mm real,
    dimensions_height_mm real,
    capacity_quantity integer,
    max_skus integer,
    accepts_parts boolean,
    accepts_minifigs boolean,
    accepts_sets boolean,
    allow_new boolean,
    allow_used boolean,
    allow_color_mixing_override boolean,
    allow_part_mixing_override boolean
);

CREATE TABLE public.parts (
    part_id integer PRIMARY KEY,
    part_num text,
    bricklink_part_num text,
    category_id integer,
    dimensions_length_mm real,
    dimensions_width_mm real,
    dimensions_height_mm real
);

CREATE TABLE public.colors (color_id integer PRIMARY KEY);

CREATE TABLE public.category_packing_ratios (
    category_id integer PRIMARY KEY,
    packing_efficiency real,
    packing_efficiency_loose real
);

CREATE TABLE public.category_height_rules (category_id integer PRIMARY KEY, height_type text);

CREATE TABLE public.location_part_color_locks (
    location_id integer PRIMARY KEY REFERENCES public.locations(location_id),
    part_num text,
    color_id integer REFERENCES public.colors(color_id)
);

CREATE TABLE public.location_color_preferences (
    location_id integer REFERENCES public.locations(location_id),
    color_id integer REFERENCES public.colors(color_id),
    preference_type text,
    PRIMARY KEY (location_id, color_id)
);

CREATE TABLE public.location_code_aliases (
    alias_id integer PRIMARY KEY,
    location_id integer REFERENCES public.locations(location_id),
    alias_code text,
    retired_at timestamptz,
    expires_at timestamptz
);

CREATE TABLE public.app_settings (setting_key text PRIMARY KEY, setting_value text);

INSERT INTO public.locations (
    location_id, location_code, location_name, location_type, full_path, notes, parent_location_id, is_archived,
    sort_order, dimensions_length_mm, dimensions_width_mm, dimensions_height_mm, capacity_quantity, max_skus,
    accepts_parts, accepts_minifigs, accepts_sets, allow_new, allow_used, allow_color_mixing_override, allow_part_mixing_override
) VALUES
    (100, 'FIX-R01', 'Fixture room', 'room', 'Fixture room', NULL, NULL, false,
     10, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL),
    (101, 'FIX-C01', 'Fixture cabinet', 'cabinet', 'Fixture room/Fixture cabinet', NULL, 100, false,
     20, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL),
    (102, 'FIX-C01-D01', 'Fixture drawer', 'drawer', 'Fixture room/Fixture cabinet/Fixture drawer', NULL, 101, false,
     30, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL),
    (103, 'FIX-C01-D01-B01', 'Measured used-only bin', 'bin', 'Fixture room/Fixture cabinet/Fixture drawer/Measured used-only bin',
     'Fictional measured bin', 102, false, 40, 120, 80, 40, 80, 2, true, false, false, false, true, false, false),
    (104, 'FIX-C01-D01-B02', 'Empty unmeasured bin', 'bin', 'Fixture room/Fixture cabinet/Fixture drawer/Empty unmeasured bin',
     NULL, 102, false, 50, NULL, NULL, NULL, NULL, NULL, true, true, true, true, true, true, true),
    (105, 'FIX-C01-D01-B03', 'Archived fixture bin', 'bin', 'Fixture room/Fixture cabinet/Fixture drawer/Archived fixture bin', NULL, 102, true,
     60, 90, 65, 30, NULL, NULL, true, false, false, true, true, NULL, NULL),
    (106, 'UNASSIGNED', 'Unassigned', 'bin', 'Unassigned', NULL, NULL, false,
     70, NULL, NULL, NULL, NULL, NULL, true, true, true, true, true, NULL, NULL);

INSERT INTO public.parts (part_id, part_num, bricklink_part_num, category_id, dimensions_length_mm, dimensions_width_mm, dimensions_height_mm)
VALUES
    (201, 'fixture-plate', 'fixture-market-plate', 301, 60, 20, 10),
    (202, 'fixture-unmeasured', NULL, 301, NULL, NULL, NULL);

INSERT INTO public.colors (color_id) VALUES (401), (402);

INSERT INTO public.category_packing_ratios (category_id, packing_efficiency, packing_efficiency_loose)
VALUES (301, 0.8, 0.73);

INSERT INTO public.category_height_rules (category_id, height_type) VALUES (301, 'PLATE');

INSERT INTO public.location_part_color_locks (location_id, part_num, color_id) VALUES (103, 'fixture-plate', 401);

INSERT INTO public.location_color_preferences (location_id, color_id, preference_type) VALUES (103, 402, 'same_part_ok');

INSERT INTO public.location_code_aliases (alias_id, location_id, alias_code, retired_at, expires_at)
VALUES
    (501, 103, 'FIX-OLD', '2025-01-01T00:00:00Z', '2025-02-01T00:00:00Z'),
    (502, 103, 'FIX-SHARED', NULL, NULL),
    (503, 104, 'FIX-SHARED', NULL, NULL),
    (504, 103, 'FIX-CURRENT', NULL, NULL);

INSERT INTO public.app_settings (setting_key, setting_value)
VALUES
    ('location_allow_color_mixing', 'false'),
    ('location_allow_part_mixing', 'true'),
    ('location_prefer_consolidation', 'true'),
    ('location_practical_volume_mode', 'true'),
    ('location_max_bin_fill_percent', '85'),
    ('fixture_unrelated_setting', 'fixture-unrelated-value');
