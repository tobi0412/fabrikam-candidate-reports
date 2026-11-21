-- Hosted identities keep a stable attribution ID and have no local login.
ALTER TABLE accounts ALTER COLUMN username DROP NOT NULL,
    ALTER COLUMN password_hash DROP NOT NULL,
    ADD CONSTRAINT account_credentials CHECK (
        (username IS NOT NULL AND password_hash IS NOT NULL AND id NOT LIKE 'entra:%')
        OR (username IS NULL AND password_hash IS NULL AND id LIKE 'entra:%')
    );
