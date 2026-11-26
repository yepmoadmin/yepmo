# Investment Scout

An AI-assisted investment research and paper-trading platform for one UK-based
private investor. It looks for opportunities, checks the evidence, scores
them, argues for and against them through an investment council of 12 agent
roles, sizes positions under a strict risk policy, and records every decision in
a tamper-evident journal. It then tracks every call with paper money and
measures whether its calls were any good.

**It does not trade real money.** It operates in research mode only. It is not
regulated financial advice, and no return is guaranteed. WAIT and NO ACTION are
normal, valid results.

## Quick start

Python 3.11+.

```bash
cd investment-scout
pip install -r requirements.txt
cp .env.example .env              # optional: nothing is required to run the tests or demo

python -m pytest -q               # 94 tests
python -m scout.cli demo          # SIMULATED end-to-end replay (synthetic prices)
python -m scout.cli demo --db data/demo.db && SCOUT_DB_PATH=./data/demo.db python -m scout.api.server
# then open http://127.0.0.1:8000  (dashboard)  or  http://127.0.0.1:8000/api/docs  (API)
```

## Using it for real research

1. **Fill in your profile:** `config/profile.toml` (platform, holdings, drawdown tolerance, sectors to avoid).
2. **Review the risk policy:** `config/risk_policy.toml`. The defaults suit a balanced investor. See `RISK_POLICY.md`.
3. **Add market data.** Pick at least one source (details in `DATA_SOURCES.md`):
   - put daily CSVs (`date,open,high,low,close,volume`) in `data/market/<SYMBOL>.csv`, for example exports from your broker; or
   - set `STOOQ_ENABLED=true` for free daily prices (needs internet access to stooq.com).
4. **Set today's rates** in `config/macro.toml` (cash rate, gilt yield, with source links). Without these the
   system will not claim that any idea beats cash, so it will not issue BUYs.
5. **Enter your holdings** so ideas are judged against what you already own:
   ```bash
   python -m scout.cli deposit 20000
   python -m scout.cli add-holding VWRL 100 105.20 --class etf --sector diversified --country Global
   ```
6. **Edit the universe** in `config/universe.toml` (what to scan; set `watchlist = true` on favourites).
7. **Run:**
   ```bash
   python -m scout.cli scan                 # short-term scan of the universe
   python -m scout.cli scan --horizon long  # long-term (needs sourced fundamentals; see DATA_SOURCES.md)
   python -m scout.cli ask VWRL             # full pipeline on one asset
   python -m scout.cli status | scorecard | review | stress-test | providers
   ```

Schedule `python -m scout.cli scan` (for example on weekdays after the London close)
with cron or a scheduled task to get continuous monitoring. Alerts are capped at 2
opportunities a week by default and held during quiet hours. RISK alerts are always sent.

## Commands

| Command | What it does |
|---|---|
| `scan [--horizon short\|long] [--watchlist\|--portfolio]` | Research run over the universe, the watchlist or your holdings |
| `ask SYMBOL` | Full pipeline on one asset, even if the answer is "avoid" |
| `status` | Portfolio valuation, allocation, P&L |
| `scorecard` | Paper accounts vs the Shadow Index, calibration |
| `sim-buy SYMBOL AMOUNT` / `sim-sell TRADE_ID` | Your own paper trades ("Investor's Picks") |
| `my-call SYMBOL yes\|no CONF "risk"` | Log your own call in the decision journal |
| `add-lesson MISTAKE\|SUCCESS "rule"` | Add a lesson; the Bear analyst raises matching MISTAKE lessons |
| `digest` / `review` | Weekly digest / monthly review (performance, calibration, breakdowns) |
| `stress-test` | Portfolio under 2008, COVID gap, 2022 rates, 1970s inflation, recession, liquidity crisis, tech sell-off |
| `halt "reason"` / `resume` | Emergency restriction: blocks all new BUYs |
| `verify-journal` | Checks the hash chain; reports any tampering |
| `backtest SYMBOL` | Point-in-time walk-forward backtest of the short-term engine |
| `providers` | Which data sources and keys are configured (key values are never shown) |

## Optional: AI narrator

If `ANTHROPIC_API_KEY` is set, `scout.council.narrator.narrate()` can turn a recommendation into
a plain-English brief. It only sees the computed result. It has no tools and cannot change any
number or decision, and a brief that contains numbers not in the source data is rejected.
Everything else works without it.

## Docker

```bash
docker build -t investment-scout .
docker run -p 8000:8000 -e SCOUT_API_HOST=0.0.0.0 -e SCOUT_API_TOKEN=change-me -v $PWD/data:/app/data investment-scout
```

## Documents

- `ARCHITECTURE.md`: how the system fits together
- `DATA_SOURCES.md`: providers, licences, keys, freshness rules
- `RISK_POLICY.md`: investment and operational risk controls
- `DEVELOPMENT_STATUS.md`: what is built, what is next

## Regulation

Before offering this to anyone else, or deploying it commercially, take advice on UK
FCA rules (regulated investment advice, financial promotions) and UK GDPR. As built,
it is a personal research tool.
