# Database design

PostgreSQL 16. Versioned plain-SQL migrations (`db/migrations/NNNN_*.sql`, applied once each by a 25-line runner that takes an advisory lock so concurrent starters cannot race). No ORM: the schema carries the business rules, so they hold no matter which code path writes.

## ER diagram

```mermaid
erDiagram
    documents ||--o| invoices : "1 file = 1 invoice"
    invoices ||--o{ invoice_events : "audit trail"
    vendors ||--o{ invoices : "looked up by seller_tax_id (not an FK)"

    documents {
        uuid id PK
        char64 sha256 UK "idempotent re-upload"
        text mime_type "CHECK pdf/png/jpeg/xml"
        bytea content
    }
    invoices {
        uuid id PK
        uuid document_id FK,UK
        text status "needs_review | approved | rejected"
        jsonb fields "path -> value, confidence, source, bbox"
        jsonb issues "validation findings"
        numeric min_confidence "0..1, drives queue order"
        text seller_tax_id "typed copy of the header"
        text invoice_number
        numeric net_total "NUMERIC(18,2)"
        numeric vat_total
        numeric gross_total
        int version "optimistic lock"
        text claimed_by "review lease"
        timestamptz claimed_until
    }
    invoice_events {
        bigint id PK
        uuid invoice_id FK
        text kind "extracted | corrected | claimed | approved | rejected"
        text actor
        jsonb detail "who changed which field from what to what"
    }
    vendors {
        text tax_id PK
        text name
    }
```

## Rules enforced by the database

| Rule | Mechanism | Why it lives in the DB |
|---|---|---|
| An approved invoice is complete and `gross = net + vat` | `CHECK approved_is_consistent` | Even a buggy service or a manual `UPDATE` cannot approve garbage |
| One live invoice per (seller, number) | `UNIQUE INDEX ... WHERE status <> 'rejected'` (partial) | Duplicate detection is race-free; rejecting frees the slot for a corrected re-upload |
| Finalised invoices never change | `BEFORE UPDATE OR DELETE` trigger `invoices_freeze` | An approved invoice is a financial record |
| Audit trail is append-only | trigger `invoice_events_no_change` | The trail of what the machine produced and what each human changed cannot be rewritten |
| A claim has an owner *and* an expiry | `CHECK claim_is_pair` | No half-claimed rows |
| Final rows name a reviewer | `CHECK final_has_reviewer` | Every decision is attributable |
| Money is exact | `NUMERIC(18,2)`, never `float` | Cents must add up |
| Same bytes, same result | `UNIQUE (sha256)` on `documents` | Re-uploading a file returns the existing invoice |

Drafts (`needs_review`) may be inconsistent on purpose: that is exactly what the review queue exists to fix.

## Indexes and why

| Index | Definition | Reason |
|---|---|---|
| `invoices_review_queue` | `(min_confidence, created_at) WHERE status = 'needs_review'` | The reviewer's queue: least confident first. Partial, so it stays tiny however many invoices are approved |
| `invoices_one_live_per_number` | unique `(seller_tax_id, invoice_number) WHERE status <> 'rejected' AND ... IS NOT NULL` | Duplicate detection and its lookup in one index |
| `invoices_created_at` | `(created_at DESC)` | Listing approved/rejected history |
| `invoice_events_invoice` | `(invoice_id, id)` | Reading one invoice's trail in order |
| `vendors` primary key | `tax_id` | The vendor check is a key lookup followed by `similarity()` on that single row |

A GIN trigram index on `vendors.name` was tried and **removed**: the check is by tax id, so it would never be used. (Measured on 50 000 synthetic vendors it was also useless as a name search because the names share most trigrams: the bitmap scan returned every row and took ~210 ms, no better than the sequential scan.) Unused indexes only cost writes.

## `EXPLAIN (ANALYZE, BUFFERS)` on 200 000 invoices (1 000 awaiting review)

Full output: [explain-queries.txt](explain-queries.txt).

**Review queue** `WHERE status = 'needs_review' ORDER BY min_confidence, created_at LIMIT 10`

```
 Limit (actual rows=10 loops=1)
   Buffers: shared hit=12
   ->  Index Scan using invoices_review_queue on invoices (actual rows=10 loops=1)
 Execution Time: 0.147 ms
```

Without the partial index the same query becomes a parallel sequential scan plus a top-N sort touching 4 636 buffers (**18.7 ms**, ~130x slower), and the cost grows with the number of *approved* invoices.

| | `invoices_review_queue` (partial) | `invoices_one_live_per_number` | `invoices_pkey` |
|---|---|---|---|
| size | **56 kB** | 14 MB | 8.5 MB |

The queue index is 56 kB against 8.5 MB for the primary key over the same table, because it only contains the 1 000 rows that still need a human.

**Claiming work** uses `FOR UPDATE SKIP LOCKED` over that same index (`LockRows` over `Index Scan`, 0.114 ms). Twenty reviewers racing for twelve invoices each get a different one and nobody waits for a lock (`test_claims_are_exclusive_under_concurrency`).

**Duplicate lookup** is a 4-buffer index scan on the unique partial index (0.116 ms), and **vendor lookup** a primary-key scan (0.33 ms on 50 000 vendors).

## Concurrency model

- **Reviewing** uses a short *lease* (`claimed_by`, `claimed_until`, default 5 minutes) instead of holding a row lock while a human thinks. `claim_next` leases the least-confident unclaimed invoice with `SKIP LOCKED`; an expired lease is claimable again. Someone else's active lease blocks edits, the holder may edit.
- **Writes** use optimistic locking: `UPDATE ... WHERE id = $1 AND version = $2`. Eight concurrent editors of the same version: exactly one wins, seven get `409 version_conflict` (`test_optimistic_lock_allows_exactly_one_concurrent_writer`).
- Ingest is one transaction (document, invoice, audit event); a duplicate invoice rolls back the document row too.
