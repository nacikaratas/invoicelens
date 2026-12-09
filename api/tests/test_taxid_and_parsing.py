from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from invoicelens.domain.parsing import parse_amount, parse_date
from invoicelens.domain.taxid import is_valid_tax_id, is_valid_tckn, is_valid_vkn, normalise_tax_id, vkn_check_digit


@pytest.mark.parametrize("vkn", ["1234567808", "4690123457", "3290456789", "9876543217"])
def test_valid_vkn(vkn: str) -> None:
    assert is_valid_vkn(vkn)


def test_every_single_digit_misread_is_detected() -> None:
    """The point of a checksum: any one wrong digit makes the VKN invalid."""
    good = "1234567808"
    for pos in range(10):
        for digit in "0123456789":
            if digit == good[pos]:
                continue
            assert not is_valid_vkn(good[:pos] + digit + good[pos + 1 :]), (pos, digit)


def test_vkn_rejects_wrong_shape() -> None:
    assert not is_valid_vkn("123456780")  # 9 digits
    assert not is_valid_vkn("12345678a8")
    assert not is_valid_vkn("")


def test_check_digit_roundtrip() -> None:
    for base in ("111111111", "999999999", "000000001", "123123123"):
        assert is_valid_vkn(base + str(vkn_check_digit(base)))


def test_tckn() -> None:
    assert is_valid_tckn("10000000146")
    assert not is_valid_tckn("10000000147")
    assert not is_valid_tckn("00000000000")  # cannot start with 0
    assert is_valid_tax_id("10000000146") and is_valid_tax_id("1234567808")
    assert not is_valid_tax_id("12345")


def test_normalise_tax_id() -> None:
    assert normalise_tax_id("VKN: 123 456 78-08") == "1234567808"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1.250,00", "1250.00"),
        ("1,250.00", "1250.00"),
        ("1250.5", "1250.5"),
        ("1 250,00 TL", "1250.00"),
        ("1.250", "1250"),  # Turkish thousands mark
        ("0.125", "0.125"),
        ("12,5", "12.5"),
        ("1.234.567,89", "1234567.89"),
        ("-45,10", "-45.10"),
        ("7", "7"),
    ],
)
def test_parse_amount(raw: str, expected: str) -> None:
    assert parse_amount(raw) == Decimal(expected)


@pytest.mark.parametrize("raw", ["", "abc", "TL", "-"])
def test_parse_amount_rejects_non_numbers(raw: str) -> None:
    assert parse_amount(raw) is None


def test_parse_date_formats() -> None:
    assert parse_date("2026-11-18") == date(2026, 11, 18)
    assert parse_date("18.11.2026") == date(2026, 11, 18)
    assert parse_date("18/11/2026") == date(2026, 11, 18)
    assert parse_date("2026-02-30") is None
    assert parse_date("yesterday") is None
