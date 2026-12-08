-- One fixed simulated store. The local sequence orders attempts independent of wall-clock changes.
CREATE TABLE brickvault.sim_inventory_sweeps (
    id uuid PRIMARY KEY,
    sequence_no bigint NOT NULL UNIQUE CHECK (sequence_no > 0),
    started_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE brickvault.sim_inventory_scopes (
    sweep_id uuid NOT NULL REFERENCES brickvault.sim_inventory_sweeps(id),
    scope text NOT NULL CHECK (scope IN ('Y','S')),
    status text NOT NULL CHECK (status IN ('read','failed','unread','interrupted')),
    reason text,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (sweep_id,scope),
    UNIQUE (sweep_id,scope,status),
    CHECK (CASE status
        WHEN 'failed' THEN reason IS NOT NULL AND reason IN ('http-error','invalid-response','unavailable')
        WHEN 'interrupted' THEN reason IS NOT DISTINCT FROM 'interrupted'
        ELSE reason IS NULL END)
);

CREATE TABLE brickvault.sim_inventory_lots (
    sweep_id uuid NOT NULL,
    scope text NOT NULL,
    read_status text GENERATED ALWAYS AS ('read'::text) STORED,
    inventory_id bigint NOT NULL CHECK (inventory_id > 0),
    item_number varchar(128) NOT NULL CHECK (length(item_number)>0),
    item_type varchar(32) NOT NULL CHECK (length(item_type)>0),
    condition text NOT NULL CHECK (condition IN ('N','U')),
    completeness varchar(32) CHECK (length(completeness)>0),
    color_id integer NOT NULL CHECK (color_id>=0),
    quantity integer NOT NULL CHECK (quantity>=0),
    description varchar(4096) NOT NULL,
    stock_room_id text,
    PRIMARY KEY (sweep_id,inventory_id),
    FOREIGN KEY (sweep_id,scope,read_status) REFERENCES brickvault.sim_inventory_scopes(sweep_id,scope,status),
    CHECK ((scope='Y' AND stock_room_id IS NULL) OR (scope='S' AND stock_room_id IS NOT DISTINCT FROM 'A'))
);
