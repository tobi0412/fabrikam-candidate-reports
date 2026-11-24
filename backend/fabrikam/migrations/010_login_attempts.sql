CREATE TABLE login_attempts (
    bucket text PRIMARY KEY,
    started_at timestamptz NOT NULL,
    attempts integer NOT NULL
);
