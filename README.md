# Sports-Book: NFL & NCAAF line shopping, +EV and arbitrage finder

This app pulls NFL and college football odds from [The Odds API](https://the-odds-api.com) every hour.
It stores every snapshot in SQLite and then finds:

- **Best line** per game, market and side. It compares the number first (+3.5 beats +3), then the price, and shows how much better the best line is than the market average.
- **No-vig fair odds.** Pinnacle is the sharp baseline. When Pinnacle doesn't offer a number, the app uses the median of every book's de-vigged price at that same number.
- **+EV bets**: prices that beat the fair odds, with edge % and EV per $100. The threshold is configurable (default 2%).
- **Arbitrage**: the best prices on both sides from different books that add up to less than 100% implied probability. It shows the stake split for your bankroll. It also catches cross-line arbs such as *Over 51.5 / Under 52.5*, which are middles.
- **Line movement** since open and over the last 1, 6 and 24 hours. It flags big moves and NFL key-number crosses (3 and 7).
- **Outliers**: books far off consensus or not updated recently, which are often stale lines.

A Streamlit dashboard shows all of this. Optional Discord or email alerts (off by default) fire for new +EV bets and arbs. The same opportunity never alerts twice.

## Setup

```bash
git clone <this repo> && cd Sports-Book
```

```bash
python3 -m venv .venv && source .venv/bin/activate
```

```bash
pip install -r requirements.txt
```

```bash
cp .env.example .env    # then put your key in ODDS_API_KEY
```

### Try it without spending credits

```bash
python main.py --demo --once
```

```bash
streamlit run dashboard/app.py -- --demo
```

`--demo` replays the saved sample snapshots in `data/sample/`. They are time-shifted so the games are always upcoming, and they go into a separate `data/demo.db`. The sample data contains a planted moneyline arb, a total middle, +EV lines, a stale Fanatics line and a key-number move, so every panel has something to show. To regenerate the samples, run `python scripts/generate_sample_data.py`.

### Real data

```bash
python main.py --once                 # single fetch + analysis, prints a report
```

```bash
python main.py                        # scheduler: runs now, then every hour on the hour
```

```bash
streamlit run dashboard/app.py        # http://localhost:8501
```

Limit a run to one sport with `--sport nfl` or `--sport ncaaf`. Change the update interval with `--set-interval 15` (see below). Use `--config other.yaml` to load a different config file.

## API credits (read this)

The Odds API charges **markets × regions** credits per call. The default setup makes two calls per sport:

| call | parameters | credits |
|---|---|---|
| US books | `regions=us,us2`, 3 markets | 6 |
| Pinnacle (sharp reference) | `bookmakers=pinnacle`, 3 markets | 3 |

That is **9 credits per sport per pull**, so 18 per hourly run for NFL and NCAAF. Over a month that comes to about 432 a day and about 13,000 in total, which fits the 20K plan but not the free 500 tier. Each run logs `x-requests-remaining` and `x-requests-used` and projects usage until `quota.reset_day_of_month`. When the remaining credits won't last, it logs a `QUOTA WILL RUN OUT` warning and suggests an interval that would fit.

To use fewer credits:

- Raise `schedule.interval_minutes` (120 means every 2 hours, on the hour).
- Disable a sport in `config.yaml`.
- Replace `regions` with an explicit `bookmakers:` list. Up to 10 books cost the same as one region.
- Drop a market.

The near-kickoff poller (every 20 minutes within 3 hours of a kickoff) runs only when the remaining credits still cover the regular schedule plus `min_quota_reserve`. It finds kickoff times in the local DB, which costs no credits.

## Week-to-week line log and game lookup

Every pull is kept. In `sports-apis`, `export_data.py` writes each pull to `data/odds_log/odds_<sport>_<UTC time>.csv.gz`, which is never overwritten. Import the whole folder (pulls already imported are skipped):

```bash
python scripts/import_odds_csv.py ../sports-apis/data/odds_log
```

Pregame lines for games that have since kicked off are kept, so the history covers every game. The web export writes `games.csv` (every logged game, with its football week, Tuesday to Monday) and `line_log.csv`. The line log records each book's opening line, every change and the latest line, plus the consensus. The web page's **Game lookup** tab searches these: pick a game to see every book's spread, total and moneyline (now and at open) and charts of how each moved.

## Hosted web dashboard

The web dashboard shows live data only. It stays empty until you load an export from your own machine. The local dashboard also shows live data only; it never falls back to the sample data on its own (pass `-- --demo` to view the samples on purpose).

A shareable web version of the dashboard reads CSV exports from the database. To refresh it with your own data, run:

```bash
python scripts/export_dashboard_data.py --out exports/
```

Then replace each file under the same name in the web dashboard's Sources panel. Add `--demo` to export the sample data instead.

## Buy & cash out (lines as stocks)

The **Buy / cash out** tab in the local dashboard (and the **Buy & cash out** section of the web page) treats each side like a stock:

- **Price** is the implied probability at the best book you can bet.
- **Fair value** is the no-vig probability: Pinnacle's, or the consensus.
- **Discount** is the edge.
- **Trend** is how far the market moved against the side over 1, 6 and 24 hours, in implied-% points. A spread or total moving a point counts as 3 points. Pinnacle's 6-hour move is shown too.

**When to buy:**

- **BUY NOW:** below fair value and the price is rising, the sharp book is moving toward it, or kickoff is within 6 hours.
- **BUY:** below fair value with no rush.
- **WATCH:** within 1.5% of fair value and getting cheaper.
- **AVOID:** no edge.

**When to cash out:** log a bet you placed, and the app values it like a position you hold:

- **Value now:** what the ticket is worth at today's fair odds.
- **CLV:** whether you beat the market.
- **Lockable profit:** what you'd guarantee by hedging at the best covering opposite price.

The signal is **CASH OUT** when a profit is lockable and the line has started moving back against you, or kickoff is within an hour. It's **HOLD** while the ticket is worth more than you paid, and **HOLD (UNDERWATER)** when the line moved against you. Sportsbooks' own cash-out offers aren't in the odds feed, so this is the hedge-based equivalent, and it covers pregame only. The thresholds are under `analysis.timing` in `config.yaml`.

## Changing how often odds update

You can pick 5, 10, 15, 30, 45 or 60 minutes, or every 2 or 5 hours. There are two ways to change it:

- In the local dashboard, open the **Settings** tab, choose an interval and press **Save**. The tab also shows how many API credits each choice uses per day and until your quota resets.
- From the command line:

```bash
python main.py --set-interval 15
```

Give the interval in minutes, so use `120` for 2 hours and `300` for 5 hours.

The choice is saved in the database, and a running scheduler switches within a minute with no restart. Intervals that divide the hour run on the clock (every 5 minutes means :00, :05, :10 and so on). Every 2 hours runs on even hours. Intervals of 45 minutes and 5 hours run at that spacing from when they were set. `schedule.interval_minutes` in `config.yaml` is only the default until you choose one.

Every line in the dashboards shows when it was pulled. The +EV, arbitrage and outlier tables also show when the book itself last updated the line.

## Configuration (`config.yaml`)

Main settings:

- `schedule.interval_minutes` and `schedule.near_kickoff.*`
- `analysis.max_underdog_price` (default `1500`): prices longer than +1500 never count as +EV or get a buy signal, because no-vig fair odds overstate long shots.
- `analysis.min_edge_pct`, `analysis.bankroll`, `analysis.sharp_book`, `analysis.non_bettable_books`. Pinnacle is used for fair odds but hidden from bet suggestions.
- `analysis.devig_method`: `multiplicative`, `additive` or `power`
- `analysis.outliers.*` and `analysis.movement.*`, including key numbers per sport
- `alerts.enabled` (master switch), plus `alerts.discord.enabled` and `alerts.email.enabled`. The webhook URL and SMTP settings go in `.env`.
- `dashboard.timezone`

NCAAF conferences come from `data/ncaaf_conferences.yaml`, which uses the 2026 alignment. Edit it if teams realign.

## How the math works

- Decimal odds: +150 → 2.50 and −110 → 1.909. Implied probability is 1/decimal.
- No-vig: the multiplicative method divides each side's implied probability by the total. For example, −150/+130 gives 0.600/0.435, which normalizes to 58.0%/42.0%.
- Spreads and totals are compared only at the **same number**. The fair probability for *Team +3.5* comes from a de-vigged +3.5/−3.5 market.
- Edge = fair_prob × decimal − 1. EV per $100 = edge × 100. For example, +150 with a true 45% chance has an EV of $12.50.
- Arb: when Σ 1/decimalᵢ < 1, profit = 1/Σ − 1 and stakeᵢ = bankroll × (1/decimalᵢ)/Σ. For example, +110/+105 gives a 3.73% profit.
- Arbs on spreads and totals use any pair of opposite sides that covers every score (away line ≥ −home line, Over ≤ Under). If the numbers differ, the bet is also a middle.

## Tests

```bash
pytest -q
```

The tests cover the odds math, using known values for conversions, implied probability, vig removal, EV, Kelly and arbitrage. They also cover the analysis modules (best line, fair odds, EV, arbs, movement, key numbers, outliers), provider parsing, retry and backoff, quota projection, the scheduler triggers, alert de-duplication, and a full demo pipeline run.

## Run in the background

### Docker Compose

```bash
docker compose up -d --build
```

This starts two services, `scheduler` and `dashboard`. The dashboard is at http://localhost:8501. `./data` (the DB) and `./logs` are mounted from the host, and the key is read from `.env`.

```bash
docker compose logs -f scheduler
```

### systemd

Edit `User` and the paths in `deploy/systemd/*.service`, then:

```bash
sudo cp deploy/systemd/sportsbook-*.service /etc/systemd/system/
```

```bash
sudo systemctl daemon-reload && sudo systemctl enable --now sportsbook-scheduler sportsbook-dashboard
```

```bash
journalctl -u sportsbook-scheduler -f
```

Logs are also written to `logs/sportsbook.log`, which rotates at 5 MB and keeps 5 files.

## Project layout

```
main.py                CLI: scheduler (default) | --once | --demo
config.yaml, .env      settings / secrets
providers/             OddsProvider interface, The Odds API, demo replay, HTTP retry/backoff
db/                    SQLAlchemy models (games, odds_snapshots, api_usage, run_log, opportunities)
analysis/              odds_math, fair odds, best lines, EV, arbitrage, movement, outliers, report
scheduler/             pipeline (fetch → store → quota → analyze → alert), quota projection, APScheduler runner
alerts/                Discord / email notifiers
dashboard/app.py       Streamlit UI
data/                  sample JSON, NCAAF conference map, SQLite DBs
deploy/systemd/        service units;  Dockerfile + docker-compose.yml at the root
tests/                 pytest suite
```

### Adding a book

To request a book outside the `us`/`us2` regions, add its Odds API key to `provider.extra_bookmakers` in `config.yaml`. Underdog (`underdog`) is there by default. These books are requested in the same call as Pinnacle, so up to 10 of them add no credits. A book only appears in the comparisons if the API returns moneyline, spread or total prices for it. The Odds API lists Underdog under its DFS region, which mostly carries player props, so each run logs when Underdog comes back with no game lines.

### Swapping odds providers

Subclass `providers.base.OddsProvider` and implement `fetch_odds(sport, markets, commence_from, commence_to)`. It must return a `FetchResult` of normalized `OddsRecord` rows (American prices; drop games that have already started) and quota info if the provider has any. Then register the new class in `providers/factory.py` and set `provider.name` in `config.yaml`. Nothing else needs to change.

## Caveats

- Odds change fast. Confirm prices before betting. Books limit accounts that consistently bet +EV or arbs.
- Edges above `max_edge_pct` (25%) are flagged *suspicious*. These are usually bad data or a stale line.
- Check that sports betting is legal where you are. This tool is for information only.
