-- The tables of one cell. create_store runs this file once, as the owner, and
-- then gives the role of the app only the permissions that it needs.

CREATE SCHEMA mekoria;

-- One database holds one cell, so this table has one row.
CREATE TABLE mekoria.cell (
    id uuid NOT NULL,
    tables_version integer NOT NULL,
    is_only boolean PRIMARY KEY DEFAULT true CHECK (is_only)
);

-- Every record that the cell has written. The app can add a row, and cannot
-- change or remove one.
CREATE TABLE mekoria.record (
    -- The position in the record tree.
    seq bigint PRIMARY KEY CHECK (seq >= 0),
    id uuid NOT NULL UNIQUE,
    type text NOT NULL,
    -- The record as one line of JSON. It is text and not jsonb, because jsonb
    -- refuses the escape \u0000 and does not keep every number as it is written.
    body text NOT NULL,
    leaf_hash bytea NOT NULL CHECK (octet_length(leaf_hash) = 64),
    -- A row needs the one before it, so the positions have no gap.
    previous_seq bigint GENERATED ALWAYS AS (NULLIF(seq, 0) - 1) STORED
        REFERENCES mekoria.record (seq)
);

-- Every export that the store began to write. The app can add a row, and cannot
-- change or remove one.
CREATE TABLE mekoria.export (
    id uuid PRIMARY KEY,
    -- Its created_at, in nanoseconds since 1970. A timestamptz has microseconds
    -- only. Every record that the cell writes later has a later recorded_at.
    created_ns bigint NOT NULL UNIQUE,
    -- The number of records that the cell had then. The hashes of these records
    -- give the root of the export.
    size bigint NOT NULL CHECK (size >= 0)
);

-- What each connector said last, to continue from there. This is no record, and
-- the app replaces it.
CREATE TABLE mekoria.connector_cursor (
    source_id uuid PRIMARY KEY,
    value text NOT NULL
);
