-- The tables of one cell. create_store runs this file once, as the owner, and
-- then gives the roles of the app and of the readers only the permissions that
-- they need, and the policies of row-level security.

CREATE SCHEMA mekoria;

-- One database holds one cell, so this table has one row.
CREATE TABLE mekoria.cell (
    id uuid NOT NULL,
    tables_version integer NOT NULL,
    -- How old the access lists of a Source can be, in nanoseconds, before a reader
    -- sees none of its Documents. Only the owner can change it.
    access_max_age_ns bigint NOT NULL CHECK (access_max_age_ns > 0),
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
    -- What the record is about, to find the records about another one: the target of
    -- an Event or a Tombstone, or the subject of an Edge or a Decision.
    target_id uuid,
    -- The object of an Edge.
    object_id uuid,
    -- The Document that the record belongs to: a Document itself, the Document of
    -- a Version, that of the target of an Event or a Tombstone, and that of the
    -- subject of an Edge or a Decision that is what a person said. NULL for the other
    -- records. A reader sees a record only through its Document.
    document_id uuid,
    -- The Documents that a reader must be able to read too, as the record names them
    -- or a record of them, or is about one that does. NULL if there is none.
    other_document_ids uuid[],
    -- The Persons that the record names. NULL if it names none.
    person_ids uuid[],
    -- What a reader sees of a Person: the name and the identifiers, as JSON. It is not
    -- taken from the body when someone reads, because the functions of PostgreSQL for
    -- JSON refuse the escape \u0000.
    shown text,
    -- The digest of the bytes of a Version, to find the others with the same bytes.
    -- Only a Version has one here: that of an embedded Event is its target's.
    digest bytea CHECK (octet_length(digest) = 64),
    -- A row needs the one before it, so the positions have no gap.
    previous_seq bigint GENERATED ALWAYS AS (NULLIF(seq, 0) - 1) STORED
        REFERENCES mekoria.record (seq),
    CHECK ((digest IS NOT NULL) = (type = 'version')),
    CHECK ((shown IS NOT NULL) = (type = 'person'))
);
CREATE INDEX ON mekoria.record (target_id, seq) WHERE target_id IS NOT NULL;
CREATE INDEX ON mekoria.record (object_id) WHERE object_id IS NOT NULL;
CREATE INDEX ON mekoria.record (document_id) WHERE document_id IS NOT NULL;
CREATE INDEX ON mekoria.record (digest) WHERE digest IS NOT NULL;
CREATE INDEX ON mekoria.record (type, seq) WHERE type IN ('edge', 'decision');
ALTER TABLE mekoria.record ENABLE ROW LEVEL SECURITY;

-- Every export that the store began to write. The app can add a row, and cannot
-- change or remove one.
CREATE TABLE mekoria.export (
    id uuid PRIMARY KEY,
    -- Its created_at, in nanoseconds since 1970: what the clock said when the
    -- store began the export. A timestamptz has microseconds only.
    created_ns bigint NOT NULL,
    -- The first position that it covers.
    base bigint NOT NULL CHECK (base >= 0),
    -- The number of records that the cell had then. The hashes of these records
    -- give the root of the export.
    size bigint NOT NULL CHECK (size >= base),
    -- Whether it has the content that the cell kept, in the clear.
    has_content boolean NOT NULL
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
    -- The key of the log in the directory, encrypted with the master key too.
    records_key bytea NOT NULL,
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
ALTER TABLE mekoria.content ENABLE ROW LEVEL SECURITY;

-- The key of each content that was not destroyed, encrypted with the master key. A
-- destruction writes all rows again for a new master key, and removes the old ones.
CREATE TABLE mekoria.content_key (
    version_id uuid PRIMARY KEY,
    master_key_id uuid NOT NULL,
    wrapped bytea NOT NULL
);
ALTER TABLE mekoria.content_key ENABLE ROW LEVEL SECURITY;

-- A destruction of content that was begun and not finished: one row, or none. The
-- next writer finishes it.
CREATE TABLE mekoria.destruction (
    -- The ids and the fields of the Tombstones, as JSON.
    tombstones text NOT NULL,
    is_only boolean PRIMARY KEY DEFAULT true CHECK (is_only)
);

-- The access list of each Document as its source gave it last. It is no record, and
-- the app replaces it: the `access` of a Version says who could read the version
-- when the record was written, and a source can change the list without a new
-- version.
CREATE TABLE mekoria.access (
    document_id uuid PRIMARY KEY REFERENCES mekoria.record (id),
    source_id uuid NOT NULL
);

-- The principals of each access list. A Document whose source gave no list has none.
CREATE TABLE mekoria.access_entry (
    document_id uuid NOT NULL REFERENCES mekoria.access (document_id),
    principal_kind text NOT NULL
        CHECK (principal_kind IN ('user', 'group', 'domain', 'anyone')),
    -- The source's identifier of the principal, and '' for anyone.
    principal text NOT NULL CHECK (principal_kind <> 'anyone' OR principal = ''),
    PRIMARY KEY (document_id, principal_kind, principal)
);

-- When the last run of each Source began that read all that its connector gave, in
-- nanoseconds since 1970, as the clock of the database said. The access lists of the
-- Source are those of that time, because a connector gives all of them when the run
-- ends, or gives a version again when its access list changes.
CREATE TABLE mekoria.access_check (
    source_id uuid PRIMARY KEY,
    checked_ns bigint NOT NULL
);

-- The principals of the person who reads in this transaction, as the app set them
-- with set_config: a JSON array of objects with the text fields source_id, kind and
-- principal. NULL if the app set none.
CREATE FUNCTION mekoria.principals() RETURNS jsonb
    LANGUAGE sql STABLE
    RETURN nullif(current_setting('mekoria.principals', true), '')::jsonb;

-- Whether principals may read a Document by the access list that the cell has: the
-- list has one of them, or `anyone`, and the lists of its Source are not older than
-- the cell allows. If their time is in the future, the clock was wrong, and nobody
-- knows how old they are. It reads the tables of the access lists, which a reader
-- cannot read.
CREATE FUNCTION mekoria.may_read(document uuid, principals jsonb) RETURNS boolean
    LANGUAGE sql STABLE STRICT SECURITY DEFINER
    SET search_path = pg_catalog, pg_temp
BEGIN ATOMIC
    SELECT jsonb_typeof(principals) = 'array' AND EXISTS (
        SELECT FROM mekoria.access AS a
        JOIN mekoria.access_check AS c ON c.source_id = a.source_id
        JOIN mekoria.access_entry AS e ON e.document_id = a.document_id
        WHERE a.document_id = document
        AND c.checked_ns >= extract(epoch FROM statement_timestamp()) * 1000000000
            - (SELECT access_max_age_ns FROM mekoria.cell)
        AND c.checked_ns <= extract(epoch FROM statement_timestamp()) * 1000000000
        AND (
            e.principal_kind = 'anyone'
            OR EXISTS (
                SELECT FROM jsonb_to_recordset(principals)
                    AS p (source_id uuid, kind text, principal text)
                WHERE p.source_id = a.source_id
                AND p.kind = e.principal_kind
                AND p.principal = e.principal
            )
        )
    );
END;
REVOKE ALL ON FUNCTION mekoria.may_read FROM PUBLIC;

-- Whether principals may read every one of some Documents.
CREATE FUNCTION mekoria.may_read_all(documents uuid[], principals jsonb) RETURNS boolean
    LANGUAGE sql STABLE STRICT
    SET search_path = pg_catalog, pg_temp
BEGIN ATOMIC
    SELECT NOT EXISTS (
        SELECT FROM unnest(documents) AS document
        WHERE mekoria.may_read(document, principals) IS NOT TRUE
    );
END;
REVOKE ALL ON FUNCTION mekoria.may_read_all FROM PUBLIC;

-- Whether principals may read a record with this document_id and these
-- other_document_ids. The policy of the readers and `people` both ask this function, so
-- they always agree.
--
-- It has no SET search_path, and must not get one. PostgreSQL writes a function without
-- a setting into the query. One with a setting is called for each row, and to read all
-- records then took six times as long. It is safe without: the names in its body were
-- looked up when it was made, and it has only the rights of who calls it.
CREATE FUNCTION mekoria.may_read_record(
    document uuid, others uuid[], principals jsonb
) RETURNS boolean
    LANGUAGE sql STABLE
BEGIN ATOMIC
    SELECT mekoria.may_read(document, principals)
        AND (others IS NULL OR mekoria.may_read_all(others, principals));
END;
REVOKE ALL ON FUNCTION mekoria.may_read_record FROM PUBLIC;

-- What a reader sees of the Persons that some records name, if principals may read these
-- records. A reader sees no Person itself: its record has the time and the Source of the
-- first item that named them, which can be a hidden one.
CREATE FUNCTION mekoria.people(records uuid[], principals jsonb)
    RETURNS TABLE (id uuid, shown text)
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, pg_temp
BEGIN ATOMIC
    SELECT p.id, p.shown FROM mekoria.record AS p WHERE p.id IN (
        SELECT unnest(r.person_ids) FROM mekoria.record AS r
        WHERE r.id = ANY(records)
        AND mekoria.may_read_record(r.document_id, r.other_document_ids, principals)
    );
END;
REVOKE ALL ON FUNCTION mekoria.people FROM PUBLIC;
