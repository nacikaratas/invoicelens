# ADR 0001: Deterministic validation overrules model confidence

Status: accepted

## Context
Extraction models report a confidence per field, but that number is the model's opinion of itself. On a poor photo a vision model can read `1234567808` as `1234567806` and still report 0.95: the digits "look" plausible to it. Routing on self-reported confidence alone would auto-approve exactly the mistakes that matter (a wrong tax id, a wrong total).

Invoices, however, carry redundancy a computer can check exactly: the VKN/TCKN checksum, `qty x unit price = line total`, `sum(lines) = net`, `net + VAT = gross`, VAT recomputed from line rates.

## Decision
Every extraction, from any source, is validated by pure domain rules. A rule that fails names the fields it implicates, and those fields' **effective confidence** is capped (0.30 for an error, 0.70 for a warning). The review decision uses the effective confidence:

- any error, or any field below 0.85, or a missing required field, sends the invoice to a human;
- otherwise it is approved straight-through (configurable with `AUTO_APPROVE`).

The model's raw confidence is kept and shown next to the effective one, so a reviewer can see "model said 99%, checksum says no".

## Consequences
- A confidently wrong tax id never auto-approves. The unit test `test_every_single_digit_misread_is_detected` shows any single wrong digit is caught.
- Rules are plain functions with no I/O: exhaustively unit-testable, identical for UBL, PDF and photo.
- The arithmetic rules implicate several fields at once (a mismatching gross total flags net, VAT and gross), so the UI cannot say *which* number is wrong, only that the set is inconsistent. That is the honest answer; the human decides.
- Tolerance is 0.02 per rounding step, because invoices round per line and per rate group.
- Validation cannot prove a value is *right*, only that it is not provably wrong. A consistent but misread invoice (all totals scaled together) would pass; the confidence threshold and the vendor check are the remaining defences.
