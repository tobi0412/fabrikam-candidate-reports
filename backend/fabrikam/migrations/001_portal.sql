CREATE TABLE accounts (
  id text PRIMARY KEY,
  username text UNIQUE NOT NULL,
  password_hash text NOT NULL,
  role text NOT NULL CHECK (role IN ('Consultant', 'Manager'))
);
CREATE TABLE sessions (
  token_hash text PRIMARY KEY,
  account_id text NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  expires_at timestamptz NOT NULL
);
CREATE TABLE template_proposals (
  id text PRIMARY KEY,
  filename text NOT NULL,
  docx bytea,
  created_at timestamptz NOT NULL,
  revision integer NOT NULL DEFAULT 0,
  state text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'reviewable', 'confirmed', 'canceled')),
  review jsonb,
  summary jsonb
);
CREATE TABLE template_versions (
  id text PRIMARY KEY,
  proposal_id text UNIQUE NOT NULL REFERENCES template_proposals(id),
  confirmed_at timestamptz NOT NULL,
  checklist jsonb NOT NULL
);
CREATE TABLE portal_state (
  singleton boolean PRIMARY KEY CHECK (singleton),
  active_version_id text REFERENCES template_versions(id),
  model_pause_until timestamptz
);
INSERT INTO portal_state (singleton) VALUES (TRUE);
CREATE TABLE positions (
  id text PRIMARY KEY,
  job_title text NOT NULL,
  hiring_company text NOT NULL,
  created_by text NOT NULL REFERENCES accounts(id),
  created_at timestamptz NOT NULL,
  pinned_version_id text REFERENCES template_versions(id)
);
CREATE TABLE position_checklists (
  position_id text NOT NULL REFERENCES positions(id) ON DELETE CASCADE,
  version_id text NOT NULL REFERENCES template_versions(id),
  field_ids text[] NOT NULL,
  PRIMARY KEY (position_id, version_id)
);
CREATE TABLE candidates (
  id text PRIMARY KEY,
  position_id text NOT NULL REFERENCES positions(id) ON DELETE CASCADE,
  created_at timestamptz NOT NULL,
  latest_cv_revision_id text NOT NULL,
  available_artifact_id text
);
CREATE INDEX candidates_position ON candidates (position_id, created_at, id);
CREATE TABLE cv_revisions (
  id text PRIMARY KEY,
  candidate_id text NOT NULL REFERENCES candidates(id) ON DELETE CASCADE,
  filename text NOT NULL,
  pdf bytea NOT NULL,
  UNIQUE (candidate_id, id)
);
ALTER TABLE candidates ADD FOREIGN KEY (id, latest_cv_revision_id)
  REFERENCES cv_revisions(candidate_id, id) DEFERRABLE INITIALLY DEFERRED;
CREATE TABLE jobs (
  id text PRIMARY KEY,
  proposal_id text UNIQUE REFERENCES template_proposals(id),
  candidate_id text REFERENCES candidates(id) ON DELETE CASCADE,
  cv_revision_id text,
  version_id text REFERENCES template_versions(id),
  generation_number integer CHECK (generation_number > 0),
  job_title text,
  hiring_company text,
  keep_label_field_ids text[],
  created_at timestamptz NOT NULL,
  state text NOT NULL DEFAULT 'queued'
    CHECK (state IN ('queued', 'running', 'retry_wait', 'succeeded', 'failed', 'canceled')),
  claim_token text,
  retry_count integer NOT NULL DEFAULT 0 CHECK (retry_count BETWEEN 0 AND 2),
  next_attempt_at timestamptz,
  warning_code text,
  error_code text,
  UNIQUE (candidate_id, generation_number),
  UNIQUE (candidate_id, id),
  FOREIGN KEY (candidate_id, cv_revision_id) REFERENCES cv_revisions(candidate_id, id) ON DELETE CASCADE,
  CHECK ((proposal_id IS NOT NULL AND num_nonnulls(candidate_id, cv_revision_id, version_id,
    generation_number, job_title, hiring_company, keep_label_field_ids) = 0) OR
    (proposal_id IS NULL AND num_nonnulls(candidate_id, cv_revision_id, version_id,
    generation_number, job_title, hiring_company, keep_label_field_ids) = 7)),
  CHECK ((state = 'running') = (claim_token IS NOT NULL)),
  CHECK ((state = 'retry_wait') = (next_attempt_at IS NOT NULL)),
  CHECK ((state = 'failed') = (error_code IS NOT NULL)),
  CHECK (warning_code IS NULL OR (state = 'succeeded' AND candidate_id IS NOT NULL))
);
CREATE INDEX jobs_queue ON jobs (created_at, id) WHERE state IN ('queued', 'retry_wait');
CREATE TABLE report_artifacts (
  id text PRIMARY KEY,
  candidate_id text NOT NULL,
  job_id text UNIQUE NOT NULL,
  filename text NOT NULL,
  docx bytea NOT NULL,
  extraction jsonb NOT NULL,
  UNIQUE (candidate_id, id),
  FOREIGN KEY (candidate_id, job_id) REFERENCES jobs(candidate_id, id) ON DELETE CASCADE
);
ALTER TABLE candidates ADD FOREIGN KEY (id, available_artifact_id)
  REFERENCES report_artifacts(candidate_id, id) DEFERRABLE INITIALLY DEFERRED;
CREATE TABLE submissions (
  account_id text NOT NULL REFERENCES accounts(id),
  operation text NOT NULL,
  target_id text NOT NULL,
  request_key text NOT NULL,
  expires_at timestamptz NOT NULL,
  fingerprint text,
  status integer,
  response jsonb,
  resources text[] NOT NULL,
  PRIMARY KEY (account_id, operation, target_id, request_key)
);
CREATE INDEX submissions_resources ON submissions USING gin (resources);
CREATE TABLE model_reservations (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  reserved_at timestamptz NOT NULL,
  tokens integer NOT NULL CHECK (tokens > 0 AND tokens <= 9000)
);
CREATE INDEX model_reservations_window ON model_reservations (reserved_at);
