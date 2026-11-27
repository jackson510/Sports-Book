import copy
from datetime import datetime, timedelta, timezone

import pytest
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

import alerts.notifier as notifier_mod
from alerts.notifier import DiscordNotifier, compose
from core.config import DEFAULTS
from db import repository as repo
from db.database import get_engine
from providers.base import FetchResult, OddsProvider, ProviderError
from providers.demo import DemoProvider
from scheduler import pipeline
from scheduler.quota import assess_quota, can_afford_extra_poll, next_reset
from scheduler.runner import build_scheduler, main_trigger, sports_near_kickoff


@pytest.fixture
def cfg(tmp_path):
    c = copy.deepcopy(DEFAULTS)
    c["database"]["url"] = f"sqlite:///{tmp_path}/test.db"
    return c


@pytest.fixture
def engine(cfg):
    return get_engine(cfg["database"]["url"])


def seeded(cfg, engine, provider):
    for sport in ("americanfootball_nfl", "americanfootball_ncaaf"):
        for fr in provider.history(sport, cfg["provider"]["markets"])[:-1]:
            repo.save_fetch(engine, fr, "demo")


def test_full_demo_cycle_finds_planted_scenarios(cfg, engine):
    prov = DemoProvider()
    seeded(cfg, engine, prov)
    res = pipeline.run_cycle(cfg, engine, prov, trigger="test")
    assert res.status == "ok" and res.rows > 0 and res.credits == 18
    nfl = res.analyses["americanfootball_nfl"]
    cfb = res.analyses["americanfootball_ncaaf"]
    assert (nfl.arbs["market"] == "h2h").any()
    assert cfb.arbs["is_middle"].any()
    assert "pinnacle" not in set(nfl.ev["book"])            # non-bettable by default
    assert (nfl.ev["fair_source"] == "pinnacle").all()
    mv = nfl.movement
    assert mv[(mv["book"] == "consensus")]["flags"].str.contains("key number 3").any()
    assert not cfb.outliers.empty
    assert res.new_opportunities                              # first time seen
    assert repo.latest_quota(engine)["remaining"] == 20000 - 18
    runs = repo.recent_runs(engine)
    assert runs.iloc[0]["status"] == "ok"


def test_repeat_cycle_does_not_realert(cfg, engine, monkeypatch):
    sent = []

    class FakeNotifier:
        name = "fake"

        def send(self, subject, body):
            sent.append((subject, body))
            return True

    monkeypatch.setattr(pipeline, "build_notifiers", lambda c: [FakeNotifier()])
    prov = DemoProvider()
    first = pipeline.run_cycle(cfg, engine, prov)
    second = pipeline.run_cycle(cfg, engine, prov)
    assert first.new_opportunities and not second.new_opportunities
    assert len(sent) == 1
    assert "arbitrage" in sent[0][0]


class FailingProvider(OddsProvider):
    name = "failing"

    def fetch_odds(self, sport, markets, commence_from=None, commence_to=None):
        if sport == "americanfootball_ncaaf":
            raise ProviderError("HTTP 500", status=500, retryable=True)
        return DemoProvider().fetch_odds(sport, markets)


def test_one_sport_failing_is_partial(cfg, engine):
    res = pipeline.run_cycle(cfg, engine, FailingProvider())
    assert res.status == "partial"
    assert "americanfootball_nfl" in res.analyses and res.errors


def test_all_failing_is_error_and_logged(cfg, engine):
    class AllFail(OddsProvider):
        name = "x"

        def fetch_odds(self, *a, **k):
            raise ProviderError("down")

    res = pipeline.run_cycle(cfg, engine, AllFail())
    assert res.status == "error"
    assert repo.recent_runs(engine).iloc[0]["status"] == "error"


def test_started_games_excluded_from_latest(cfg, engine):
    prov = DemoProvider()
    pipeline.run_cycle(cfg, engine, prov)
    later = datetime.now(timezone.utc) + timedelta(days=30)
    assert repo.latest_odds(engine, now=later).empty


# ---------- quota ----------

def test_next_reset():
    assert next_reset(datetime(2026, 11, 27, tzinfo=timezone.utc), 1) == datetime(2026, 12, 1, tzinfo=timezone.utc)
    assert next_reset(datetime(2026, 12, 15, tzinfo=timezone.utc), 1) == datetime(2027, 1, 1, tzinfo=timezone.utc)
    assert next_reset(datetime(2026, 2, 3, tzinfo=timezone.utc), 31) == datetime(2026, 2, 28, tzinfo=timezone.utc)
    assert next_reset(datetime(2026, 11, 3, tzinfo=timezone.utc), 10) == datetime(2026, 11, 10, tzinfo=timezone.utc)


def test_quota_warns_when_it_wont_last():
    now = datetime(2026, 11, 11, tzinfo=timezone.utc)  # 20 days to reset
    # 18 credits/hour * 24 * 20 = 8640 needed
    bad = assess_quota(remaining=5000, used=15000, run_cost=18, observed_24h=None, interval_minutes=60, now=now)
    assert not bad.ok and "RUN OUT" in bad.message and bad.projected_need == pytest.approx(8640)
    good = assess_quota(remaining=9000, used=11000, run_cost=18, observed_24h=None, interval_minutes=60, now=now)
    assert good.ok


def test_quota_uses_observed_rate_if_higher():
    now = datetime(2026, 11, 21, tzinfo=timezone.utc)  # 10 days
    s = assess_quota(remaining=5000, used=0, run_cost=18, observed_24h=600, interval_minutes=60, now=now)
    assert s.projected_need == pytest.approx(6000) and not s.ok


def test_can_afford_extra_poll():
    now = datetime(2026, 11, 21, tzinfo=timezone.utc)
    s = assess_quota(remaining=5000, used=0, run_cost=18, observed_24h=None, interval_minutes=60, now=now)
    assert can_afford_extra_poll(s, extra_cost=9, reserve=500)          # need 4320
    assert not can_afford_extra_poll(s, extra_cost=9, reserve=1000)


# ---------- scheduler ----------

def test_main_trigger_alignment():
    t = main_trigger(60)
    assert isinstance(t, CronTrigger)
    nxt = t.get_next_fire_time(None, datetime(2026, 11, 27, 10, 17, tzinfo=timezone.utc))
    assert (nxt.hour, nxt.minute) == (11, 0)
    assert isinstance(main_trigger(45), IntervalTrigger)
    nxt = main_trigger(120).get_next_fire_time(None, datetime(2026, 11, 27, 10, 17, tzinfo=timezone.utc))
    assert (nxt.hour, nxt.minute) == (12, 0)


def test_build_scheduler_jobs(cfg, engine):
    sched = build_scheduler(cfg, engine, DemoProvider())
    assert {j.id for j in sched.get_jobs()} == {"fetch_and_analyze", "near_kickoff", "watch_settings"}


def test_sports_near_kickoff(cfg, engine):
    prov = DemoProvider()
    pipeline.run_cycle(cfg, engine, prov)
    kick = repo.next_kickoffs(engine, datetime.now(timezone.utc))
    ncaaf_kick = kick["americanfootball_ncaaf"]
    # 1 hour before NCAAF kickoff, an hour after the last pull -> NCAAF due, NFL (days away) not
    soon = ncaaf_kick - timedelta(hours=1)
    due = sports_near_kickoff(cfg, engine, soon)
    assert "americanfootball_ncaaf" in due and "americanfootball_nfl" not in due


# ---------- alerts ----------

def test_compose_and_discord(monkeypatch):
    opps = [
        {"kind": "ev", "value": 4.0, "details": {"matchup": "A @ B", "kickoff": datetime(2026, 11, 29, 18),
                                                 "bet": "A ML", "price": "+150", "book": "DK", "fair": "+130",
                                                 "fair_source": "pinnacle", "edge_pct": 4.0, "ev_per_100": 4.0}},
        {"kind": "arb", "value": 1.5, "details": {"matchup": "A @ B", "kickoff": "x", "market": "h2h",
                                                  "profit_pct": 1.5, "summary": "...", "bankroll": 1000,
                                                  "is_middle": False}},
    ]
    subject, body = compose(opps)
    assert "1 arbitrage & 1 +EV" in subject and body.index("ARB") < body.index("+EV")

    posted = []

    class R:
        status_code = 204
        text = ""

    class Sess:
        def post(self, url, json=None, timeout=None):
            posted.append(json)
            return R()

    assert DiscordNotifier("https://discord/webhook", session=Sess()).send(subject, body)
    assert posted and posted[0]["content"].startswith("**Sports-Book")


def test_alerts_off_by_default(monkeypatch):
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://x")
    assert notifier_mod.build_notifiers(DEFAULTS) == []
    c = copy.deepcopy(DEFAULTS)
    c["alerts"]["enabled"] = True
    c["alerts"]["discord"]["enabled"] = True
    assert [n.name for n in notifier_mod.build_notifiers(c)] == ["discord"]


# ---------- update interval setting ----------

from scheduler.quota import interval_costs  # noqa: E402
from scheduler.runner import apply_interval_setting  # noqa: E402
from scheduler.settings import effective_interval, interval_options, save_interval  # noqa: E402


def test_interval_setting_defaults_saves_and_validates(cfg, engine):
    assert interval_options(cfg) == [5, 10, 15, 30, 45, 60, 120, 300]
    assert effective_interval(cfg, engine) == 60
    save_interval(cfg, engine, 15)
    assert effective_interval(cfg, engine) == 15
    with pytest.raises(ValueError):
        save_interval(cfg, engine, 7)
    repo.set_setting(engine, "interval_minutes", "999")   # stale / invalid value falls back to config
    assert effective_interval(cfg, engine) == 60


def test_running_scheduler_picks_up_new_interval(cfg, engine):
    sched = build_scheduler(cfg, engine, DemoProvider())
    assert "watch_settings" in {j.id for j in sched.get_jobs()}
    assert apply_interval_setting(cfg, engine, sched) is False          # nothing changed
    save_interval(cfg, engine, 5)
    assert apply_interval_setting(cfg, engine, sched) is True
    assert cfg["schedule"]["interval_minutes"] == 5
    trig = sched.get_job("fetch_and_analyze").trigger
    nxt = trig.get_next_fire_time(None, datetime(2026, 11, 27, 10, 17, tzinfo=timezone.utc))
    assert (nxt.hour, nxt.minute) == (10, 20)
    save_interval(cfg, engine, 45)
    apply_interval_setting(cfg, engine, sched)
    assert isinstance(sched.get_job("fetch_and_analyze").trigger, IntervalTrigger)


def test_scheduler_starts_with_saved_interval(cfg, engine):
    save_interval(cfg, engine, 10)
    build_scheduler(cfg, engine, DemoProvider())
    assert cfg["schedule"]["interval_minutes"] == 10


def test_interval_costs():
    now = datetime(2026, 11, 21, tzinfo=timezone.utc)   # 10 days to reset
    rows = {r["minutes"]: r for r in interval_costs(18, 5000, now, 1, [5, 60])}
    assert rows[60]["credits_per_day"] == 432 and rows[60]["credits_until_reset"] == 4320
    assert rows[60]["fits_quota"] is True
    assert rows[5]["credits_per_day"] == 5184 and rows[5]["fits_quota"] is False


def test_timestamps_on_every_bet(cfg, engine):
    prov = DemoProvider()
    res = pipeline.run_cycle(cfg, engine, prov)
    nfl = res.analyses["americanfootball_nfl"]
    assert nfl.ev["pulled_at"].notna().all() and nfl.ev["book_last_update"].notna().all()
    for legs in nfl.arbs["legs"]:
        assert all(lg["pulled_at"] is not None and lg["book_last_update"] is not None for lg in legs)
    assert nfl.outliers["pulled_at"].notna().all()


def test_two_and_five_hour_intervals(cfg, engine):
    from scheduler.settings import interval_label
    assert interval_options(cfg) == [5, 10, 15, 30, 45, 60, 120, 300]
    assert interval_label(120) == "2 hours" and interval_label(300) == "5 hours" and interval_label(15) == "15 minutes"
    t = datetime(2026, 11, 27, 9, 17, tzinfo=timezone.utc)
    nxt = main_trigger(120).get_next_fire_time(None, t)
    assert (nxt.hour, nxt.minute) == (10, 0)                       # even hours, on the hour
    assert isinstance(main_trigger(300), IntervalTrigger)
    sched = build_scheduler(cfg, engine, DemoProvider())
    save_interval(cfg, engine, 300)
    assert apply_interval_setting(cfg, engine, sched) and cfg["schedule"]["interval_minutes"] == 300
    rows = {r["minutes"]: r for r in interval_costs(18, 5000, datetime(2026, 11, 21, tzinfo=timezone.utc), 1, [120, 300])}
    assert rows[120]["credits_per_day"] == 216 and rows[300]["credits_per_day"] == 86
