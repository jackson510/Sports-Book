from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from analysis.fair import fair_probabilities, prepare
from analysis.movement import line_movement
from analysis.timing import entry_signal, entry_signals, position_status, timing_defaults
from core.config import DEFAULTS
from tests.test_analysis import AWAY, HOME, NOW, frame, ml, spread

T = timing_defaults(DEFAULTS)


@pytest.mark.parametrize("edge, p6, sharp, hours, expected", [
    (4.0, 1.0, 0.0, 48, "BUY NOW"),     # value + price rising
    (4.0, 0.0, 0.8, 48, "BUY NOW"),     # value + sharp book moving toward it
    (4.0, 0.0, 0.0, 3, "BUY NOW"),      # value + kickoff close
    (4.0, 0.0, 0.0, 48, "BUY"),         # value, steady price
    (4.0, -1.0, 0.0, 48, "BUY"),        # value, falling price: still buy (waiting risks the edge)
    (-1.0, -1.0, 0.0, 48, "WATCH"),     # near fair and getting cheaper
    (-1.0, -1.0, 0.0, 3, "AVOID"),      # ...but no time left
    (1.0, 0.0, 0.0, 48, "AVOID"),       # under the edge threshold
    (-4.0, -1.0, 0.0, 48, "AVOID"),     # far above fair value
])
def test_entry_signal_rules(edge, p6, sharp, hours, expected):
    assert entry_signal(edge, p6, sharp, hours, T)[0] == expected


def hist_moving_toward_away():
    # Pinnacle and books move the away dog from +130 to +110 (getting more expensive)
    old = NOW - timedelta(hours=8)
    return frame(ml("pinnacle", -150, +130, pulled=old), ml("a", -155, +135, pulled=old),
                 ml("pinnacle", -130, +110, pulled=NOW), ml("a", -140, +125, pulled=NOW),
                 ml("b", -135, +115, pulled=NOW))


def test_entry_signals_end_to_end():
    hist = hist_moving_toward_away()
    latest = hist[hist["pulled_at"] == pd.Timestamp(NOW)]
    fair = fair_probabilities(latest, "pinnacle", 3)
    mv = line_movement(hist, NOW, DEFAULTS["analysis"]["movement"])
    sig = entry_signals(latest, fair, mv, DEFAULTS, NOW, books=["a", "b"]).set_index("outcome")
    away = sig.loc[AWAY]
    assert away["book"] == "a" and away["price"] == 125 and away["edge_pct"] > 2
    assert away["pressure_6h"] > 0.5 and away["signal"] == "BUY NOW"
    assert sig.loc[HOME]["signal"] == "AVOID"
    assert "pinnacle" not in set(sig["book"])


def test_position_value_hedge_and_signals():
    # you hold Away +150 for $100; market now Away ~+110 (fair ~46.5%), Home best -105 at book b
    latest = prepare(frame(ml("pinnacle", -120, +112), ml("a", -125, +110), ml("b", -105, +100)))
    fair = fair_probabilities(latest, "pinnacle", 3)
    pos = {"game_id": "g1", "market": "h2h", "outcome": AWAY, "point": None, "price": 150, "stake": 100}
    st = position_status(pos, latest, fair, pd.DataFrame(), DEFAULTS, NOW, books=["a", "b"])
    assert st["payout"] == 250.0
    assert st["clv_pct"] > 10 and st["ev_now"] > 10
    # hedge Home at -105 (1.952): stake 250/1.952 = 128.05 -> locked 250 - 100 - 128.05 = 21.95
    assert st["hedge_book"] == "b" and st["hedge_stake"] == pytest.approx(128.05, abs=0.01)
    assert st["locked_profit"] == pytest.approx(21.95, abs=0.01)
    assert st["signal"] == "HOLD"                    # line not reversing, kickoff far away
    late = position_status(pos, latest, fair, pd.DataFrame(), DEFAULTS, NOW + timedelta(hours=29.5), books=["a", "b"])
    assert late["signal"] == "CASH OUT"              # within an hour of kickoff, lock it


def test_position_underwater_and_spread_fallback():
    latest = prepare(frame(spread("pinnacle", -3.0), spread("a", -3.0), spread("b", -3.0)))
    fair = fair_probabilities(latest, "pinnacle", 3)
    # holding Home -4 at -110: worse number than market -3 -> underwater, fair estimated from nearest line
    pos = {"game_id": "g1", "market": "spreads", "outcome": HOME, "point": -4.0, "price": -110, "stake": 110}
    st = position_status(pos, latest, fair, pd.DataFrame(), DEFAULTS, NOW, books=["a", "b"])
    assert st["fair_exact"] is False and st["fair_pct"] < 50
    assert st["signal"] == "HOLD (UNDERWATER)"
    # only Away +3 is offered, which doesn't cover Home -4 (a 4-point win would lose the hedge), so no hedge
    assert "locked_profit" not in st


def test_position_for_started_game():
    latest = prepare(frame(ml("a", -110, -110)))
    st = position_status({"game_id": "gone", "market": "h2h", "outcome": HOME, "point": None, "price": 100,
                          "stake": 10}, latest, pd.DataFrame(columns=["game_id"]), pd.DataFrame(), DEFAULTS, NOW)
    assert st["signal"] == "SETTLING"
