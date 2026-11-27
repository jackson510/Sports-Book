"""Streamlit dashboard.

    streamlit run dashboard/app.py            # live database (data/odds.db)
    streamlit run dashboard/app.py -- --demo  # demo database (run `python main.py --demo --once` first)
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd  # noqa: E402
import plotly.graph_objects as go  # noqa: E402
import streamlit as st  # noqa: E402

from analysis.best_lines import best_flags  # noqa: E402
from analysis.fair import with_fair  # noqa: E402
from analysis.movement import CONSENSUS, series_for_chart  # noqa: E402
from analysis.odds_math import format_american, format_point  # noqa: E402
from analysis.movement import line_movement  # noqa: E402
from analysis.report import describe_bet, run_analysis  # noqa: E402
from analysis.timing import position_status  # noqa: E402
from core.config import enabled_sports, load_config, resolve_db_url, sport_label  # noqa: E402
from db import repository as repo  # noqa: E402
from db.database import get_engine  # noqa: E402
from scheduler.quota import interval_costs  # noqa: E402
from scheduler.settings import effective_interval, interval_label, interval_options, save_interval  # noqa: E402

st.set_page_config(page_title="Sports-Book: NFL & NCAAF line shopping", layout="wide")

CFG = load_config()
TZ = CFG["dashboard"].get("timezone", "UTC")
MARKET_LABELS = {"spreads": "Spread", "totals": "Total", "h2h": "Moneyline"}

# Reference categorical palette (fixed order). Color follows the book, never its rank.
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
OTHER_GRAY = "#9c9c9c"
CONSENSUS_INK = "#191919"
BOOK_ORDER = ["draftkings", "fanduel", "betmgm", "williamhill_us", "espnbet", "betrivers", "fanatics", "underdog", "pinnacle"]
BEST_BG = "background-color: rgba(0, 138, 23, 0.16); font-weight: 600"


def book_color(book: str, all_books: list[str]) -> str:
    ordered = [b for b in BOOK_ORDER if b in all_books] + sorted(b for b in all_books if b not in BOOK_ORDER)
    idx = ordered.index(book) if book in ordered else 99
    return SERIES[idx] if idx < len(SERIES) else OTHER_GRAY


# ---------- data ----------

def db_url_from_args() -> tuple[str, bool]:
    # Live data only, unless --demo is passed explicitly. No silent fallback to sample data.
    demo_flag = "--demo" in sys.argv
    return (CFG["database"]["demo_url"] if demo_flag else CFG["database"]["url"]), demo_flag


@st.cache_resource
def engine_for(url: str):
    return get_engine(url)


@st.cache_data(ttl=60, show_spinner=False)
def load_sport(url: str, sport: str, _bust: int):
    eng = engine_for(url)
    now = datetime.now(timezone.utc)
    latest = repo.latest_odds(eng, sport=sport, now=now)
    games = repo.games_frame(eng, sport=sport)
    history = repo.odds_history(eng, game_ids=latest["game_id"].unique().tolist()) if not latest.empty else latest
    return latest, history, games


@st.cache_data(ttl=60, show_spinner=False)
def load_status(url: str, _bust: int):
    eng = engine_for(url)
    return repo.last_pull_time(eng), repo.latest_quota(eng), repo.recent_runs(eng, limit=10)


def local(ts) -> str:
    if ts is None or pd.isna(ts):
        return "never"
    return pd.Timestamp(ts).tz_convert(TZ).strftime("%a %b %d, %I:%M %p %Z")


def clock(ts) -> str:
    """Short local time for a timestamp, e.g. '12:51 PM' (with the date if it isn't today)."""
    if ts is None or pd.isna(ts):
        return ""
    t = pd.Timestamp(ts).tz_convert(TZ)
    today = pd.Timestamp.now(tz=TZ).date()
    return t.strftime("%I:%M %p").lstrip("0") if t.date() == today else t.strftime("%m/%d %I:%M %p")


def matchup(df: pd.DataFrame) -> pd.Series:
    return df["away_team"] + " @ " + df["home_team"]


# ---------- sidebar ----------

if "bust" not in st.session_state:
    st.session_state.bust = 0

db_url, is_demo = db_url_from_args()
with st.sidebar:
    st.header("Filters")
    if st.button("Refresh data", use_container_width=True):
        st.session_state.bust += 1
    min_edge = st.slider("Minimum +EV edge (%)", 0.0, 15.0, float(CFG["analysis"]["min_edge_pct"]), 0.5)
    bankroll = st.number_input("Arbitrage bankroll ($)", min_value=10.0, value=float(CFG["analysis"]["bankroll"]),
                               step=50.0)
    days = st.slider("Kickoffs within (days)", 1, 14, 8)

latest_by_sport, history_by_sport, games_by_sport = {}, {}, {}
for sp in enabled_sports(CFG):
    latest_by_sport[sp], history_by_sport[sp], games_by_sport[sp] = load_sport(db_url, sp, st.session_state.bust)

all_books_df = pd.concat([d[["book", "book_title"]] for d in latest_by_sport.values() if not d.empty]
                         or [pd.DataFrame(columns=["book", "book_title"])]).drop_duplicates("book")
book_titles = dict(zip(all_books_df["book"], all_books_df["book_title"]))
all_books = sorted(book_titles, key=lambda b: (b not in BOOK_ORDER, BOOK_ORDER.index(b) if b in BOOK_ORDER else 0, b))
non_bettable = set(CFG["analysis"].get("non_bettable_books") or [])

with st.sidebar:
    selected_books = st.multiselect(
        "Books I can bet", all_books, default=[b for b in all_books if b not in non_bettable],
        format_func=lambda b: book_titles.get(b, b),
        help="Hidden books are excluded from best lines, +EV and arbitrage. Fair odds still use every book "
             "(including Pinnacle as the sharp baseline).")
    show_sharp = st.checkbox("Show Pinnacle column on the odds board", value=True)
    today = datetime.now(timezone.utc).astimezone().date()
    date_range = st.date_input("Kickoff dates", value=(today, today + timedelta(days=days)))

# ---------- header ----------

last_pull, quota, runs = load_status(db_url, st.session_state.bust)
st.title("NFL & NCAAF line shopping")
if not is_demo and not last_pull:
    st.warning("No live odds yet. Add your key to .env (ODDS_API_KEY) and run `python main.py --once`, "
               "or start the scheduler with `python main.py`. This page fills in after the first pull.")
if is_demo:
    st.info("Demo mode: showing saved sample data (data/demo.db). Run `python main.py --once` with an API key "
            "to collect live odds.")
c1, c2, c3, c4 = st.columns(4)
c1.metric("Last updated", pd.Timestamp(last_pull).tz_convert(TZ).strftime("%b %d %I:%M %p") if last_pull else "never",
          help=local(last_pull) if last_pull else None)
c2.metric("API credits remaining", f"{quota['remaining']:,}" if quota and quota["remaining"] is not None else "n/a")
c3.metric("API credits used", f"{quota['used']:,}" if quota and quota["used"] is not None else "n/a")
c4.metric("Last run", f"{runs.iloc[0]['status']} ({runs.iloc[0]['trigger']})" if not runs.empty else "n/a")


def apply_filters(sport: str, latest: pd.DataFrame, games: pd.DataFrame, conferences: list[str] | None):
    if latest.empty:
        return latest
    df = latest
    if isinstance(date_range, (list, tuple)) and len(date_range) == 2:
        start = pd.Timestamp(date_range[0]).tz_localize(TZ)
        end = pd.Timestamp(date_range[1]).tz_localize(TZ) + pd.Timedelta(days=1)
        df = df[(df["commence_time"] >= start) & (df["commence_time"] < end)]
    if conferences:
        g = games[games["home_conference"].isin(conferences) | games["away_conference"].isin(conferences)]
        df = df[df["game_id"].isin(g["game_id"])]
    return df


# ---------- panels ----------

def cell_text(market: str, price, point) -> str:
    if pd.isna(price):
        return ""
    if market == "h2h":
        return format_american(price)
    return f"{format_point(point, signed=(market == 'spreads'))} ({format_american(price)})"


def odds_board(latest: pd.DataFrame, market: str, books: list[str], fair_df: pd.DataFrame):
    df = latest[latest["market"] == market].copy()
    shown_books = [b for b in all_books if b in books or (show_sharp and b in non_bettable)]
    df = df[df["book"].isin(shown_books)]
    if df.empty:
        st.write("No odds for this market.")
        return
    bettable = df[df["book"].isin(books)]
    flags = best_flags(bettable).reindex(df.index, fill_value=False)
    df["best"] = flags
    df["cell"] = [f"{cell_text(market, p, pt)} · {clock(t)}"
                  for p, pt, t in zip(df["price"], df["point"], df["pulled_at"])]
    df["Game"] = matchup(df)
    df["Kickoff"] = df["commence_time"].map(lambda t: t.tz_convert(TZ).strftime("%a %m/%d %I:%M %p"))
    df["Side"] = df["outcome"]
    idx = ["Kickoff", "Game", "Side"]
    df = df.sort_values(["commence_time", "game_id", "outcome"])
    table = df.pivot_table(index=idx, columns="book", values="cell", aggfunc="first", sort=False)
    best = df.pivot_table(index=idx, columns="book", values="best", aggfunc="first", sort=False)
    cols = [b for b in shown_books if b in table.columns]
    table, best = table[cols], best.reindex(columns=cols).fillna(False).astype(bool)
    # no-vig fair price at the most common number
    if fair_df is not None and not fair_df.empty:
        fr = with_fair(df[df["book"].isin(books)], fair_df)
        fr = fr.dropna(subset=["fair_prob"])
        if not fr.empty:
            fr["fair_txt"] = [cell_text(market, a, p) for a, p in zip(fr["fair_american"], fr["point"])]
            fr = fr.groupby(idx, sort=False).agg(fair=("fair_txt", lambda s: s.mode().iloc[0]))
            table["No-vig fair"] = fr["fair"].reindex(table.index).fillna("")
            best["No-vig fair"] = False
    table = table.rename(columns=lambda b: book_titles.get(b, b)).fillna("")
    best.columns = table.columns
    styler = table.style.apply(lambda _: best.map(lambda v: BEST_BG if v else ""), axis=None)
    st.dataframe(styler, use_container_width=True, height=min(900, 38 + 35 * len(table)))
    st.caption("Each cell shows the line and the time it was pulled from that book. "
               "Highlighted = best number, then best price, among the books you selected. "
               "Fair = Pinnacle no-vig price at that number (or median of all books if Pinnacle doesn't offer it).")


def ev_panel(res):
    ev = res.ev
    if ev.empty:
        st.write(f"No +EV bets with edge of at least {min_edge}%.")
        return
    out = pd.DataFrame({
        "Kickoff": ev["commence_time"].map(lambda t: t.tz_convert(TZ).strftime("%a %m/%d %I:%M %p")),
        "Game": matchup(ev),
        "Bet": [describe_bet(m, o, p) for m, o, p in zip(ev["market"], ev["outcome"], ev["point"])],
        "Book": ev["book_title"],
        "Price": ev["price"].map(format_american),
        "Fair": ev["fair_american"].map(format_american),
        "Fair source": ev["fair_source"],
        "Edge %": ev["edge_pct"],
        "EV per $100": ev["ev_per_100"],
        "Kelly %": ev["kelly_pct"],
        "Check": ev["suspicious"].map(lambda s: "Suspicious: verify" if s else ""),
        "Pulled": ev["pulled_at"].map(clock),
        "Book updated": ev["book_last_update"].map(clock),
    })
    st.dataframe(out, use_container_width=True, hide_index=True,
                 column_config={"Edge %": st.column_config.NumberColumn(format="%.2f%%"),
                                "EV per $100": st.column_config.NumberColumn(format="$%.2f"),
                                "Kelly %": st.column_config.NumberColumn(format="%.2f%%")})
    st.caption("Edge = fair win probability x decimal odds - 1. EV per $100 = edge x $100. "
               "Kelly % is full Kelly; most bettors stake a fraction of it.")


def arb_panel(res):
    arbs = res.arbs
    if arbs.empty:
        st.write("No arbitrage opportunities among your selected books.")
        return
    for r in arbs.itertuples(index=False):
        title = (f"{r.profit_pct:.2f}% guaranteed  |  {r.away_team} @ {r.home_team}  |  "
                 f"{MARKET_LABELS[r.market]}{'  |  middle' if r.is_middle else ''}")
        with st.expander(title, expanded=True):
            legs = pd.DataFrame([{
                "Book": lg["book_title"],
                "Bet": describe_bet(r.market, lg["outcome"], lg["point"]),
                "Price": format_american(lg["price"]),
                "Stake": lg["stake"], "Returns if it wins": lg["payout"],
                "Pulled": clock(lg.get("pulled_at")), "Book updated": clock(lg.get("book_last_update")),
            } for lg in r.legs])
            st.dataframe(legs, hide_index=True, use_container_width=True,
                         column_config={"Stake": st.column_config.NumberColumn(format="$%.2f"),
                                        "Returns if it wins": st.column_config.NumberColumn(format="$%.2f")})
            st.write(f"Total stake ${r.bankroll:,.2f}: guaranteed profit **${r.guaranteed_profit:,.2f}** "
                     f"(kickoff {local(r.commence_time)}).")
            if r.is_middle:
                st.caption("The numbers differ, so a result landing between them wins both bets (a middle).")
    st.caption("Lines move fast: confirm both prices are still live before placing. Books may limit arbers.")


def line_chart(series: pd.DataFrame, y: str, title: str, books_present: list[str], fmt: str):
    fig = go.Figure()
    for book in [b for b in books_present if b != CONSENSUS] + ([CONSENSUS] if CONSENSUS in books_present else []):
        s = series[series["book"] == book]
        if s.empty:
            continue
        is_cons = book == CONSENSUS
        name = "Consensus" if is_cons else book_titles.get(book, book)
        custom = s["price"].map(format_american) if y == "point" else s["point"].map(
            lambda p: "" if pd.isna(p) else f"{p:g}")
        fig.add_trace(go.Scatter(
            x=s["pulled_at"].dt.tz_convert(TZ), y=s[y], name=name, mode="lines+markers", line_shape="hv",
            line=dict(width=3 if is_cons else 2, color=CONSENSUS_INK if is_cons else book_color(book, all_books),
                      dash="dot" if is_cons else "solid"),
            marker=dict(size=8), customdata=custom,
            hovertemplate=f"{name}: %{{y{fmt}}}" + (" (%{customdata})" if y == "point" else "") + "<extra></extra>",
        ))
    fig.update_layout(title=title, hovermode="x unified", height=360, margin=dict(l=10, r=10, t=50, b=10),
                      legend=dict(orientation="h", yanchor="bottom", y=-0.35),
                      xaxis=dict(showgrid=False), yaxis=dict(gridcolor="rgba(128,128,128,0.15)", zeroline=False))
    st.plotly_chart(fig, use_container_width=True, theme="streamlit")


def movement_panel(latest: pd.DataFrame, history: pd.DataFrame, books: list[str], mv: pd.DataFrame, key: str):
    if latest.empty or history.empty:
        st.write("No history yet.")
        return
    games = latest.drop_duplicates("game_id").sort_values("commence_time")
    labels = {g.game_id: f"{g.away_team} @ {g.home_team} ({local(g.commence_time)})" for g in games.itertuples()}
    c1, c2, c3 = st.columns([3, 1, 2])
    gid = c1.selectbox("Game", list(labels), format_func=labels.get, key=f"{key}_game")
    market = c2.selectbox("Market", ["spreads", "totals", "h2h"], format_func=MARKET_LABELS.get, key=f"{key}_mkt")
    outcomes = sorted(latest[(latest["game_id"] == gid) & (latest["market"] == market)]["outcome"].unique())
    if not outcomes:
        st.write("No odds for this market.")
        return
    outcome = c3.selectbox("Side", outcomes, key=f"{key}_side")
    hist_books = [b for b in all_books if b in books or b in non_bettable]
    default = hist_books[:8]
    chosen = st.multiselect("Books on chart (up to 8 colors; consensus always shown)", hist_books, default=default,
                            format_func=lambda b: book_titles.get(b, b), key=f"{key}_books", max_selections=8)
    series = series_for_chart(history, gid, market, outcome, books=chosen)
    if series.empty:
        st.write("No history for this selection.")
        return
    present = list(dict.fromkeys(series["book"]))
    if market != "h2h":
        line_chart(series, "point", f"{outcome}: {MARKET_LABELS[market].lower()} number", present, ":+g"
                   if market == "spreads" else ":g")
    line_chart(series, "implied_pct", f"{outcome}: price as implied probability (%)", present, ":.1f")
    if mv is not None and not mv.empty:
        rows = mv[(mv["game_id"] == gid) & (mv["market"] == market) & (mv["outcome"] == outcome)]
        if not rows.empty:
            wins = CFG["analysis"]["movement"]["windows_hours"]
            show = pd.DataFrame({
                "Book": rows["book_title"],
                "Open": [cell_text(market, p, pt) for p, pt in zip(rows["open_price"], rows["open_point"])],
                "Now": [cell_text(market, p, pt) for p, pt in zip(rows["cur_price"], rows["cur_point"])],
                "Pts since open": rows["chg_open_pts"],
                **{f"Pts {w}h": rows[f"chg_{w}h_pts"] for w in wins},
                "Implied % since open": rows["chg_open_prob"],
                **{f"Implied % {w}h": rows[f"chg_{w}h_prob"] for w in wins},
                "Flags": rows["flags"],
            })
            st.dataframe(show, hide_index=True, use_container_width=True)


SIGNAL_STYLE = {"BUY NOW": "background-color: rgba(0, 138, 23, 0.22); font-weight: 600",
                "BUY": "background-color: rgba(0, 138, 23, 0.10)",
                "WATCH": "background-color: rgba(242, 166, 0, 0.18)",
                "CASH OUT": "background-color: rgba(236, 70, 71, 0.18); font-weight: 600"}


def trading_panel(sport: str, latest: pd.DataFrame, res, books: list[str]):
    st.subheader("When to buy")
    st.caption("Each side is treated like a stock. Price = implied probability at the best book you can bet. "
               "Fair value = the no-vig probability. Discount = how far below fair value the price is (the edge). "
               "Trend = how much the market moved against the side, in implied-% points (positive means it is "
               "getting more expensive because others are buying it).")
    sig = res.signals
    if sig.empty:
        st.write("No fair prices to compare against yet.")
    else:
        show_all = st.checkbox("Show AVOID rows too", value=False, key=f"{sport}_sig_all")
        view = sig if show_all else sig[sig["signal"] != "AVOID"]
        if view.empty:
            st.write("Nothing worth buying or watching right now among your books.")
        else:
            table = pd.DataFrame({
                "Signal": view["signal"],
                "Game": matchup(view),
                "Bet": [describe_bet(m, o, p) for m, o, p in zip(view["market"], view["outcome"], view["point"])],
                "Book": view["book_title"], "Price": view["price"].map(format_american),
                "Price (implied %)": view["implied_pct"], "Fair value %": view["fair_pct"],
                "Discount %": view["edge_pct"], "Trend 1h": view["pressure_1h"], "Trend 6h": view["pressure_6h"],
                "Trend 24h": view["pressure_24h"], "Pinnacle 6h": view["sharp_6h"],
                "Kickoff in (h)": view["hours_to_kickoff"], "Why": view["reason"],
                "Pulled": view["pulled_at"].map(clock),
            })
            pct = {c: "{:.2f}" for c in ["Price (implied %)", "Fair value %", "Discount %"]}
            trend = {c: "{:+.2f}" for c in ["Trend 1h", "Trend 6h", "Trend 24h", "Pinnacle 6h"]}
            st.dataframe(table.style.map(lambda v: SIGNAL_STYLE.get(v, ""), subset=["Signal"])
                         .format({**pct, **trend, "Kickoff in (h)": "{:.0f}"}, na_rep=""),
                         hide_index=True, use_container_width=True)
        st.caption("BUY NOW: below fair value and the price is rising (or kickoff is near). BUY: below fair value, "
                   "no rush. WATCH: near fair value and getting cheaper. AVOID: no edge.")

    st.subheader("My bets: hold or cash out")
    st.caption("Log a bet you placed and it is valued like a stock position: what it's worth at today's fair odds, "
               "whether you beat the market (closing-line value), and what you could lock in by hedging at the best "
               "opposite price. Books' own cash-out offers aren't in the odds feed; this is the hedge-based "
               "equivalent, and it's pregame only.")
    eng = engine_for(db_url)
    games = latest.drop_duplicates("game_id").sort_values("commence_time")
    if not games.empty:
        with st.expander("Log a bet you placed", expanded=not repo.open_positions(eng, sport=sport)):
            c1, c2, c3 = st.columns([3, 1, 2])
            labels = {g.game_id: f"{g.away_team} @ {g.home_team}" for g in games.itertuples()}
            gid = c1.selectbox("Game", list(labels), format_func=labels.get, key=f"{sport}_pg")
            mkt = c2.selectbox("Market", ["h2h", "spreads", "totals"], format_func=MARKET_LABELS.get, key=f"{sport}_pm")
            g = games[games["game_id"] == gid].iloc[0]
            side = c3.selectbox("Side", ["Over", "Under"] if mkt == "totals" else [g.away_team, g.home_team],
                                key=f"{sport}_ps_{gid}_{mkt}")
            c4, c5, c6, c7 = st.columns(4)
            book = c4.selectbox("Book", books or all_books, format_func=lambda b: book_titles.get(b, b),
                                key=f"{sport}_pb")
            price = c5.number_input("Price (American)", value=-110, step=5, key=f"{sport}_pp")
            point = c6.number_input("Line (spread/total)", value=0.0, step=0.5, key=f"{sport}_pl",
                                    disabled=(mkt == "h2h"), help="Use the sign as bet, e.g. -3.5 or +7.")
            stake = c7.number_input("Stake ($)", min_value=1.0, value=100.0, step=10.0, key=f"{sport}_pst")
            if st.button("Add bet", key=f"{sport}_add"):
                if -100 < price < 100:
                    st.error("American odds must be -100 or lower, or +100 or higher.")
                else:
                    repo.add_position(eng, gid, sport, labels[gid], mkt, side,
                                      None if mkt == "h2h" else float(point), int(price), float(stake), book)
                    st.rerun()
    positions = repo.open_positions(eng, sport=sport)
    if not positions:
        st.write("No open bets logged for this league.")
        return
    full_latest = repo.latest_odds(eng, sport=sport)
    hist_all = repo.odds_history(eng, game_ids=list({p["game_id"] for p in positions}))
    mv_all = line_movement(hist_all, datetime.now(timezone.utc), CFG["analysis"]["movement"]) \
        if not hist_all.empty else pd.DataFrame()
    rows = []
    for p in positions:
        stt = position_status(p, full_latest, res.fair, mv_all, CFG, datetime.now(timezone.utc), books=books)
        hedge = ""
        if stt.get("hedge_book"):
            hedge = (f"{describe_bet(p['market'], stt['hedge_outcome'], stt['hedge_point'])} "
                     f"{format_american(stt['hedge_price'])} @ {stt['hedge_book']}: ${stt['hedge_stake']:.2f}")
        rows.append({"id": p["id"], "Signal": stt["signal"], "Bet": describe_bet(p["market"], p["outcome"], p["point"]),
                     "Game": p["matchup"], "Book": book_titles.get(p["book"], p["book"]),
                     "Price": format_american(p["price"]), "Stake": p["stake"], "Payout": stt["payout"],
                     "Value now": stt.get("value_now"), "EV now": stt.get("ev_now"), "CLV %": stt.get("clv_pct"),
                     "Lockable profit": stt.get("locked_profit"), "Hedge with": hedge, "Why": stt["reason"]})
    df = pd.DataFrame(rows)
    money = {c: (lambda v: "" if v is None or pd.isna(v) else f"-${abs(v):,.2f}" if v < 0 else f"${v:,.2f}")
             for c in ["Stake", "Payout", "Value now", "EV now", "Lockable profit"]}
    st.dataframe(df.drop(columns="id").style.map(lambda v: SIGNAL_STYLE.get(v, ""), subset=["Signal"])
                 .format({**money, "CLV %": lambda v: "" if v is None or pd.isna(v) else f"{v:+.2f}%"}),
                 hide_index=True, use_container_width=True)
    st.caption("CASH OUT: a guaranteed profit is available and the line is turning back against you (or kickoff "
               "is within an hour). HOLD: your ticket is still worth more than you paid; holding keeps the bigger "
               "expected value. HOLD (UNDERWATER): the line moved against you; hedging would lock a loss.")
    done = st.selectbox("Remove a bet (settled or cashed out)", [None] + [r["id"] for r in rows],
                        format_func=lambda i: "—" if i is None else next(f"{r['Bet']} · {r['Game']}" for r in rows
                                                                         if r["id"] == i), key=f"{sport}_close")
    if done is not None and st.button("Remove", key=f"{sport}_close_btn"):
        repo.close_position(eng, done)
        st.rerun()


def moves_and_outliers(res):
    mv = res.movement
    st.subheader("Big moves (consensus line)")
    if mv.empty or not mv["is_big_move"].any():
        st.write("No big moves.")
    else:
        big = mv[(mv["book"] == CONSENSUS) & mv["is_big_move"]].copy()
        big = big.drop_duplicates(["game_id", "market"])
        st.dataframe(pd.DataFrame({
            "Game": matchup(big), "Market": big["market"].map(MARKET_LABELS), "Side": big["outcome"],
            "Open": [cell_text(m, p, pt) for m, p, pt in zip(big["market"], big["open_price"], big["open_point"])],
            "Now": [cell_text(m, p, pt) for m, p, pt in zip(big["market"], big["cur_price"], big["cur_point"])],
            "Flags": big["flags"],
        }), hide_index=True, use_container_width=True)
    st.subheader("Outliers and stale lines")
    out = res.outliers
    if out.empty:
        st.write("No outliers.")
    else:
        st.dataframe(pd.DataFrame({
            "Book": out["book_title"], "Game": matchup(out), "Market": out["market"].map(
                lambda m: MARKET_LABELS.get(m, m)),
            "Line": [cell_text(m, p, pt) if m in MARKET_LABELS else "" for m, p, pt in
                     zip(out["market"], out["price"], out["point"])],
            "Consensus": out["consensus_point"].map(lambda p: "" if p is None or pd.isna(p) else f"{p:g}"),
            "Why": out["reason"],
        }), hide_index=True, use_container_width=True)
        st.caption("Lines far from consensus are often stale. Grab them quickly or treat them with suspicion.")


# ---------- tabs ----------

sports = enabled_sports(CFG)
tabs = st.tabs([sport_label(CFG, s) for s in sports] + ["Settings"])
now = datetime.now(timezone.utc)
for sport, tab in zip(sports, tabs[:len(sports)]):
    with tab:
        latest, history, games = latest_by_sport[sport], history_by_sport[sport], games_by_sport[sport]
        conferences = None
        if sport.endswith("ncaaf") and not games.empty:
            confs = sorted(set(games["home_conference"].dropna()) | set(games["away_conference"].dropna()))
            conferences = st.multiselect("Conference", confs, key=f"{sport}_conf",
                                         help="Shows games involving at least one team from these conferences")
        flt = apply_filters(sport, latest, games, conferences)
        if flt.empty:
            st.write("No upcoming games match the filters.")
            continue
        hist = history[history["game_id"].isin(flt["game_id"].unique())] if not history.empty else history
        res = run_analysis(flt, CFG, now, history=hist, books=selected_books, min_edge_pct=min_edge,
                           bankroll=bankroll)
        s = res.summary()
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Upcoming games", s["games"])
        m2.metric("+EV bets", s["ev_bets"], help=f"edge of at least {min_edge}%")
        m3.metric("Arbitrage", s["arbs"])
        m4.metric("Big moves", s["big_moves"])

        board, ev_tab, arb_tab, trade_tab, mv_tab, out_tab = st.tabs(
            ["Odds board", f"+EV ({s['ev_bets']})", f"Arbitrage ({s['arbs']})",
             f"Buy / cash out ({s.get('buy_now', 0)} buy now)", "Line movement", "Big moves & outliers"])
        with board:
            market = st.radio("Market", ["spreads", "totals", "h2h"], format_func=MARKET_LABELS.get,
                              horizontal=True, key=f"{sport}_board_mkt")
            odds_board(flt, market, selected_books, res.fair)
        with ev_tab:
            ev_panel(res)
        with arb_tab:
            arb_panel(res)
        with mv_tab:
            movement_panel(flt, hist, selected_books, res.movement, key=sport)
        with out_tab:
            moves_and_outliers(res)
        with trade_tab:
            trading_panel(sport, flt, res, selected_books)


# ---------- settings ----------

with tabs[-1]:
    st.subheader("How often odds update")
    eng = engine_for(db_url)
    current = effective_interval(CFG, eng)
    options = interval_options(CFG)
    choice = st.radio("Fetch new odds every", options, index=options.index(current) if current in options else 0,
                      format_func=interval_label, horizontal=True, key="interval_choice")
    run_cost = 0
    if not runs.empty:
        ok_runs = runs[(runs["credits"] > 0) & (runs["trigger"].isin(["scheduled", "startup", "manual"]))]
        run_cost = int(ok_runs["credits"].iloc[0]) if not ok_runs.empty else int(runs["credits"].max())
    if not run_cost:
        run_cost = 9 * len(enabled_sports(CFG))  # 3 markets x (us + us2 + Pinnacle) per sport
    remaining = quota["remaining"] if quota else None
    costs = pd.DataFrame(interval_costs(run_cost, remaining, datetime.now(timezone.utc),
                                        int(CFG["quota"]["reset_day_of_month"]), options))
    pick = costs[costs["minutes"] == choice].iloc[0]
    if st.button("Save", type="primary", disabled=(choice == current)):
        save_interval(CFG, eng, choice)
        st.success(f"Saved: odds now update every {interval_label(choice)}. A running scheduler switches within a minute.")
        current = choice
    st.write(f"Currently updating every **{interval_label(current)}**. Each update costs about **{run_cost} API credits**.")
    if pick["fits_quota"] is False:
        st.warning(f"Every {interval_label(choice)} needs about {pick['credits_until_reset']:,} credits before your quota "
                   f"resets, but only {remaining:,} remain. The scheduler will log quota warnings and could run out.")
    st.dataframe(pd.DataFrame({
        "Interval": costs["minutes"].map(interval_label),
        "Updates per day": costs["runs_per_day"],
        "Credits per day": costs["credits_per_day"],
        "Credits per 30 days": costs["credits_per_30_days"],
        "Credits until reset": costs["credits_until_reset"],
        "Fits remaining quota": costs["fits_quota"].map(lambda v: "n/a" if v is None else ("yes" if v else "no")),
    }), hide_index=True, use_container_width=True)
    st.caption("Updates run on the clock (every 5 minutes = :00, :05, :10...; every 2 hours = even hours; 45 minutes and "
               "5 hours run at that spacing from when they're set). Games starting within 3 hours also get extra polls when the interval "
               "is longer than 20 minutes and the quota allows.")
