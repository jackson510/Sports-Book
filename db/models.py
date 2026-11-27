"""SQLAlchemy models. All datetimes are stored as naive UTC."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, Float, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Game(Base):
    __tablename__ = "games"
    game_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    sport: Mapped[str] = mapped_column(String(64), index=True)
    home_team: Mapped[str] = mapped_column(String(128))
    away_team: Mapped[str] = mapped_column(String(128))
    commence_time: Mapped[datetime] = mapped_column(DateTime, index=True)
    home_conference: Mapped[str | None] = mapped_column(String(64), nullable=True)
    away_conference: Mapped[str | None] = mapped_column(String(64), nullable=True)
    first_seen: Mapped[datetime] = mapped_column(DateTime)
    last_seen: Mapped[datetime] = mapped_column(DateTime)


class OddsSnapshot(Base):
    """One row per (pull, game, book, market, outcome). Never updated: full history."""
    __tablename__ = "odds_snapshots"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    pulled_at: Mapped[datetime] = mapped_column(DateTime)
    game_id: Mapped[str] = mapped_column(String(64))
    sport: Mapped[str] = mapped_column(String(64))
    home_team: Mapped[str] = mapped_column(String(128))
    away_team: Mapped[str] = mapped_column(String(128))
    commence_time: Mapped[datetime] = mapped_column(DateTime)
    book: Mapped[str] = mapped_column(String(64))
    book_title: Mapped[str] = mapped_column(String(64))
    market: Mapped[str] = mapped_column(String(16))
    outcome: Mapped[str] = mapped_column(String(128))
    price: Mapped[int] = mapped_column(Integer)
    point: Mapped[float | None] = mapped_column(Float, nullable=True)
    book_last_update: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        Index("ix_snap_game_pulled", "game_id", "pulled_at"),
        Index("ix_snap_sport_pulled", "sport", "pulled_at"),
        Index("ix_snap_commence", "commence_time"),
    )


class ApiUsage(Base):
    __tablename__ = "api_usage"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    pulled_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    sport: Mapped[str] = mapped_column(String(64))
    provider: Mapped[str] = mapped_column(String(32))
    requests_remaining: Mapped[int | None] = mapped_column(Integer, nullable=True)
    requests_used: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cost: Mapped[int] = mapped_column(Integer, default=0)


class RunLog(Base):
    __tablename__ = "run_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    trigger: Mapped[str] = mapped_column(String(32))          # scheduled | near_kickoff | manual | demo
    status: Mapped[str] = mapped_column(String(16))           # ok | error | partial | skipped
    sports: Mapped[str] = mapped_column(String(256), default="")
    games: Mapped[int] = mapped_column(Integer, default=0)
    rows: Mapped[int] = mapped_column(Integer, default=0)
    credits: Mapped[int] = mapped_column(Integer, default=0)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)


class Position(Base):
    """A bet you placed, tracked like a stock position for hold / cash-out signals."""
    __tablename__ = "positions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    game_id: Mapped[str] = mapped_column(String(64), index=True)
    sport: Mapped[str] = mapped_column(String(64))
    matchup: Mapped[str] = mapped_column(String(256))
    market: Mapped[str] = mapped_column(String(16))
    outcome: Mapped[str] = mapped_column(String(128))
    point: Mapped[float | None] = mapped_column(Float, nullable=True)
    price: Mapped[int] = mapped_column(Integer)
    stake: Mapped[float] = mapped_column(Float)
    book: Mapped[str] = mapped_column(String(64))
    closed: Mapped[bool] = mapped_column(default=False)


class AppSetting(Base):
    """Runtime settings changed from the dashboard (e.g. the update interval)."""
    __tablename__ = "app_settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String(256))
    updated_at: Mapped[datetime] = mapped_column(DateTime)


class Opportunity(Base):
    """+EV / arbitrage opportunities seen, keyed so the same one isn't alerted twice."""
    __tablename__ = "opportunities"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(512))
    kind: Mapped[str] = mapped_column(String(16))             # ev | arb
    game_id: Mapped[str] = mapped_column(String(64), index=True)
    sport: Mapped[str] = mapped_column(String(64))
    first_seen: Mapped[datetime] = mapped_column(DateTime)
    last_seen: Mapped[datetime] = mapped_column(DateTime)
    best_value: Mapped[float] = mapped_column(Float)         # edge % or profit %
    details: Mapped[str] = mapped_column(Text)               # JSON
    alerted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (UniqueConstraint("key", name="uq_opportunity_key"),)
