# Development status

_Last updated: 2026-11-26 (Phase 1)_

## Phase 1: built and tested

Checks run: `python -m pytest -q` passes 94 tests. The simulated replay (`scout demo`) runs end to end,
and every dashboard section loads with no browser errors at desktop and phone widths.

- Core schemas with provenance labels and validation of recommendations.
- Quant library: metrics, VaR/ES, regression, Monte Carlo, scenarios, sensitivity, portfolio optimisation, DCF.
- Technical indicators (no look-ahead, tested).
- Engine A (short-term) with trade plans and empirical base-rate scenarios.
- Engine B (long-term) separating quality from valuation, DCF fair-value range, scenarios.
- Transparent scoring (initial weights and thresholds as specified), missing-data penalties, evidence quality, overrides.
- Independent risk engine: sizing, exposure limits, correlation, liquidity, volatility, drawdown, stress tests, emergency halt.
- Portfolio ledger: pooled average cost, realised/unrealised P&L, dividends, cash, allocations, FX.
- Opportunity-cost engine (cash, gilts, index).
- Investment council: 11 agents plus the CIO, with disagreements recorded and Risk/Auditor vetoes final.
- Verification: freshness, cross-checks, evidence snippets, kill switches, prompt-injection flagging.
- Immutable hash-chained journal; paper trading (4 accounts); monitoring; alerts; learning and calibration.
- Walk-forward backtester with realistic fills and costs.
- CLI, FastAPI, 14-section dashboard; optional Claude narrator.

## Known limitations (be aware)

- **No live data has been fetched yet.** The build environment could not reach market-data sites. Stooq is
  implemented but untested live; keyed vendors are interfaces only.
- **Short-term UK share trades rarely pass.** Stamp duty (0.5%) plus spread and slippage use up much of a
  2-ATR trade's reward. ETFs and non-UK listings fare better. This is intended realism, not a bug.
- Scenario probabilities for long-term ideas (25/50/25) are model assumptions, labelled as such.
- The "confidence" used for calibration is the bull-case probability; it needs 30+ closed calls to mean anything.
- Simulated results prove the machinery works; they say nothing about real performance.

## Next priorities

1. Connect and live-test one price source (Stooq, or the user's broker CSV export).
2. Macro feeds: Bank of England Bank Rate, ONS CPI, DMO gilt yields, FRED.
3. Fundamentals ingestion from filings (SEC EDGAR, Companies House) with evidence snippets.
4. News/catalyst feed (treated as untrusted), earnings calendar, catalyst calendar.
5. Trend lifecycle map, second-order mapping, earnings-call language tracker (Investment Scout v3 §6).
6. Scheduled runs with push notifications; Sunday digest formatting.
7. Champion/challenger framework for weight changes; monthly spot audits of past facts.
8. Postgres migration path, if the data volume needs it.
