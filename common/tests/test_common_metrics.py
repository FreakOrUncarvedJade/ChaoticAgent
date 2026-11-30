import pytest

from common.metrics import gini


def test_gini_empty_and_all_zero_are_zero():
    assert gini([]) == 0.0
    assert gini([0.0, 0.0, 0.0]) == 0.0


def test_gini_equal_distribution_is_zero():
    assert gini([5.0, 5.0, 5.0]) == 0.0


def test_gini_concentrated_distribution():
    assert gini([0.0, 0.0, 0.0, 10.0]) == 0.75
    assert gini([1.0, 2.0, 3.0, 4.0]) == 0.25


def test_gini_rejects_negative_values():
    with pytest.raises(ValueError):
        gini([1.0, -1.0])