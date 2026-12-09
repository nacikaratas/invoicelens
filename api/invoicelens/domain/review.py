"""Confidence policy: when does a human have to look?

A field's *effective* confidence is the model's own score, capped when a deterministic rule implicates it. A model
that is 99% sure about a VKN that fails its checksum is wrong; the checksum wins.
"""

from __future__ import annotations

from dataclasses import dataclass

from invoicelens.domain.fields import REQUIRED_FIELDS, Fields
from invoicelens.domain.validation import Issue

REVIEW_THRESHOLD = 0.85
ERROR_CAP = 0.30
WARNING_CAP = 0.70


def effective_confidence(fields: Fields, issues: list[Issue]) -> dict[str, float]:
    result = {path: fv.confidence for path, fv in fields.items()}
    for issue in issues:
        cap = ERROR_CAP if issue.severity == "error" else WARNING_CAP
        for path in issue.paths:
            if path in result:
                result[path] = min(result[path], cap)
    return result


@dataclass(frozen=True)
class ReviewDecision:
    needs_review: bool
    min_confidence: float
    reasons: list[str]


def decide(fields: Fields, issues: list[Issue], threshold: float = REVIEW_THRESHOLD) -> ReviewDecision:
    eff = effective_confidence(fields, issues)
    reasons: list[str] = []
    errors = [i for i in issues if i.severity == "error"]
    if errors:
        reasons.append(f"{len(errors)} validation error(s)")
    uncertain = sorted(p for p, c in eff.items() if c < threshold)
    if uncertain:
        reasons.append(f"{len(uncertain)} field(s) below {threshold:.0%} confidence")
    required_missing = [p for p in REQUIRED_FIELDS if p not in fields]
    if required_missing:
        reasons.append("required fields missing")
    values = list(eff.values())
    # an empty extraction is the least trustworthy result possible
    min_conf = min(values) if values and not required_missing else 0.0
    return ReviewDecision(bool(reasons), round(min_conf, 3), reasons)
