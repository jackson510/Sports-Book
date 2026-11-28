"""Read/write helpers. Reads return pandas DataFrames with tz-aware UTC timestamps."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Iterable

import pandas as pd
from sqlalchemy import func, insert, select
from sqlalchemy.engine import Engine

from analysis.conferences import conference_for
from db.database import from_naive_utc, session_scope, to_naive_utc
from db.models import ApiUsage, AppSetting, Game, OddsSnapshot, Opportunity, Position, RunLog
from providers.base import FetchResult

ODDS_COLUMNS = ["pulled_at", "game_id", "sport", "home_team", "away_team", "commence_time", "book",
                "book_title", "market", "outcome", "price", "point", "book_last_update"]


def save_fetch(engine: Engine, result: FetchResult, provider_name: str) -> int:
    """Store a snapshot (all rows share pulled_at), upsert games, and log quota. Returns rows stored."""
    pulled = to_naive_utc(result.pulled_at)
    rows = [{
        "pulled_at": pulled, "game_id": r.game_id, "sport": r.sport, "home_team": r.home_team,
        "away_team": r.away_team, "commence_time": to_naive_utc(r.commence_time), "book": r.book,
        "book_title": r.book_title, "market": r.market, "outcome": r.outcome, "price": r.price,
        "point": r.point, "book_last_update": to_naive_utc(r.book_last_update),
    } for r in result.records]

    with session_scope(engine) as s:
        if rows:
            s.execute(insert(OddsSnapshot), rows)
        games = {}
        for r in result.records:
            games.setdefault(r.game_id, r)
        existing = {g.game_id: g for g in s.scalars(select(Game).where(Game.game_id.in_(list(games))))} if games else {}
        is_cfb = result.sport.endswith("ncaaf")
        for gid, r in games.items():
            g = existing.get(gid)
            if g is None:
                g = Game(game_id=gid, sport=r.sport, home_team=r.home_team, away_team=r.away_team,
                         commence_time=to_naive_utc(r.commence_time), first_seen=pulled, last_seen=pulled)
                s.add(g)
            g.commence_time = to_naive_utc(r.commence_time)  # kickoff times can change
            g.last_seen = pulled
            if is_cfb:
                g.home_conference = conference_for(r.home_team)
                g.away_conference = conference_for(r.away_team)
        s.add(ApiUsage(pulled_at=pulled, sport=result.sport, provider=provider_name,
                       requests_remaining=result.quota.remaining, requests_used=result.quota.used,
                       cost=result.quota.last_cost))
    return len(rows)


def _to_utc(df: pd.DataFrame, cols: Iterable[str]) -> pd.DataFrame:
    for c in cols:
        if c in df.columns:
            df[c] = pd.to_datetime(df[c], utc=True)
    return df


def _odds_frame(rows) -> pd.DataFrame:
    df = pd.DataFrame(rows, columns=ODDS_COLUMNS)
    df = _to_utc(df, ["pulled_at", "commence_time", "book_last_update"])
    df["point"] = df["point"].astype(float)
    df["price"] = df["price"].astype(int)
    return df


def latest_odds(engine: Engine, sport: str | None = None, now: datetime | None = None,
                upcoming_only: bool = True) -> pd.DataFrame:
    """Latest snapshot per game (rows from the most recent pull that included that game).

    With upcoming_only, a game is dropped when its *latest* snapshot says it has kicked off, or when the
    sport's most recent successful pull no longer returned it (the feed drops games once they start,
    including ones whose kickoff moved earlier, so their last stored kickoff time can be stale).
    """
    now = to_naive_utc(now or datetime.now(timezone.utc))
    cols = [getattr(OddsSnapshot, c) for c in ODDS_COLUMNS]
    # newest pull per game first; the kickoff check happens on that newest snapshot, never before
    latest = select(OddsSnapshot.game_id, func.max(OddsSnapshot.pulled_at).label("mx")).group_by(OddsSnapshot.game_id)
    if sport:
        latest = latest.where(OddsSnapshot.sport == sport)
    latest = latest.subquery()
    q = select(*cols).join(latest, (OddsSnapshot.game_id == latest.c.game_id) & (OddsSnapshot.pulled_at == latest.c.mx))
    if upcoming_only:
        # skip games whose newest snapshot is long past kickoff, without filtering older snapshots first
        q = q.where(OddsSnapshot.commence_time > now - timedelta(days=1))
    with engine.connect() as conn:
        rows = conn.execute(q).all()
        last_pulls = dict(conn.execute(select(ApiUsage.sport, func.max(ApiUsage.pulled_at)).group_by(ApiUsage.sport)).all())
    df = _odds_frame(rows)
    if upcoming_only and not df.empty:
        df = df[df["commence_time"] > pd.Timestamp(now, tz="UTC")]
        # a game the sport's latest successful pull didn't return has started (or been pulled from the board)
        if not df.empty:
            last = pd.to_datetime(df["sport"].map(lambda s: last_pulls.get(s)).astype(object), utc=True)
            stale = last.notna() & (df["pulled_at"] < last - pd.Timedelta(seconds=1))
            df = df[~stale]
    return df.reset_index(drop=True)


def pulls_by_sport(engine: Engine) -> dict[str, set]:
    """Distinct pull times already stored, per sport (to make imports idempotent)."""
    with engine.connect() as conn:
        rows = conn.execute(select(OddsSnapshot.sport, OddsSnapshot.pulled_at).distinct()).all()
    out: dict[str, set] = {}
    for sport, pulled in rows:
        out.setdefault(sport, set()).add(pd.Timestamp(pulled, tz="UTC").floor("s"))
    return out


def odds_history(engine: Engine, game_ids: Iterable[str] | None = None, sport: str | None = None,
                 since: datetime | None = None, market: str | None = None) -> pd.DataFrame:
    q = select(*[getattr(OddsSnapshot, c) for c in ODDS_COLUMNS])
    if game_ids is not None:
        ids = list(game_ids)
        if not ids:
            return _odds_frame([])
        q = q.where(OddsSnapshot.game_id.in_(ids))
    if sport:
        q = q.where(OddsSnapshot.sport == sport)
    if since:
        q = q.where(OddsSnapshot.pulled_at >= to_naive_utc(since))
    if market:
        q = q.where(OddsSnapshot.market == market)
    q = q.order_by(OddsSnapshot.pulled_at)
    with engine.connect() as conn:
        rows = conn.execute(q).all()
    return _odds_frame(rows)


def games_frame(engine: Engine, sport: str | None = None) -> pd.DataFrame:
    q = select(Game)
    if sport:
        q = q.where(Game.sport == sport)
    with session_scope(engine) as s:
        rows = [{
            "game_id": g.game_id, "sport": g.sport, "home_team": g.home_team, "away_team": g.away_team,
            "commence_time": g.commence_time, "home_conference": g.home_conference,
            "away_conference": g.away_conference,
        } for g in s.scalars(q)]
    df = pd.DataFrame(rows, columns=["game_id", "sport", "home_team", "away_team", "commence_time",
                                     "home_conference", "away_conference"])
    return _to_utc(df, ["commence_time"])


def latest_quota(engine: Engine) -> dict | None:
    with session_scope(engine) as s:
        row = s.scalars(select(ApiUsage).where(ApiUsage.requests_remaining.is_not(None))
                        .order_by(ApiUsage.pulled_at.desc(), ApiUsage.id.desc()).limit(1)).first()
        if not row:
            return None
        return {"pulled_at": from_naive_utc(row.pulled_at), "remaining": row.requests_remaining,
                "used": row.requests_used, "provider": row.provider}


def credits_used_since(engine: Engine, since: datetime) -> int:
    with engine.connect() as conn:
        val = conn.execute(select(func.coalesce(func.sum(ApiUsage.cost), 0))
                           .where(ApiUsage.pulled_at >= to_naive_utc(since))).scalar()
    return int(val or 0)


def last_pull_time(engine: Engine, sport: str | None = None) -> datetime | None:
    q = select(func.max(OddsSnapshot.pulled_at))
    if sport:
        q = q.where(OddsSnapshot.sport == sport)
    with engine.connect() as conn:
        val = conn.execute(q).scalar()
    return from_naive_utc(val)


def next_kickoffs(engine: Engine, now: datetime) -> dict[str, datetime]:
    """Earliest upcoming kickoff per sport (from games table; no API credits)."""
    q = (select(Game.sport, func.min(Game.commence_time)).where(Game.commence_time > to_naive_utc(now))
         .group_by(Game.sport))
    with engine.connect() as conn:
        return {sport: from_naive_utc(ct) for sport, ct in conn.execute(q).all()}


def start_run(engine: Engine, trigger: str, sports: list[str]) -> int:
    with session_scope(engine) as s:
        run = RunLog(started_at=to_naive_utc(datetime.now(timezone.utc)), trigger=trigger, status="running",
                     sports=",".join(sports))
        s.add(run)
        s.flush()
        return run.id


def finish_run(engine: Engine, run_id: int, status: str, games: int, rows: int, credits: int,
               summary: dict | None) -> None:
    with session_scope(engine) as s:
        run = s.get(RunLog, run_id)
        run.finished_at = to_naive_utc(datetime.now(timezone.utc))
        run.status, run.games, run.rows, run.credits = status, games, rows, credits
        run.summary = json.dumps(summary, default=str) if summary else None


def recent_runs(engine: Engine, limit: int = 20) -> pd.DataFrame:
    with session_scope(engine) as s:
        rows = [{"started_at": r.started_at, "trigger": r.trigger, "status": r.status, "sports": r.sports,
                 "games": r.games, "rows": r.rows, "credits": r.credits}
                for r in s.scalars(select(RunLog).order_by(RunLog.started_at.desc()).limit(limit))]
    return _to_utc(pd.DataFrame(rows), ["started_at"])


def upsert_opportunities(engine: Engine, opps: list[dict], now: datetime) -> list[dict]:
    """Record opportunities; return those never seen before (candidates for alerting)."""
    now_n = to_naive_utc(now)
    new: list[dict] = []
    if not opps:
        return new
    with session_scope(engine) as s:
        keys = [o["key"] for o in opps]
        existing = {o.key: o for o in s.scalars(select(Opportunity).where(Opportunity.key.in_(keys)))}
        for o in opps:
            row = existing.get(o["key"])
            if row is None:
                row = Opportunity(key=o["key"], kind=o["kind"], game_id=o["game_id"], sport=o["sport"],
                                  first_seen=now_n, last_seen=now_n, best_value=o["value"],
                                  details=json.dumps(o["details"], default=str))
                s.add(row)
                existing[o["key"]] = row
                new.append(o)
            else:
                row.last_seen = now_n
                row.best_value = max(row.best_value, o["value"])
                row.details = json.dumps(o["details"], default=str)
    return new


def add_position(engine: Engine, game_id: str, sport: str, matchup: str, market: str, outcome: str,
                 point: float | None, price: int, stake: float, book: str) -> int:
    with session_scope(engine) as s:
        p = Position(created_at=to_naive_utc(datetime.now(timezone.utc)), game_id=game_id, sport=sport,
                     matchup=matchup, market=market, outcome=outcome, point=point, price=int(price),
                     stake=float(stake), book=book, closed=False)
        s.add(p)
        s.flush()
        return p.id


def open_positions(engine: Engine, sport: str | None = None) -> list[dict]:
    q = select(Position).where(Position.closed.is_(False))
    if sport:
        q = q.where(Position.sport == sport)
    with session_scope(engine) as s:
        return [{"id": p.id, "game_id": p.game_id, "sport": p.sport, "matchup": p.matchup, "market": p.market,
                 "outcome": p.outcome, "point": p.point, "price": p.price, "stake": p.stake, "book": p.book,
                 "created_at": from_naive_utc(p.created_at)} for p in s.scalars(q.order_by(Position.created_at))]


def close_position(engine: Engine, position_id: int) -> None:
    with session_scope(engine) as s:
        p = s.get(Position, position_id)
        if p:
            p.closed = True


def get_setting(engine: Engine, key: str) -> str | None:
    with session_scope(engine) as s:
        row = s.get(AppSetting, key)
        return row.value if row else None


def set_setting(engine: Engine, key: str, value: str) -> None:
    now = to_naive_utc(datetime.now(timezone.utc))
    with session_scope(engine) as s:
        row = s.get(AppSetting, key)
        if row is None:
            s.add(AppSetting(key=key, value=value, updated_at=now))
        else:
            row.value, row.updated_at = value, now


def mark_alerted(engine: Engine, keys: list[str], when: datetime) -> None:
    if not keys:
        return
    with session_scope(engine) as s:
        for o in s.scalars(select(Opportunity).where(Opportunity.key.in_(keys))):
            o.alerted_at = to_naive_utc(when)
