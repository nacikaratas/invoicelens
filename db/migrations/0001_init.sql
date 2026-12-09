-- invoicelens schema. Business rules that must hold no matter which code path writes are enforced here.

CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- The uploaded file, stored once. sha256 makes re-uploads idempotent.
CREATE TABLE documents (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    sha256     char(64) NOT NULL UNIQUE,
    filename   text NOT NULL CHECK (length(filename) BETWEEN 1 AND 255),
    mime_type  text NOT NULL CHECK (mime_type IN ('application/pdf', 'image/png', 'image/jpeg', 'application/xml')),
    size_bytes integer NOT NULL CHECK (size_bytes > 0),
    content    bytea NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- Known suppliers (the vendor master). Looked up by tax id (primary key); the registered name is then compared with
-- the extracted one using pg_trgm similarity() to catch "right VKN, wrong company" extractions. No trigram index:
-- the lookup is by key, and a GIN index on name would never be used (see docs/database.md).
CREATE TABLE vendors (
    tax_id text PRIMARY KEY CHECK (tax_id ~ '^[0-9]{10,11}$'),
    name   text NOT NULL
);

CREATE TABLE invoices (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id     uuid NOT NULL UNIQUE REFERENCES documents (id),
    status          text NOT NULL CHECK (status IN ('needs_review', 'approved', 'rejected')),
    source          text NOT NULL CHECK (source IN ('ubl', 'text', 'vision')),
    -- flat map: field path -> {value, confidence, source, evidence_text, bbox}
    fields          jsonb NOT NULL CHECK (jsonb_typeof(fields) = 'object'),
    issues          jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(issues) = 'array'),
    review_reasons  jsonb NOT NULL DEFAULT '[]',
    raw_text        text,
    min_confidence  numeric(4, 3) NOT NULL CHECK (min_confidence BETWEEN 0 AND 1),
    -- typed copies of the parsed header, for indexing and for the approval constraint
    seller_tax_id   text,
    invoice_number  text,
    issue_date      date,
    currency        char(3),
    net_total       numeric(18, 2),
    vat_total       numeric(18, 2),
    gross_total     numeric(18, 2),
    version         integer NOT NULL DEFAULT 1,
    claimed_by      text,
    claimed_until   timestamptz,
    reviewed_by     text,
    reviewed_at     timestamptz,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT claim_is_pair CHECK ((claimed_by IS NULL) = (claimed_until IS NULL)),
    CONSTRAINT final_has_reviewer CHECK (status = 'needs_review' OR (reviewed_by IS NOT NULL AND reviewed_at IS NOT NULL)),
    -- An approved invoice is complete and its arithmetic holds. Even a buggy service cannot approve garbage.
    CONSTRAINT approved_is_consistent CHECK (
        status <> 'approved' OR (
            seller_tax_id IS NOT NULL AND invoice_number IS NOT NULL AND issue_date IS NOT NULL
            AND currency IS NOT NULL AND net_total IS NOT NULL AND vat_total IS NOT NULL
            AND gross_total IS NOT NULL AND gross_total = net_total + vat_total
        )
    )
);

-- Duplicate detection: one live invoice per (seller, number). Rejected ones free the slot for a corrected re-upload.
CREATE UNIQUE INDEX invoices_one_live_per_number
    ON invoices (seller_tax_id, invoice_number)
    WHERE status <> 'rejected' AND seller_tax_id IS NOT NULL AND invoice_number IS NOT NULL;

-- The review queue: least confident first. Partial, so it stays tiny however many invoices are approved.
CREATE INDEX invoices_review_queue ON invoices (min_confidence, created_at) WHERE status = 'needs_review';
CREATE INDEX invoices_created_at ON invoices (created_at DESC);

-- Finalised invoices are immutable: approved/rejected rows cannot be changed or deleted.
CREATE FUNCTION invoices_freeze() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'invoice % is frozen: finalised invoices cannot be deleted', OLD.id;
    END IF;
    IF OLD.status <> 'needs_review' THEN
        RAISE EXCEPTION 'invoice % is frozen: % invoices cannot be changed', OLD.id, OLD.status;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER invoices_freeze_trg BEFORE UPDATE OR DELETE ON invoices
    FOR EACH ROW EXECUTE FUNCTION invoices_freeze();

-- Append-only audit trail of what the machine produced and what each human changed.
CREATE TABLE invoice_events (
    id         bigserial PRIMARY KEY,
    invoice_id uuid NOT NULL REFERENCES invoices (id),
    kind       text NOT NULL CHECK (kind IN ('extracted', 'corrected', 'claimed', 'approved', 'rejected')),
    actor      text NOT NULL,
    detail     jsonb NOT NULL DEFAULT '{}',
    at         timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX invoice_events_invoice ON invoice_events (invoice_id, id);

CREATE FUNCTION invoice_events_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'invoice_events is append-only';
END $$;
CREATE TRIGGER invoice_events_no_change BEFORE UPDATE OR DELETE ON invoice_events
    FOR EACH ROW EXECUTE FUNCTION invoice_events_append_only();
