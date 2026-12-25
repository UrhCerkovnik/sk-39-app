-- Database tables for the Notes app.
-- "IF NOT EXISTS" makes it safe to run again: provision.sh runs it on every provision.

CREATE TABLE IF NOT EXISTS users (
    id            SERIAL PRIMARY KEY,
    username      VARCHAR(32) NOT NULL UNIQUE,
    password_hash TEXT        NOT NULL,          -- salted hash, never the plain password
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS notes (
    id         SERIAL PRIMARY KEY,
    user_id    INTEGER       NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    body       VARCHAR(2000) NOT NULL,
    created_at TIMESTAMPTZ   NOT NULL DEFAULT now()
);

-- Notes are always looked up by user, an index makes that fast.
CREATE INDEX IF NOT EXISTS notes_user_idx ON notes (user_id);
