CREATE TABLE brickvault.intake_stations (
    id uuid PRIMARY KEY,
    workspace_id uuid NOT NULL,
    epoch bytea NOT NULL CHECK (octet_length(epoch) = 32),
    name varchar(80) NOT NULL CHECK (length(trim(name)) > 0),
    pairing_digest bytea UNIQUE CHECK (octet_length(pairing_digest) = 32),
    pairing_expires_at timestamptz NOT NULL,
    credential_digest bytea UNIQUE CHECK (octet_length(credential_digest) = 32),
    paired_at timestamptz,
    last_seen_at timestamptz,
    agent_version varchar(40),
    protocol_version integer CHECK (protocol_version = 1),
    capabilities text[] NOT NULL DEFAULT '{}' CHECK (capabilities <@
        ARRAY['camera_recognition','scale_tare','scale_sample','minifig_label']::text[]),
    revoked_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (pairing_digest IS NULL OR paired_at IS NULL),
    CHECK (credential_digest IS NULL OR (paired_at IS NOT NULL AND revoked_at IS NULL)),
    CHECK ((paired_at IS NULL) = (protocol_version IS NULL)),
    CHECK ((paired_at IS NULL) = (agent_version IS NULL)),
    CHECK (last_seen_at IS NULL OR paired_at IS NOT NULL),
    CHECK (revoked_at IS NULL OR (pairing_digest IS NULL AND credential_digest IS NULL))
);
CREATE INDEX intake_stations_workspace ON brickvault.intake_stations(workspace_id,created_at DESC);

CREATE TABLE brickvault.intake_station_jobs (
    id uuid PRIMARY KEY,
    station_id uuid NOT NULL REFERENCES brickvault.intake_stations(id),
    kind text NOT NULL CHECK (kind IN ('camera_recognition','scale_tare','scale_sample','minifig_label')),
    draft_id uuid,
    tare_job_id uuid,
    receipt_id uuid REFERENCES brickvault.deliveries(id),
    mode text CHECK (mode IN ('direct','queued')),
    replaces_job_id uuid UNIQUE REFERENCES brickvault.intake_station_jobs(id),
    payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
    state text NOT NULL CHECK (state IN ('held','queued','dispatched','succeeded','failed_before_effect','uncertain',
        'submitted','confirmed_printed','confirmed_not_printed','cancelled')),
    dispatch_digest bytea CHECK (octet_length(dispatch_digest) = 32),
    dispatched_at timestamptz,
    execute_before timestamptz,
    result_digest bytea CHECK (octet_length(result_digest) = 32),
    evidence jsonb CHECK (jsonb_typeof(evidence) = 'object'),
    review_note varchar(240),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    queued_until timestamptz,
    released_at timestamptz,
    completed_at timestamptz,
    UNIQUE (station_id,id),
    FOREIGN KEY (station_id,tare_job_id) REFERENCES brickvault.intake_station_jobs(station_id,id),
    CHECK ((kind = 'minifig_label') = (receipt_id IS NOT NULL)),
    CHECK ((kind <> 'minifig_label') = (draft_id IS NOT NULL)),
    CHECK ((kind = 'scale_sample') = (tare_job_id IS NOT NULL) AND tare_job_id IS DISTINCT FROM id),
    CHECK ((kind = 'minifig_label') = (mode IS NOT NULL)),
    CHECK (replaces_job_id IS NULL OR (kind = 'minifig_label' AND replaces_job_id <> id)),
    CHECK ((mode IS NOT DISTINCT FROM 'queued') = (queued_until IS NULL)),
    CHECK (state <> 'held' OR (mode IS NOT DISTINCT FROM 'queued' AND released_at IS NULL AND dispatched_at IS NULL)),
    CHECK (released_at IS NULL OR mode IS NOT DISTINCT FROM 'queued'),
    CHECK (mode IS DISTINCT FROM 'queued' OR state NOT IN ('queued','dispatched','submitted') OR released_at IS NOT NULL),
    CHECK ((dispatched_at IS NULL) = (dispatch_digest IS NULL)),
    CHECK ((dispatched_at IS NULL) = (execute_before IS NULL)),
    CHECK (execute_before IS NULL OR execute_before > dispatched_at),
    CHECK (result_digest IS NULL OR dispatched_at IS NOT NULL),
    CHECK (state NOT IN ('dispatched','succeeded','failed_before_effect','submitted') OR dispatched_at IS NOT NULL),
    CHECK ((state NOT IN ('held','queued','dispatched')) = (completed_at IS NOT NULL)),
    CHECK (state NOT IN ('submitted','confirmed_printed','confirmed_not_printed') OR kind = 'minifig_label'),
    CHECK (state <> 'succeeded' OR kind <> 'minifig_label'),
    CHECK ((state IN ('confirmed_printed','confirmed_not_printed')) = (review_note IS NOT NULL))
);
CREATE INDEX intake_station_jobs_read ON brickvault.intake_station_jobs(station_id,created_at DESC,id);
CREATE INDEX intake_station_jobs_queue ON brickvault.intake_station_jobs(station_id,created_at,id)
    WHERE state = 'queued';
CREATE UNIQUE INDEX intake_station_jobs_in_flight ON brickvault.intake_station_jobs(station_id)
    WHERE state = 'dispatched';
CREATE UNIQUE INDEX intake_station_jobs_initial_label ON brickvault.intake_station_jobs(receipt_id)
    WHERE receipt_id IS NOT NULL AND replaces_job_id IS NULL;
CREATE INDEX intake_station_jobs_receipt ON brickvault.intake_station_jobs(receipt_id,created_at DESC,id)
    WHERE receipt_id IS NOT NULL;
CREATE INDEX intake_station_jobs_tare ON brickvault.intake_station_jobs(station_id,dispatched_at DESC NULLS FIRST,created_at DESC,id DESC)
    WHERE kind = 'scale_tare';

CREATE TABLE brickvault.intake_station_events (
    id uuid PRIMARY KEY,
    station_id uuid NOT NULL REFERENCES brickvault.intake_stations(id),
    job_id uuid,
    event text NOT NULL CHECK (event IN ('pairing_created','paired','revoked','held','queued','released','dispatched',
        'succeeded','failed_before_effect','uncertain','submitted','confirmed_printed','confirmed_not_printed','cancelled')),
    actor text NOT NULL CHECK (actor IN ('operator','station','broker')),
    correlation_id uuid NOT NULL,
    occurred_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (station_id,job_id) REFERENCES brickvault.intake_station_jobs(station_id,id)
);
CREATE INDEX intake_station_events_station ON brickvault.intake_station_events(station_id,occurred_at,id);
