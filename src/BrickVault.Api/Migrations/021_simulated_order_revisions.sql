-- Orders are discovered separately. An immutable request and outcome make every refresh replayable.
CREATE TABLE brickvault.sim_order_read_requests (
    id uuid PRIMARY KEY CHECK (id <> '00000000-0000-0000-0000-000000000000'),
    order_id bigint NOT NULL CHECK (order_id > 0),
    sequence_no bigint NOT NULL UNIQUE CHECK (sequence_no > 0),
    started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (id,order_id)
);

CREATE INDEX sim_order_read_requests_history ON brickvault.sim_order_read_requests (order_id, sequence_no DESC);

-- Witness the header before requesting items so interruption cannot discard a trusted marker.
CREATE TABLE brickvault.sim_order_read_headers (
    request_id uuid PRIMARY KEY REFERENCES brickvault.sim_order_read_requests(id),
    simulator_revision integer NOT NULL CHECK (simulator_revision > 0),
    observed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (request_id,simulator_revision)
);

CREATE TABLE brickvault.sim_order_revisions (
    order_id bigint NOT NULL,
    revision integer NOT NULL CHECK (revision > 0),
    simulator_revision integer NOT NULL CHECK (simulator_revision > 0),
    observed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    request_id uuid NOT NULL UNIQUE,
    status text NOT NULL CHECK (status COLLATE "C" ~ '^[A-Z][A-Z0-9_-]{0,39}$'),
    total_count integer NOT NULL CHECK (total_count >= 0),
    unique_count integer NOT NULL CHECK (unique_count >= 0 AND unique_count <= 10000 AND unique_count <= total_count),
    batch_count integer NOT NULL CHECK (batch_count >= 0 AND batch_count <= unique_count AND (batch_count > 0 OR unique_count = 0)),
    evidence jsonb NOT NULL,
    PRIMARY KEY (order_id,revision),
    UNIQUE (order_id,simulator_revision),
    FOREIGN KEY (request_id,order_id) REFERENCES brickvault.sim_order_read_requests (id,order_id),
    CHECK (CASE WHEN jsonb_typeof(evidence) = 'object' AND jsonb_typeof(evidence->'lines') = 'array' THEN
        evidence ?& array['dateOrdered','cost','lines'] AND (evidence - array['dateOrdered','cost','lines']) = '{}'::jsonb
        AND jsonb_typeof(evidence->'dateOrdered') IN ('string','null') AND jsonb_typeof(evidence->'cost') = 'object'
        AND jsonb_array_length(evidence->'lines') = unique_count ELSE false END)
);

CREATE TABLE brickvault.sim_order_read_attempts (
    request_id uuid PRIMARY KEY,
    order_id bigint NOT NULL,
    finished_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    status text NOT NULL CHECK (status IN ('accepted','unchanged','stale','review','interrupted')),
    reason text,
    stage text CHECK (stage IN ('header','items','coherence')),
    simulator_revision integer CHECK (simulator_revision > 0),
    header_simulator_revision integer CHECK (header_simulator_revision > 0),
    items_simulator_revision integer CHECK (items_simulator_revision > 0),
    revision integer,
    FOREIGN KEY (request_id,order_id) REFERENCES brickvault.sim_order_read_requests (id,order_id),
    FOREIGN KEY (request_id,header_simulator_revision) REFERENCES brickvault.sim_order_read_headers (request_id,simulator_revision),
    FOREIGN KEY (order_id,revision) REFERENCES brickvault.sim_order_revisions (order_id,revision),
    CHECK (simulator_revision IS NOT DISTINCT FROM greatest(header_simulator_revision,items_simulator_revision)),
    CHECK (status NOT IN ('accepted','unchanged','stale') OR
        (simulator_revision IS NOT NULL AND header_simulator_revision IS NOT DISTINCT FROM items_simulator_revision)),
    CHECK (CASE status
        WHEN 'accepted' THEN reason IS NULL AND stage IS NULL AND revision IS NOT NULL
        WHEN 'unchanged' THEN reason IS NULL AND stage IS NULL AND revision IS NOT NULL
        WHEN 'stale' THEN reason IS NOT DISTINCT FROM 'older-revision' AND stage IS NOT DISTINCT FROM 'coherence'
        WHEN 'interrupted' THEN reason IS NOT DISTINCT FROM 'interrupted' AND stage IS NULL AND items_simulator_revision IS NULL
        ELSE stage IS NOT NULL AND reason IS NOT NULL AND reason IN ('http-error','unavailable','invalid-response','mismatched-order',
            'incoherent-revision','incomplete-batches','count-mismatch','ambiguous-lot','revision-conflict') END)
);
