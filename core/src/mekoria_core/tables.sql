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
    -- The target of an Event or a Tombstone, to find those of a record.
    target_id uuid,
    -- A row needs the one before it, so the positions have no gap.
    previous_seq bigint GENERATED ALWAYS AS (NULLIF(seq, 0) - 1) STORED
        REFERENCES mekoria.record (seq)
);
CREATE INDEX ON mekoria.record (target_id, seq) WHERE target_id IS NOT NULL;

-- Every export that the store began to write. The app can add a row, and cannot
-- change or remove one.
CREATE TABLE mekoria.export (
    id uuid PRIMARY KEY,
    -- Its created_at, in nanoseconds since 1970: what the clock said when the
    -- store began the export. A timestamptz has microseconds only.
    created_ns bigint NOT NULL,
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

-- Where the cell keeps content: one row, or none if it has never kept any.
CREATE TABLE mekoria.content_store (
    -- The id in the file cell.json of the directory.
    directory_id uuid NOT NULL,
    -- The key that the rows of content_key are encrypted with. It is in a file.
    master_key_id uuid NOT NULL,
    is_only boolean PRIMARY KEY DEFAULT true CHECK (is_only)
);

-- Every Version whose bytes the cell has copied, and where they are. No record says
-- that (section 7.5). The app can add a row, and cannot change or remove one, also
-- after the content was destroyed.
CREATE TABLE mekoria.content (
    document_id uuid NOT NULL REFERENCES mekoria.record (id),
    -- The number of the version in the OCFL object of the Document, in the
    -- directory of the content. An export numbers its versions itself.
    number integer NOT NULL CHECK (number > 0),
    version_id uuid NOT NULL UNIQUE REFERENCES mekoria.record (id),
    -- The record with the pointer: the Version itself, or an embedded Event.
    pointer_seq bigint NOT NULL UNIQUE REFERENCES mekoria.record (seq),
    PRIMARY KEY (document_id, number)
);

-- The key of each content that was not destroyed, encrypted with the master key. A
-- destruction writes all rows again for a new master key, and removes the old ones.
CREATE TABLE mekoria.content_key (
    version_id uuid PRIMARY KEY,
    master_key_id uuid NOT NULL,
    wrapped bytea NOT NULL
);

-- A destruction of content that was begun and not finished: one row, or none. The
-- next writer finishes it.
CREATE TABLE mekoria.destruction (
    -- The ids and the fields of the Tombstones, as JSON.
    tombstones text NOT NULL,
    is_only boolean PRIMARY KEY DEFAULT true CHECK (is_only)
);
