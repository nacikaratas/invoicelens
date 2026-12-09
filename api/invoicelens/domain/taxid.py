"""Turkish tax identifiers: VKN (10 digits, legal entities) and TCKN (11 digits, individuals).

Both carry a checksum, so a single misread digit from OCR or a vision model is detected deterministically.
"""

from __future__ import annotations

import re

_VKN = re.compile(r"^\d{10}$")
_TCKN = re.compile(r"^[1-9]\d{10}$")


def vkn_check_digit(first_nine: str) -> int:
    total = 0
    for i, ch in enumerate(first_nine):
        shifted = (int(ch) + 9 - i) % 10
        weighted = (shifted * pow(2, 9 - i)) % 9
        if shifted != 0 and weighted == 0:
            weighted = 9
        total += weighted
    return (10 - total % 10) % 10


def is_valid_vkn(value: str) -> bool:
    return bool(_VKN.match(value)) and vkn_check_digit(value[:9]) == int(value[9])


def is_valid_tckn(value: str) -> bool:
    if not _TCKN.match(value):
        return False
    d = [int(c) for c in value]
    tenth = ((d[0] + d[2] + d[4] + d[6] + d[8]) * 7 - (d[1] + d[3] + d[5] + d[7])) % 10
    eleventh = sum(d[:10]) % 10
    return d[9] == tenth and d[10] == eleventh


def normalise_tax_id(raw: str) -> str:
    """Strip spaces, dashes and a leading country/label prefix, keeping digits only."""
    return re.sub(r"\D", "", raw)


def is_valid_tax_id(value: str) -> bool:
    return is_valid_vkn(value) if len(value) == 10 else is_valid_tckn(value) if len(value) == 11 else False
