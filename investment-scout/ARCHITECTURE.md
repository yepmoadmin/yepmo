# Architecture

Design principle: **deterministic, tested code makes every number and every
decision; AI is optional and only explains.** A smaller system with reliable
data, sound maths and hard risk limits beats a large set of unreliable agents.

```
               config/*.toml (profile, risk policy, universe, macro)
                                   │
  data providers ──► verification ─┼─► engine A (short) / engine B (long)
  (CSV, Stooq,        freshness,   │        │ features, trade plan, DCF,
   keyed stubs,       cross-check, │        │ scenarios (empirical base rates)
   SIMULATED)         snippets,    │        ▼
                      kill switches│    scoring (transparent factors)
                                   │        ▼
                                   │    opportunity cost (cash, gilts, index)
                                   │        ▼
                                   │    RISK ENGINE (independent veto)
                                   │        ▼
                                   │    investment council (12 roles) ─► CIO decision
                                   │        ▼
                                   └─► validated Recommendation ─► journal (append-only, hash-chained)
                                                │                         │
                                         alerts (ranked,            paper trading, monitoring,
                                         capped, deduped)           learning & calibration
                                                │                         │
                                         CLI · FastAPI · dashboard ◄──────┘
```

## Modules (`scout/`)

| Module | Responsibility |
|---|---|
| `models.py` | Pydantic schemas. Every number carries a `SourceRef` (tier, time, snippet) and a `Label` (verified fact, calculated, estimate, assumption, AI forecast, unverified, SIMULATED). `Recommendation` refuses to build a BUY without risk approval, a position size, invalidation and exit rules, or sources. |
| `config.py` | `.env` and TOML loading. Refuses any mode other than `research`. |
| `data/providers.py` | Provider interface with honest status (`not_configured` / `configured_untested` / `operational`). CSV, Stooq, keyed-vendor stubs, `SimulatedProvider`, `PointInTimeProvider` (hides future bars), `ProviderChain`. |
| `verification.py` | Freshness (weekend-aware), cross-source price check, evidence-snippet rule, evidence quality, kill switches, untrusted-text wrapping and prompt-injection flagging. |
| `quant/metrics.py` | Returns, CAGR, volatility, Sharpe, Sortino, drawdown, beta, alpha, correlation, VaR (historical and parametric), expected shortfall, OLS regression. |
| `quant/simulation.py` | Monte Carlo (block bootstrap / GBM), scenario sets (probabilities must sum to 100%), sensitivity grids, long-only mean-variance optimisation. |
| `quant/valuation.py` | Two-stage DCF, reverse DCF, fair-value range, multiples, dividend cover, growth acceleration. |
| `indicators.py` | SMA/EMA, RSI, MACD, Bollinger, VWAP, ATR, support/resistance, breakouts, market structure, relative strength. No look-ahead (tested). |
| `engines/short_term.py` | Engine A: technical features, factor inputs, long-only trade plan (entry, stop, targets, R:R after costs). |
| `engines/long_term.py` | Engine B: quality vs valuation (kept separate), DCF fair-value range, bull/base/bear scenarios. |
| `base_rates.py` | Short-term scenario probabilities measured on the asset's own past (target-before-stop), shrunk towards a random-walk prior. Not invented. |
| `scoring.py` | Separate short/long weightings, missing-data penalties, evidence multiplier (can only lower), risk overrides, thresholds 85/75/65, model and weights versions. |
| `costs.py` | Spread, slippage, commission, 0.5% UK stamp duty (shares/REITs on LSE), FX fees. |
| `opportunity_cost.py` | Risk-adjusted comparison with cash, gilts and a global index. Can conclude "do nothing". |
| `risk/engine.py` | Position sizing (min over risk budget, position cap, cash reserve, volatility, liquidity, asset-class and sector headroom, correlation), drawdown halt, emergency halt, stress scenarios, gap/slippage allowance. |
| `council/agents.py` | 11 specialist agents plus the CIO, each with its own instructions, permitted tools and `AgentOpinion` output. The CIO records disagreements and cannot override a Risk or Auditor veto. |
| `council/narrator.py` | Optional Claude brief writer, with no tools, no secrets and a check against invented numbers. |
| `pipeline.py` | Orchestrates one evaluation and returns a validated `Recommendation` or an explained NO ACTION / AVOID. |
| `scanner.py` | Scheduled, user, watchlist, portfolio and event-triggered scans; ranking; thesis-change alerts. |
| `alerts.py` | OPPORTUNITY / ATTENTION / RISK, importance ranking, dedupe, weekly cap, quiet hours (RISK bypasses both). |
| `journal/store.py` | SQLite event log. Append-only via triggers, SHA-256 hash chain, versioned migrations. |
| `journal/paper.py` | Paper accounts: auto-follow, investor's picks, shadow index, ghost (near-misses). Look-ahead blocked; delisting counts as total loss. |
| `journal/learning.py` | Calibration (bands, Brier score), after-cost performance, breakdowns, graduation checklist. |
| `monitor.py` | "Monitor first": fill queued paper orders at the next price, check stops, targets and horizons, close trades, raise alerts. |
| `backtest.py` | Walk-forward, next-bar-open fills, gap-through-stop fills at the open, costs, benchmark. |
| `demo.py` | SIMULATED end-to-end replay. |
| `api/server.py`, `dashboard/index.html` | FastAPI and a dependency-free dashboard with 14 sections. All text is inserted with `textContent`. |
| `cli.py` | Command line matching the Investment Scout commands. |

## Technology choices (and why)

- **Python, FastAPI, Pydantic, NumPy, pandas, SciPy**, as recommended. All free.
- **SQLite instead of PostgreSQL/TimescaleDB for now.** It is one file, needs no server, and costs nothing.
  The journal is a single append-only table behind a small `Journal` class, so it can move to Postgres
  (where the same triggers work) when data volume needs it.
- **No Redis yet.** One process, one user; scans run in seconds.
- **The dashboard is one static HTML file instead of Next.js.** There is no build step and no Node
  toolchain to maintain. The API is the stable contract, so a React/Next front end can replace the page later.
- **Rule-based council instead of LangGraph.** The agents' decisions must be reproducible and testable, and an
  LLM must never be able to bypass risk controls. Each agent is an `AgentSpec` (instructions, permitted tools,
  run function), so an LLM-backed agent can be dropped in behind the same output schema.

## Adding an asset class

Add it to `AssetClass`, give it an exposure limit in `risk_policy.toml`, a default spread in `costs.py`
and shocks in `STRESS_SCENARIOS`. Missing limits are rejected by the risk engine, so new classes fail safe.

## Mapping to the Investment Scout prompt (v3)

Lifecycle stages, the 8-factor trend rubric, earnings-call trackers and VC/patent scans need research data
feeds that are not yet connected; they are listed in `DEVELOPMENT_STATUS.md`. Already built: source tiers,
the evidence snippet rule, the four checks (source, cross-check, maths in code, independent auditor),
kill switches, the bull ≥ 2× bear gate (long-term), coaching decision journal, lessons, simulator accounts
(auto-follow, picks, shadow index, ghost), honesty rules, calibration, graduation checklist, stress tests,
alert caps and quiet hours.
