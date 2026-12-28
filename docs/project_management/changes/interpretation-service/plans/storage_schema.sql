-- PROJECT ONLY. Execute against an EMPTY temporary SQLite database.
-- Not a production migration runner; no existing application database is changed.
PRAGMA foreign_keys = ON;
BEGIN IMMEDIATE;

-- Keep the existing component-scoped ledger shape exactly.
CREATE TABLE IF NOT EXISTS schema_migrations (
    component TEXT,
    version INTEGER,
    PRIMARY KEY (component, version)
);

CREATE TABLE prompts (
    prompt_id TEXT PRIMARY KEY NOT NULL CHECK (length(trim(prompt_id)) > 0),
    created_at_us INTEGER NOT NULL CHECK (typeof(created_at_us) = 'integer')
);

CREATE TABLE prompt_versions (
    prompt_id TEXT NOT NULL,
    recipe_version TEXT NOT NULL CHECK (
        length(recipe_version) = 64 AND recipe_version NOT GLOB '*[^0-9a-f]*'
    ),
    recipe_text TEXT NOT NULL CHECK (length(trim(recipe_text)) > 0),
    created_at_us INTEGER NOT NULL CHECK (typeof(created_at_us) = 'integer'),
    PRIMARY KEY (prompt_id, recipe_version),
    FOREIGN KEY (prompt_id) REFERENCES prompts(prompt_id) ON DELETE RESTRICT
);

-- Published versions are append-only, including protection against REPLACE.
CREATE TRIGGER prompt_versions_no_duplicate
BEFORE INSERT ON prompt_versions
WHEN EXISTS (
    SELECT 1 FROM prompt_versions
    WHERE prompt_id = NEW.prompt_id AND recipe_version = NEW.recipe_version
)
BEGIN
    SELECT RAISE(ABORT, 'prompt version already exists');
END;

CREATE TRIGGER prompt_versions_no_update
BEFORE UPDATE ON prompt_versions
BEGIN
    SELECT RAISE(ABORT, 'published prompt version is immutable');
END;

CREATE TRIGGER prompt_versions_no_delete
BEFORE DELETE ON prompt_versions
BEGIN
    SELECT RAISE(ABORT, 'published prompt version must be retained');
END;

CREATE TABLE interpretation_operations (
    operation_id TEXT PRIMARY KEY NOT NULL CHECK (length(trim(operation_id)) > 0),
    chart_id TEXT NOT NULL CHECK (length(trim(chart_id)) > 0),
    request_type TEXT NOT NULL CHECK (length(trim(request_type)) > 0),
    subject_ref TEXT COLLATE BINARY NOT NULL CHECK (length(subject_ref) > 0),
    initiator_request_id TEXT NOT NULL CHECK (length(trim(initiator_request_id)) > 0),
    run_id TEXT NOT NULL CHECK (length(trim(run_id)) > 0),
    prompt_id TEXT,
    recipe_version TEXT,
    state TEXT NOT NULL CHECK (state IN ('active', 'ready', 'failed', 'cancelled')),
    created_at_us INTEGER NOT NULL CHECK (typeof(created_at_us) = 'integer'),
    finished_at_us INTEGER CHECK (finished_at_us IS NULL OR typeof(finished_at_us) = 'integer'),
    CHECK ((state = 'active' AND finished_at_us IS NULL)
        OR (state <> 'active' AND finished_at_us IS NOT NULL)),
    CHECK (finished_at_us IS NULL OR finished_at_us >= created_at_us),
    CHECK ((prompt_id IS NULL AND recipe_version IS NULL)
        OR (prompt_id IS NOT NULL AND recipe_version IS NOT NULL
            AND length(trim(prompt_id)) > 0 AND length(trim(recipe_version)) > 0)),
    UNIQUE (operation_id, prompt_id, recipe_version),
    FOREIGN KEY (prompt_id, recipe_version)
        REFERENCES prompt_versions(prompt_id, recipe_version) ON DELETE RESTRICT
);

CREATE TRIGGER interpretation_operations_prompt_pin
BEFORE UPDATE OF prompt_id, recipe_version ON interpretation_operations
WHEN OLD.prompt_id IS NOT NULL AND
    (NEW.prompt_id IS NOT OLD.prompt_id OR NEW.recipe_version IS NOT OLD.recipe_version)
BEGIN
    SELECT RAISE(ABORT, 'operation prompt version is pinned');
END;

CREATE INDEX interpretation_operations_identity
    ON interpretation_operations(chart_id, request_type, subject_ref);

CREATE TABLE interpretation_attempts (
    operation_id TEXT NOT NULL,
    attempt_no INTEGER NOT NULL CHECK (typeof(attempt_no) = 'integer' AND attempt_no IN (1, 2)),
    prompt_id TEXT NOT NULL CHECK (length(trim(prompt_id)) > 0),
    recipe_version TEXT NOT NULL CHECK (length(trim(recipe_version)) > 0),
    requested_model TEXT NOT NULL CHECK (length(trim(requested_model)) > 0),
    response_model TEXT CHECK (response_model IS NULL OR length(trim(response_model)) > 0),
    max_tokens INTEGER NOT NULL CHECK (typeof(max_tokens) = 'integer' AND max_tokens = 3000),
    gateway_state TEXT NOT NULL CHECK (gateway_state IN ('not_dispatched', 'in_flight', 'response', 'error', 'unknown')),
    outcome TEXT NOT NULL CHECK (outcome IN ('pending', 'saved', 'generation_failed', 'output_rejected', 'storage_failed', 'cancelled', 'admission_denied', 'unknown')),
    created_at_us INTEGER NOT NULL CHECK (typeof(created_at_us) = 'integer'),
    dispatched_at_us INTEGER CHECK (dispatched_at_us IS NULL OR typeof(dispatched_at_us) = 'integer'),
    response_received_at_us INTEGER CHECK (response_received_at_us IS NULL OR typeof(response_received_at_us) = 'integer'),
    tokens_in INTEGER CHECK (tokens_in IS NULL OR (typeof(tokens_in) = 'integer' AND tokens_in >= 0)),
    tokens_out INTEGER CHECK (tokens_out IS NULL OR (typeof(tokens_out) = 'integer' AND tokens_out >= 0)),
    cost_usd TEXT CHECK (cost_usd IS NULL OR (
        typeof(cost_usd) = 'text' AND length(cost_usd) > 0
        AND cost_usd NOT GLOB '*[^0-9.]*' AND cost_usd GLOB '[0-9]*'
        AND substr(cost_usd, -1) GLOB '[0-9]'
        AND length(cost_usd) - length(replace(cost_usd, '.', '')) <= 1
        AND (length(cost_usd) = 1 OR substr(cost_usd, 1, 1) <> '0' OR substr(cost_usd, 2, 1) = '.')
    )),
    PRIMARY KEY (operation_id, attempt_no),
    UNIQUE (operation_id, attempt_no, prompt_id, recipe_version),
    FOREIGN KEY (operation_id, prompt_id, recipe_version)
        REFERENCES interpretation_operations(operation_id, prompt_id, recipe_version) ON DELETE RESTRICT,
    CHECK (dispatched_at_us IS NULL OR dispatched_at_us >= created_at_us),
    CHECK (response_received_at_us IS NULL OR (dispatched_at_us IS NOT NULL AND response_received_at_us >= dispatched_at_us)),
    CHECK (gateway_state <> 'response' OR (response_model IS NOT NULL AND response_received_at_us IS NOT NULL))
);

CREATE TABLE interpretations (
    chart_id TEXT NOT NULL CHECK (length(trim(chart_id)) > 0),
    request_type TEXT NOT NULL CHECK (length(trim(request_type)) > 0),
    subject_ref TEXT COLLATE BINARY NOT NULL CHECK (length(subject_ref) > 0),
    text TEXT NOT NULL CHECK (length(trim(text)) > 0),
    source_operation_id TEXT NOT NULL,
    source_attempt_no INTEGER NOT NULL,
    prompt_id TEXT NOT NULL CHECK (length(trim(prompt_id)) > 0),
    recipe_version TEXT NOT NULL CHECK (length(trim(recipe_version)) > 0),
    model TEXT NOT NULL CHECK (length(trim(model)) > 0),
    generated_at_us INTEGER NOT NULL CHECK (typeof(generated_at_us) = 'integer'),
    stored_at_us INTEGER NOT NULL CHECK (typeof(stored_at_us) = 'integer' AND stored_at_us >= generated_at_us),
    tokens_in INTEGER CHECK (tokens_in IS NULL OR (typeof(tokens_in) = 'integer' AND tokens_in >= 0)),
    tokens_out INTEGER CHECK (tokens_out IS NULL OR (typeof(tokens_out) = 'integer' AND tokens_out >= 0)),
    cost_usd TEXT CHECK (cost_usd IS NULL OR (
        typeof(cost_usd) = 'text' AND length(cost_usd) > 0
        AND cost_usd NOT GLOB '*[^0-9.]*' AND cost_usd GLOB '[0-9]*'
        AND substr(cost_usd, -1) GLOB '[0-9]'
        AND length(cost_usd) - length(replace(cost_usd, '.', '')) <= 1
        AND (length(cost_usd) = 1 OR substr(cost_usd, 1, 1) <> '0' OR substr(cost_usd, 2, 1) = '.')
    )),
    PRIMARY KEY (chart_id, request_type, subject_ref),
    UNIQUE (source_operation_id, source_attempt_no),
    FOREIGN KEY (source_operation_id, source_attempt_no, prompt_id, recipe_version)
        REFERENCES interpretation_attempts(operation_id, attempt_no, prompt_id, recipe_version) ON DELETE RESTRICT
);

-- Owned by AdmissionControl, not by the ready-result store.
CREATE TABLE admission_reservations (
    reservation_id TEXT PRIMARY KEY NOT NULL CHECK (length(trim(reservation_id)) > 0),
    operation_id TEXT NOT NULL,
    attempt_no INTEGER NOT NULL,
    budget_subject_id TEXT NOT NULL CHECK (length(trim(budget_subject_id)) > 0),
    reserved_cost_usd TEXT NOT NULL CHECK (
        typeof(reserved_cost_usd) = 'text' AND length(reserved_cost_usd) > 0
        AND reserved_cost_usd NOT GLOB '*[^0-9.]*' AND reserved_cost_usd GLOB '[0-9]*'
        AND substr(reserved_cost_usd, -1) GLOB '[0-9]'
        AND length(reserved_cost_usd) - length(replace(reserved_cost_usd, '.', '')) <= 1
        AND (length(reserved_cost_usd) = 1 OR substr(reserved_cost_usd, 1, 1) <> '0' OR substr(reserved_cost_usd, 2, 1) = '.')
    ),
    state TEXT NOT NULL CHECK (state IN ('reserved', 'committed', 'cancelled', 'expired')),
    created_at_us INTEGER NOT NULL CHECK (typeof(created_at_us) = 'integer'),
    lease_expires_at_us INTEGER NOT NULL CHECK (typeof(lease_expires_at_us) = 'integer' AND lease_expires_at_us > created_at_us),
    settled_at_us INTEGER CHECK (settled_at_us IS NULL OR typeof(settled_at_us) = 'integer'),
    UNIQUE (operation_id, attempt_no),
    FOREIGN KEY (operation_id, attempt_no)
        REFERENCES interpretation_attempts(operation_id, attempt_no) ON DELETE RESTRICT,
    CHECK ((state = 'reserved' AND settled_at_us IS NULL)
        OR (state <> 'reserved' AND settled_at_us IS NOT NULL)),
    CHECK (settled_at_us IS NULL OR settled_at_us >= created_at_us)
);

CREATE INDEX admission_reservations_expiry
    ON admission_reservations(lease_expires_at_us) WHERE state = 'reserved';
CREATE INDEX admission_reservations_budget
    ON admission_reservations(budget_subject_id, created_at_us);

INSERT INTO schema_migrations(component, version) VALUES ('prompt_registry', 1);
INSERT INTO schema_migrations(component, version) VALUES ('interpretation', 1);
INSERT INTO schema_migrations(component, version) VALUES ('admission', 1);
COMMIT;
