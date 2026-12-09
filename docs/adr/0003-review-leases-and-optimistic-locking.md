# ADR 0003: Review leases with SKIP LOCKED, plus optimistic locking

Status: accepted

## Context
Several reviewers work one queue. Two problems: (1) two people must not review the same invoice, and (2) a person staring at an invoice for four minutes must not hold a database lock for four minutes.

## Decision
- **Assigning work:** `claim_next` runs one statement, `UPDATE ... WHERE id = (SELECT id ... ORDER BY min_confidence, created_at FOR UPDATE SKIP LOCKED LIMIT 1)`. It stamps `claimed_by` and `claimed_until` (a 5-minute lease). Concurrent claimers skip rows another transaction has locked instead of waiting, so they are never blocked and never get the same row.
- **Holding work:** the lease is data, not a lock. When it expires the invoice is claimable again; while it is live, other reviewers' edits are refused.
- **Writing:** every update is `WHERE id = $1 AND version = $2`. A stale writer gets zero rows and a `409`, so a reviewer who came back after a lease expired cannot silently overwrite someone else's corrections.

## Alternatives considered
- `SELECT ... FOR UPDATE` held for the whole review: ties up a connection and a lock per person; a closed browser tab leaks it until the connection times out.
- Advisory locks per invoice: same problem, plus invisible in the data model (no "who has it?" in the UI).
- No claiming, optimistic locking only: two reviewers would routinely do the same work and one would lose their edits.

## Consequences
- Throughput under contention is bounded by the index scan, not by lock waits (verified with 20 threads racing for 12 invoices).
- A lease can expire mid-review; the reviewer then gets a conflict instead of silent loss, and can reload.
- Claiming bumps `version`, so a client must use the version returned by the claim.
