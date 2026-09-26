"""Unit tests for app/letters.py helpers beyond the SPEC §13 IDs (FR-19).

The reserved §13 test lives in tests/test_functional.py; SEC-09/SEC-11 live in
tests/test_security.py.
"""
import pytest

from app.letters import FINDING_TYPE_WORDS, format_rupees
from app.models import FINDING_TYPES


def test_fr19_format_rupees_indian_grouping_integer_only():
    """format_rupees uses integer arithmetic only (//, %) with Indian digit grouping. (FR-19)"""
    cases = {
        125_050: "Rs 1,250.50",
        12_505_000: "Rs 1,25,050.00",
        1_234_567_890: "Rs 1,23,45,678.90",
        5: "Rs 0.05",
        0: "Rs 0.00",
    }
    for paise, expected in cases.items():
        assert format_rupees(paise) == expected

    with pytest.raises(TypeError):
        format_rupees(125.5)
    with pytest.raises(TypeError):
        format_rupees(True)
    with pytest.raises(ValueError):
        format_rupees(-1)


def test_fr19_every_finding_type_has_plain_words():
    """Every models.FINDING_TYPES entry has a plain-English phrase for the letter. (FR-19)"""
    assert set(FINDING_TYPE_WORDS) == set(FINDING_TYPES)
