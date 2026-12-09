# ADR 0002: A flat map of field paths with provenance

Status: accepted

## Context
Four producers write invoice data (UBL parser, rule-based PDF text, vision model, a human correcting) and four consumers read it (validation, the review UI, corrections, the audit trail). A nested `Invoice` object per producer means four mappers and a diff algorithm for audit.

## Decision
The extraction result is `dict[path, FieldValue]` with paths such as `seller.tax_id` and `lines.2.total`. A `FieldValue` carries `value` (always text, exactly what was read), `confidence`, `source` (`ubl | text | vision | human`), the evidence text, and an optional bounding box. A typed `Invoice` is *derived* by `build_invoice`, which reports what it cannot parse instead of guessing.

The same shape is stored as `jsonb`, with the header also copied into typed columns for indexing and for the approval `CHECK`.

## Consequences
- A correction is `PATCH {path: new_value}`; the audit event is `{path: {old, new}}`. No schema-specific diffing.
- The LLM prompt asks for the same paths, so its JSON parses straight into the model after sanitising (unknown paths dropped, confidence clamped, impossible boxes ignored).
- Values stay strings until validation, so "1.250,00" vs "1,250.00" is a parsing concern in one place (`parse_amount`), not scattered.
- Lines are addressed by index, so deleting a middle line would renumber. Acceptable: corrections edit values, and a human "removing" a line clears its fields.
- The typed header columns can in principle disagree with the jsonb; the service always writes both from the same `build_invoice` call.
