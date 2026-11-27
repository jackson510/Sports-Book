import math

import pytest

from analysis import odds_math as om


@pytest.mark.parametrize(
    "american, decimal",
    [(-110, 1.909090909), (+150, 2.5), (+100, 2.0), (-100, 2.0), (-200, 1.5), (+250, 3.5), (-150, 1.6666667)],
)
def test_american_to_decimal(american, decimal):
    assert om.american_to_decimal(american) == pytest.approx(decimal, rel=1e-6)


@pytest.mark.parametrize("decimal, american", [(2.5, 150), (1.5, -200), (2.0, 100), (1.909090909, -110), (3.5, 250)])
def test_decimal_to_american(decimal, american):
    assert om.decimal_to_american(decimal) == pytest.approx(american, rel=1e-6)


@pytest.mark.parametrize("american", [-99, 0, 50, 99])
def test_invalid_american_raises(american):
    with pytest.raises(ValueError):
        om.american_to_decimal(american)


@pytest.mark.parametrize(
    "american, prob",
    [(-110, 0.5238095), (+150, 0.4), (+100, 0.5), (-200, 0.6666667), (+300, 0.25), (-150, 0.6)],
)
def test_implied_probability(american, prob):
    assert om.implied_probability(american) == pytest.approx(prob, rel=1e-6)


def test_probability_to_american_roundtrip():
    assert om.probability_to_american(0.5) == pytest.approx(100)
    assert om.probability_to_american(0.6) == pytest.approx(-150)
    assert om.probability_to_american(0.25) == pytest.approx(300)


def test_overround_standard_juice():
    # -110/-110 carries a 4.76% overround
    assert om.overround([-110, -110]) == pytest.approx(0.047619, rel=1e-4)


def test_remove_vig_symmetric():
    assert om.remove_vig([-110, -110]) == pytest.approx([0.5, 0.5])


def test_remove_vig_asymmetric_multiplicative():
    # -150 -> 0.6, +130 -> 0.434783 ; total 1.034783
    fair = om.remove_vig([-150, +130])
    assert fair == pytest.approx([0.579832, 0.420168], rel=1e-5)
    assert sum(fair) == pytest.approx(1.0)


def test_remove_vig_additive_and_power_sum_to_one():
    for method in ("additive", "power"):
        fair = om.remove_vig([-300, +240], method=method)
        assert sum(fair) == pytest.approx(1.0, abs=1e-9)
        assert fair[0] > fair[1]


def test_remove_vig_power_shades_longshot():
    mult = om.remove_vig([-400, +300])
    power = om.remove_vig([-400, +300], method="power")
    # power method assigns less probability to the longshot than multiplicative
    assert power[1] < mult[1]


def test_remove_vig_three_way():
    fair = om.remove_vig([+150, +240, +200])
    assert sum(fair) == pytest.approx(1.0)


def test_remove_vig_needs_two_outcomes():
    with pytest.raises(ValueError):
        om.remove_vig([-110])


def test_expected_value_known_example():
    # +150 with a true 45% chance: 0.45*150 - 0.55*100 = 12.50
    assert om.expected_value(+150, 0.45) == pytest.approx(12.5)
    assert om.edge(+150, 0.45) == pytest.approx(0.125)


def test_expected_value_fair_bet_is_zero():
    assert om.expected_value(+100, 0.5) == pytest.approx(0.0)
    assert om.expected_value(-200, 2 / 3) == pytest.approx(0.0)


def test_expected_value_negative_with_vig():
    # -110 on a true coin flip loses 4.545 per $100
    assert om.expected_value(-110, 0.5) == pytest.approx(-4.5454545, rel=1e-6)


def test_expected_value_scales_with_stake():
    assert om.expected_value(+150, 0.45, stake=50) == pytest.approx(6.25)


def test_kelly_fraction():
    # +100 at 55%: f = (1*0.55 - 0.45)/1 = 0.10
    assert om.kelly_fraction(+100, 0.55) == pytest.approx(0.10)
    assert om.kelly_fraction(-110, 0.50) == 0.0


def test_arbitrage_detected():
    # +110 / +105 -> 1/2.1 + 1/2.05 = 0.963995 -> 3.735% profit
    res = om.arbitrage([+110, +105], bankroll=1000)
    assert res.is_arb
    assert res.total_implied == pytest.approx(0.963995, rel=1e-5)
    assert res.profit_pct == pytest.approx(0.037349, rel=1e-4)
    assert res.stakes == pytest.approx([493.976, 506.024], rel=1e-4)
    assert sum(res.stakes) == pytest.approx(1000)
    # every leg returns the same payout
    assert res.payouts[0] == pytest.approx(res.payouts[1])
    assert res.guaranteed_profit == pytest.approx(37.349, rel=1e-3)


def test_arbitrage_not_detected_with_standard_juice():
    res = om.arbitrage([-110, -110])
    assert not res.is_arb
    assert res.profit_pct < 0


def test_arbitrage_boundary_is_not_arb():
    res = om.arbitrage([+100, +100])
    assert not res.is_arb
    assert res.profit_pct == pytest.approx(0.0)


def test_arbitrage_three_way():
    res = om.arbitrage([+200, +300, +260], bankroll=100)
    expected_total = 1 / 3 + 1 / 4 + 1 / 3.6
    assert res.total_implied == pytest.approx(expected_total)
    assert res.is_arb
    assert math.isclose(sum(res.stakes), 100)


def test_formatters():
    assert om.format_american(150) == "+150"
    assert om.format_american(-110.4) == "-110"
    assert om.format_point(3.5) == "+3.5"
    assert om.format_point(-7) == "-7"
    assert om.format_point(0) == "PK"
    assert om.format_point(45.5, signed=False) == "45.5"
