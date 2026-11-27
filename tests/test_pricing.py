import pytest

from redtogreen.pricing import Pricing

P = Pricing({"m": {"in": 3.0, "out": 15.0}})


def test_cost_math():
    assert P.cost("m", 1_000_000, 100_000) == 4.5
    assert P.cost("m", 1, 1) == 0.000018


def test_replay_free():
    assert P.cost("replay", 10**6, 10**6) == 0.0


def test_unknown_model():
    with pytest.raises(ValueError):
        P.cost("nope", 1, 1)
