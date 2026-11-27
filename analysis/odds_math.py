"""Pure odds math: conversions, implied probability, vig removal, EV, arbitrage.

All functions are side-effect free so they are easy to unit test.
American odds are ints/floats like -110 or +150.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence


def american_to_decimal(american: float) -> float:
    """-110 -> 1.9091, +150 -> 2.5, +100/-100 -> 2.0."""
    if american is None:
        raise ValueError("american odds cannot be None")
    a = float(american)
    if -100 < a < 100:
        raise ValueError(f"invalid American odds: {american!r} (must be <= -100 or >= +100)")
    if a > 0:
        return 1.0 + a / 100.0
    return 1.0 + 100.0 / abs(a)


def decimal_to_american(decimal: float) -> float:
    """2.5 -> +150, 1.9091 -> -110. Returned as float (round it for display)."""
    d = float(decimal)
    if d <= 1.0:
        raise ValueError(f"invalid decimal odds: {decimal!r} (must be > 1.0)")
    if d >= 2.0:
        return (d - 1.0) * 100.0
    return -100.0 / (d - 1.0)


def implied_probability(american: float) -> float:
    """Raw implied probability including the vig. -110 -> 0.5238."""
    return 1.0 / american_to_decimal(american)


def probability_to_american(prob: float) -> float:
    """Fair American odds for a probability. 0.5 -> +100, 0.6 -> -150."""
    if not 0.0 < prob < 1.0:
        raise ValueError(f"probability must be in (0, 1): {prob!r}")
    return decimal_to_american(1.0 / prob)


def overround(americans: Sequence[float]) -> float:
    """Sum of implied probabilities minus 1 (the book's margin). -110/-110 -> 0.0476."""
    return sum(implied_probability(a) for a in americans) - 1.0


def remove_vig(americans: Sequence[float], method: str = "multiplicative") -> list[float]:
    """No-vig (fair) probabilities for a full set of mutually exclusive outcomes.

    multiplicative: p_i / sum(p)  (standard proportional normalisation)
    additive:       p_i - (sum(p) - 1) / n
    power:          find k such that sum(p_i ** k) == 1 (shades favourite/longshot bias)
    """
    if len(americans) < 2:
        raise ValueError("need at least two outcomes to remove vig")
    probs = [implied_probability(a) for a in americans]
    total = sum(probs)
    if method == "multiplicative":
        return [p / total for p in probs]
    if method == "additive":
        n = len(probs)
        return [p - (total - 1.0) / n for p in probs]
    if method == "power":
        lo, hi = 0.5, 3.0
        for _ in range(100):
            k = (lo + hi) / 2
            s = sum(p**k for p in probs)
            if s > 1.0:
                lo = k
            else:
                hi = k
        k = (lo + hi) / 2
        fair = [p**k for p in probs]
        s = sum(fair)
        return [p / s for p in fair]
    raise ValueError(f"unknown vig removal method: {method}")


def edge(american: float, fair_prob: float) -> float:
    """Expected return per unit staked: fair_prob * decimal - 1. 0.05 == 5% edge."""
    return fair_prob * american_to_decimal(american) - 1.0


def expected_value(american: float, fair_prob: float, stake: float = 100.0) -> float:
    """Expected profit for `stake` given the true win probability.

    EV = p * profit_if_win - (1 - p) * stake.  (+150, p=0.45, $100) -> $12.50
    """
    profit_if_win = (american_to_decimal(american) - 1.0) * stake
    return fair_prob * profit_if_win - (1.0 - fair_prob) * stake


def kelly_fraction(american: float, fair_prob: float) -> float:
    """Full-Kelly fraction of bankroll (0 if no edge)."""
    b = american_to_decimal(american) - 1.0
    f = (b * fair_prob - (1.0 - fair_prob)) / b
    return max(0.0, f)


@dataclass(frozen=True)
class ArbResult:
    is_arb: bool
    total_implied: float          # sum of 1/decimal over all legs
    profit_pct: float             # guaranteed return on total stake (0.0373 == 3.73%)
    stakes: list[float]           # stake per leg for the given bankroll
    payouts: list[float]          # gross return per leg if that leg wins
    guaranteed_profit: float      # min payout - bankroll


def arbitrage(americans: Sequence[float], bankroll: float = 100.0) -> ArbResult:
    """Check whether a set of prices covering every outcome is an arbitrage.

    Stakes are split proportionally to implied probability so every outcome
    returns the same gross payout: stake_i = bankroll * (1/d_i) / sum(1/d).
    """
    if len(americans) < 2:
        raise ValueError("need at least two legs for arbitrage")
    decimals = [american_to_decimal(a) for a in americans]
    inv = [1.0 / d for d in decimals]
    total = sum(inv)
    stakes = [bankroll * x / total for x in inv]
    payouts = [s * d for s, d in zip(stakes, decimals)]
    profit_pct = 1.0 / total - 1.0
    return ArbResult(
        is_arb=total < 1.0,
        total_implied=total,
        profit_pct=profit_pct,
        stakes=stakes,
        payouts=payouts,
        guaranteed_profit=min(payouts) - bankroll,
    )


def format_american(american: float | None) -> str:
    if american is None:
        return ""
    a = round(float(american))
    return f"+{a}" if a > 0 else str(a)


def format_point(point: float | None, signed: bool = True) -> str:
    if point is None:
        return ""
    p = float(point)
    txt = f"{p:g}"
    if signed and p > 0:
        txt = "+" + txt
    if signed and p == 0:
        txt = "PK"
    return txt
