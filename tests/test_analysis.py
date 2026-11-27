from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from analysis.arbitrage import find_arbitrage
from analysis.best_lines import best_flags, best_lines, point_score
from analysis.conferences import conference_for
from analysis.ev import find_ev
from analysis.fair import fair_probabilities
from analysis.movement import crossed_key_numbers, line_movement
from analysis.outliers import find_outliers
from analysis.report import opportunities, run_analysis
from core.config import DEFAULTS

NOW = datetime(2026, 11, 27, 12, tzinfo=timezone.utc)
KICK = NOW + timedelta(hours=30)
HOME, AWAY = "Green Bay Packers", "Detroit Lions"


def rows(book, market, pairs, pulled=NOW, title=None, gid="g1", sport="americanfootball_nfl", updated=None):
    return [{"pulled_at": pd.Timestamp(pulled), "game_id": gid, "sport": sport, "home_team": HOME,
             "away_team": AWAY, "commence_time": pd.Timestamp(KICK), "book": book, "book_title": title or book,
             "market": market, "outcome": o, "price": p, "point": pt,
             "book_last_update": pd.Timestamp(updated or pulled)} for o, p, pt in pairs]


def spread(book, home_pt, home_px=-110, away_px=-110, **kw):
    return rows(book, "spreads", [(HOME, home_px, home_pt), (AWAY, away_px, -home_pt)], **kw)


def total(book, pt, over=-110, under=-110, under_pt=None, **kw):
    return rows(book, "totals", [("Over", over, pt), ("Under", under, under_pt if under_pt is not None else pt)], **kw)


def ml(book, home_px, away_px, **kw):
    return rows(book, "h2h", [(HOME, home_px, None), (AWAY, away_px, None)], **kw)


def frame(*parts):
    df = pd.DataFrame([r for p in parts for r in p])
    df["point"] = df["point"].astype(float)
    return df


# ---------- best line ----------

def test_point_score_rules():
    assert point_score("spreads", AWAY, 3.5) > point_score("spreads", AWAY, 3.0)
    assert point_score("spreads", HOME, -3.0) > point_score("spreads", HOME, -3.5)
    assert point_score("totals", "Over", 44.5) > point_score("totals", "Over", 45.0)
    assert point_score("totals", "Under", 45.0) > point_score("totals", "Under", 44.5)


def test_best_line_prefers_number_over_price():
    df = frame(spread("a", -3.0, away_px=-105), spread("b", -3.5, away_px=-120), spread("c", -3.0, home_px=-115, away_px=-110))
    best = best_lines(df).set_index(["market", "outcome"])
    away = best.loc[("spreads", AWAY)]
    assert away["best_point"] == 3.5 and away["best_books"] == "b"   # +3.5 -120 beats +3 -105
    home = best.loc[("spreads", HOME)]
    assert home["best_point"] == -3.0 and home["best_books"] == "a"   # -3 at the better price
    assert away["point_vs_avg"] == pytest.approx(3.5 - (3.0 + 3.5 + 3.0) / 3, abs=0.01)


def test_best_line_moneyline_and_ties():
    df = frame(ml("a", -150, 130), ml("b", -140, 125), ml("c", -140, 120))
    best = best_lines(df).set_index("outcome")
    assert best.loc[HOME, "best_price"] == -140 and best.loc[HOME, "best_books"] == "b, c"
    assert best.loc[AWAY, "best_price"] == 130
    assert best.loc[AWAY, "payout_vs_avg_pct"] > 0


def test_best_flags_marks_best_cells():
    df = frame(total("a", 45.0, over=-105), total("b", 44.5, over=-115), total("c", 45.0, under=+100))
    flags = best_flags(df)
    marked = df[flags][["book", "outcome"]].values.tolist()
    assert ["b", "Over"] in marked and ["c", "Under"] in marked and len(marked) == 2


# ---------- fair odds ----------

def test_fair_uses_pinnacle_when_available():
    df = frame(ml("pinnacle", -150, +130), ml("a", -160, +140), ml("b", -150, +125), ml("c", -155, +130))
    fair = fair_probabilities(df, "pinnacle", min_books=3).set_index("outcome")
    assert fair.loc[HOME, "fair_source"] == "pinnacle"
    assert fair.loc[HOME, "fair_prob"] == pytest.approx(0.579832, rel=1e-5)


def test_fair_falls_back_to_consensus_and_respects_min_books():
    df = frame(ml("a", -110, -110), ml("b", -120, +100), ml("c", -105, -115))
    fair = fair_probabilities(df, "pinnacle", min_books=3).set_index("outcome")
    assert (fair["fair_source"] == "consensus").all()
    assert fair.loc[HOME, "n_books"] == 3
    assert fair_probabilities(df, "pinnacle", min_books=4).empty


def test_fair_spread_only_at_matching_line():
    # pinnacle at -3, a book at -3.5: the -3.5 line has no pinnacle price -> consensus needed
    df = frame(spread("pinnacle", -3.0), spread("a", -3.5))
    fair = fair_probabilities(df, "pinnacle", min_books=3)
    assert set(fair["line"]) == {-3.0, 3.0}


# ---------- +EV ----------

def test_ev_flags_price_above_fair():
    # Pinnacle -110/-110 => fair 50%. Book at +110 has edge 0.5*2.1-1 = 5%
    df = frame(spread("pinnacle", -3.0, -110, -110), spread("a", -3.0, -120, +110), spread("b", -3.0))
    fair = fair_probabilities(df, "pinnacle", 3)
    ev = find_ev(df, fair, min_edge_pct=2.0)
    assert len(ev) == 1
    r = ev.iloc[0]
    assert r["book"] == "a" and r["outcome"] == AWAY
    assert r["edge_pct"] == pytest.approx(5.0) and r["ev_per_100"] == pytest.approx(5.0)
    assert find_ev(df, fair, min_edge_pct=6.0).empty


def test_ev_skips_sharp_book_and_excluded_books():
    df = frame(ml("pinnacle", +100, -120), ml("a", +115, -130))
    fair = fair_probabilities(df, "pinnacle", 3)
    ev = find_ev(df, fair, min_edge_pct=0.5)
    assert "pinnacle" not in ev["book"].tolist() and "a" in ev["book"].tolist()
    assert find_ev(df, fair, min_edge_pct=0.5, exclude_books=["a"]).empty


# ---------- arbitrage ----------

def test_moneyline_arbitrage_across_books():
    df = frame(ml("a", +110, -130), ml("b", -125, +105))
    arbs = find_arbitrage(df, bankroll=1000)
    assert len(arbs) == 1
    a = arbs.iloc[0]
    assert a["profit_pct"] == pytest.approx(3.735, abs=0.001)
    assert {lg["book"] for lg in a["legs"]} == {"a", "b"}
    assert sum(lg["stake"] for lg in a["legs"]) == pytest.approx(1000, abs=0.02)


def test_no_arbitrage_same_book_or_normal_juice():
    assert find_arbitrage(frame(ml("a", -110, -110), ml("b", -105, -115))).empty


def test_spread_arbitrage_requires_covering_numbers():
    # home -3 +105 at a, away +3.5 +100 at b: covers every score (middle on 3)
    df = frame(spread("a", -3.0, +105, -125), spread("b", -3.5, -120, +100))
    arbs = find_arbitrage(df)
    assert len(arbs) == 1 and bool(arbs.iloc[0]["is_middle"])
    # home -3.5 at a and away +3 at b leaves a hole on 3 -> not an arb even with big prices
    df2 = frame(spread("a", -3.5, +110, -130), spread("b", -3.0, -130, +105))
    assert find_arbitrage(df2).empty


def test_total_arbitrage_over_lower_than_under():
    df = frame(total("a", 44.5, over=+102, under=-125), total("b", 45.5, over=-125, under=+102))
    arbs = find_arbitrage(df)
    assert len(arbs) == 1 and arbs.iloc[0]["market"] == "totals" and bool(arbs.iloc[0]["is_middle"])
    df2 = frame(total("a", 45.5, over=+102, under=-125), total("b", 44.5, over=-125, under=+102))
    assert find_arbitrage(df2).empty


# ---------- movement ----------

@pytest.mark.parametrize("old, new, keys, expected", [
    (-2.5, -3.5, [3, 7], [3]),
    (-3.0, -3.5, [3, 7], [3]),
    (-3.5, -4.0, [3, 7], []),
    (-6.5, -7.5, [3, 7], [7]),
    (-2.5, -7.5, [3, 7], [3, 7]),
    (2.5, -3.5, [3, 7], [3]),
    (-2.5, -3.5, [], []),
])
def test_crossed_key_numbers(old, new, keys, expected):
    assert crossed_key_numbers(old, new, keys) == expected


def test_line_movement_windows_and_flags():
    hist = frame(
        spread("a", -2.5, pulled=NOW - timedelta(hours=30)),
        spread("a", -3.0, pulled=NOW - timedelta(hours=6)),
        spread("a", -4.0, pulled=NOW - timedelta(minutes=30)),
        spread("a", -4.0, pulled=NOW),
    )
    mv = line_movement(hist, NOW, DEFAULTS["analysis"]["movement"], include_consensus=False)
    home = mv[mv["outcome"] == HOME].iloc[0]
    assert home["open_point"] == -2.5 and home["cur_point"] == -4.0
    assert home["chg_open_pts"] == -1.5
    # 1h window compares with the last snapshot at/before now-1h (the -3.0 from 6h ago)
    assert home["chg_1h_pts"] == -1.0
    assert home["chg_6h_pts"] == -1.0
    assert home["chg_24h_pts"] == -1.5
    assert "spread moved 1.5" in home["flags"] and "crossed key number 3" in home["flags"]


def test_line_movement_missing_window_is_nan():
    hist = frame(spread("a", -3.0, pulled=NOW - timedelta(hours=2)), spread("a", -3.5, pulled=NOW))
    mv = line_movement(hist, NOW, DEFAULTS["analysis"]["movement"])
    row = mv[(mv["book"] == "a") & (mv["outcome"] == HOME)].iloc[0]
    assert row["chg_1h_pts"] == -0.5 and pd.isna(row["chg_6h_pts"])
    assert "consensus" in set(mv["book"])


def test_ncaaf_has_no_key_number_flags_by_default():
    hist = frame(spread("a", -2.5, pulled=NOW - timedelta(hours=2), sport="americanfootball_ncaaf"),
                 spread("a", -3.5, pulled=NOW, sport="americanfootball_ncaaf"))
    mv = line_movement(hist, NOW, DEFAULTS["analysis"]["movement"], include_consensus=False)
    assert not mv["flags"].str.contains("key number").any()


# ---------- outliers ----------

def test_spread_outlier_flagged_once_per_book():
    df = frame(spread("a", -3.0), spread("b", -3.0), spread("c", -3.5), spread("stale", -1.5))
    out = find_outliers(df, {"spread_points": 1.0, "total_points": 1.0, "moneyline_prob_pct": 4.0})
    assert out["book"].tolist() == ["stale"]
    assert abs(out.iloc[0]["deviation"]) == 1.5


def test_moneyline_outlier_and_stale_book():
    old = NOW - timedelta(hours=3)
    df = frame(ml("a", -150, 130), ml("b", -150, 130), ml("c", -150, 130), ml("d", -110, -110, updated=old))
    out = find_outliers(df, {"moneyline_prob_pct": 4.0, "stale_minutes": 90})
    reasons = out[out["book"] == "d"]["reason"].tolist()
    assert any("moneyline" in r for r in reasons) and any("not updated" in r for r in reasons)


# ---------- report / opportunities ----------

def test_run_analysis_and_opportunity_keys():
    df = frame(ml("pinnacle", -110, -110), ml("a", +110, -130), ml("b", -125, +105), ml("c", -110, -110))
    res = run_analysis(df, DEFAULTS, NOW, books=["a", "b", "c"])
    assert not res.ev.empty and not res.arbs.empty
    opps = opportunities(res, alert_min_edge=3.0)
    kinds = {o["kind"] for o in opps}
    assert kinds == {"ev", "arb"}
    assert len({o["key"] for o in opps}) == len(opps)
    # price changes shouldn't create a new EV key
    df2 = frame(ml("pinnacle", -110, -110), ml("a", +112, -130), ml("b", -125, +105), ml("c", -110, -110))
    opps2 = opportunities(run_analysis(df2, DEFAULTS, NOW, books=["a", "b", "c"]), 3.0)
    assert {o["key"] for o in opps if o["kind"] == "ev"} == {o["key"] for o in opps2 if o["kind"] == "ev"}


def test_conference_lookup():
    assert conference_for("Ohio State Buckeyes") == "Big Ten"
    assert conference_for("Ohio Bobcats") == "MAC"
    assert conference_for("Miami (OH) RedHawks") == "MAC"
    assert conference_for("Miami Hurricanes") == "ACC"
    assert conference_for("Texas A&M Aggies") == "SEC"
    assert conference_for("San José State Spartans") == "Mountain West"
    assert conference_for("Nowhere Tech Owls") is None


def test_all_arbitrage_combinations_listed():
    # two books long on the dog, two long on the favourite -> 4 distinct arb pairs
    df = frame(ml("a", +115, -140), ml("b", +112, -140), ml("c", -125, +105), ml("d", -125, +104))
    every = find_arbitrage(df, bankroll=100)
    assert len(every) == 4
    assert every["profit_pct"].is_monotonic_decreasing
    pairs = {tuple(sorted(lg["book"] for lg in legs)) for legs in every["legs"]}
    assert pairs == {("a", "c"), ("a", "d"), ("b", "c"), ("b", "d")}
    best_only = find_arbitrage(df, bankroll=100, all_combinations=False)
    assert len(best_only) == 1 and best_only.iloc[0]["profit_pct"] == every.iloc[0]["profit_pct"]


def test_near_miss_arbitrage_threshold():
    # +100 / -102 -> combined 100.5%: not an arb, but a near-miss within 1%
    df = frame(ml("a", +100, -130), ml("b", -125, -102))
    assert find_arbitrage(df).empty
    near = find_arbitrage(df, min_profit_pct=-1.0)
    assert len(near) == 1 and not near.iloc[0]["is_arb"] and -1 < near.iloc[0]["profit_pct"] < 0
    assert find_arbitrage(df, min_profit_pct=-0.2).empty


def test_ev_ignores_prices_longer_than_cap():
    # fair ~ +1100 on the dog; books at +1400 / +1500 / +1600 all look +EV without a cap
    df = frame(ml("pinnacle", -1800, +1100), ml("a", -2000, +1400), ml("b", -2000, +1500), ml("c", -2000, +1600))
    fair = fair_probabilities(df, "pinnacle", 3)
    no_cap = find_ev(df, fair, min_edge_pct=2.0)
    assert set(no_cap["price"]) >= {1400, 1500, 1600}
    capped = find_ev(df, fair, min_edge_pct=2.0, max_price=1500)
    assert set(capped["price"]) == {1400, 1500}           # +1500 itself is allowed, +1600 is not


def test_run_analysis_applies_underdog_cap():
    import copy
    cfg = copy.deepcopy(DEFAULTS)
    df = frame(ml("pinnacle", -1800, +1100), ml("a", -2000, +1600), ml("b", -2000, +1200), ml("c", -2000, +1300))
    res = run_analysis(df, cfg, NOW, books=["a", "b", "c"])
    assert not res.ev.empty and res.ev["price"].max() <= 1500
    assert (res.signals[res.signals["price"] > 1500]).empty
