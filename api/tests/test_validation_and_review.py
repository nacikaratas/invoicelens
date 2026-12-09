from __future__ import annotations

from invoicelens.domain.fields import Fields
from invoicelens.domain.review import ERROR_CAP, WARNING_CAP, decide, effective_confidence
from invoicelens.domain.validation import Issue, validate
from tests.helpers import TODAY, fv, good_fields


def codes(fields: Fields) -> set[str]:
    return {i.code for i in validate(fields, TODAY)}


def test_consistent_invoice_has_no_issues() -> None:
    assert validate(good_fields(), TODAY) == []


def test_misread_vkn_is_an_error_on_that_field() -> None:
    issues = validate(good_fields(**{"seller.tax_id": "1234567806"}), TODAY)
    assert [(i.code, i.paths) for i in issues] == [("invalid_tax_id", ("seller.tax_id",))]


def test_missing_required_fields() -> None:
    fields = good_fields()
    del fields["invoice_number"]
    del fields["gross_total"]
    issues = [i for i in validate(fields, TODAY) if i.code == "missing_required"]
    assert {i.paths[0] for i in issues} == {"invoice_number", "gross_total"}


def test_blank_required_value_counts_as_missing() -> None:
    fields = good_fields()
    fields["invoice_number"] = fv("   ")
    assert "missing_required" in codes(fields)


def test_unparsable_amount_and_date() -> None:
    issues = validate(good_fields(net_total="three thousand", issue_date="soon"), TODAY)
    assert {(i.code, i.paths[0]) for i in issues if i.code == "unparsable"} == {
        ("unparsable", "net_total"),
        ("unparsable", "issue_date"),
    }


def test_future_date_and_bad_currency() -> None:
    assert codes(good_fields(issue_date="2027-01-01")) == {"future_date"}
    assert "invalid_currency" in codes(good_fields(currency="LIRA"))


def test_line_arithmetic() -> None:
    issues = validate(good_fields(**{"lines.0.total": "1300.00"}), TODAY)
    mismatch = next(i for i in issues if i.code == "line_total_mismatch")
    assert set(mismatch.paths) == {"lines.0.quantity", "lines.0.unit_price", "lines.0.total"}
    assert "net_total_mismatch" in {i.code for i in issues}  # the sum of lines no longer matches the net total either


def test_rounding_within_two_cents_is_tolerated() -> None:
    assert (
        validate(good_fields(**{"lines.0.total": "1250.01", "net_total": "3050.01", "gross_total": "3660.01"}), TODAY)
        == []
    )


def test_vat_total_checked_against_line_rates() -> None:
    issues = validate(good_fields(vat_total="500.00", gross_total="3550.00"), TODAY)
    assert {i.code for i in issues} == {"vat_total_mismatch"}


def test_mixed_vat_rates() -> None:
    fields = good_fields(**{"lines.1.vat_rate": "10", "vat_total": "430.00", "gross_total": "3480.00"})
    assert validate(fields, TODAY) == []  # 250.00 + 180.00


def test_gross_must_equal_net_plus_vat() -> None:
    issues = validate(good_fields(gross_total="3700.00"), TODAY)
    assert [i.code for i in issues] == ["gross_total_mismatch"]
    assert set(issues[0].paths) == {"net_total", "vat_total", "gross_total"}


def test_unknown_vat_rate_is_only_a_warning() -> None:
    issues = validate(good_fields(**{"lines.0.vat_rate": "17"}), TODAY)
    assert any(i.code == "unknown_vat_rate" and i.severity == "warning" for i in issues)


def test_no_lines() -> None:
    fields = {p: v for p, v in good_fields().items() if not p.startswith("lines.")}
    assert "no_lines" in codes(fields)


def test_validation_never_raises_on_garbage() -> None:
    fields = {"net_total": fv("%%%"), "lines.0.quantity": fv("x"), "lines.0.total": fv("1"), "seller.tax_id": fv("abc")}
    assert validate(fields, TODAY)  # reports, does not crash


# ---- confidence policy ---------------------------------------------------------------------------------------


def test_clean_confident_invoice_needs_no_review() -> None:
    decision = decide(good_fields(), [])
    assert not decision.needs_review and decision.min_confidence == 0.97


def test_low_confidence_field_triggers_review() -> None:
    fields = good_fields()
    fields["gross_total"] = fv("3660.00", 0.55)
    decision = decide(fields, validate(fields, TODAY))
    assert decision.needs_review and decision.min_confidence == 0.55
    assert any("below 85%" in r for r in decision.reasons)


def test_checksum_overrules_a_confident_model() -> None:
    """The model is 99% sure of a VKN that fails its checksum: the effective confidence is capped."""
    fields = good_fields()
    fields["seller.tax_id"] = fv("1234567806", 0.99)
    issues = validate(fields, TODAY)
    assert effective_confidence(fields, issues)["seller.tax_id"] == ERROR_CAP
    assert decide(fields, issues).needs_review


def test_warning_caps_less_than_error() -> None:
    fields = good_fields()
    eff = effective_confidence(fields, [Issue("x", "warning", ("seller.name",), "m")])
    assert eff["seller.name"] == WARNING_CAP < fields["seller.name"].confidence


def test_empty_extraction_is_zero_confidence() -> None:
    decision = decide({}, validate({}, TODAY))
    assert decision.needs_review and decision.min_confidence == 0.0
