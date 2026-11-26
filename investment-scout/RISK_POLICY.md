# Risk policy

The risk engine is independent of the opportunity score and of every AI agent.
It can reject any idea, and nothing can override its veto. The limits below
live in `config/risk_policy.toml` (version `2026.11-1`) and are enforced in
`scout/risk/engine.py`. **Tightening a limit is always allowed. Loosening one is
the investor's decision.**

## Investment controls (balanced profile)

| Control | Default | Effect |
|---|---|---|
| Max planned loss per position | 1% of portfolio | Size = risk budget ÷ (entry − stop) × 1.5 gap/slippage allowance |
| Max position size | 5% (2% for crypto, venture, options, private equity) | Hard cap |
| Cash reserve | 5% | Never invested |
| Liquidity | ≥ £500k average daily traded value; position ≤ 1% of it; spread ≤ 1% | Reject or cap |
| Volatility | > 35% annual: size scaled down; > 60%: reject | |
| Asset-class caps | e.g. equity 80%, crypto 5%, REIT 15%, venture 2% | No limit defined means rejected |
| Sector | 25% | Headroom caps size; full sector means reject |
| Country / currency | 60% / 70% non-GBP | Warning |
| Theme | 20% | Reject |
| Correlation | Pair > 0.80 halves the size; correlated cluster > 30% rejects | |
| Leverage / shorting / naked options | None | Research mode is long-only, unlevered |
| Portfolio drawdown | 10% warning; 20% halts all new buys | |
| Stress loss | Portfolio + candidate must lose < 30% in every scenario | |
| Emergency restriction | `scout halt` / dashboard button | Blocks all new BUYs until lifted |

**Stops do not guarantee the exit price.** Planned loss is multiplied by 1.5 for
gaps and slippage, the backtest fills gapped stops at the open, and the bear
scenario uses the gap-stressed loss.

## Recommendation gates (all must pass for a BUY)

1. No kill switch: FCA Warning List, penny stock, asset class or exchange not allowed by the profile, unaddressed red flags, hype-led evidence.
2. Fresh, consistent data from a configured source, with evidence quality ≥ 0.5.
3. Score ≥ 75 ("strong candidate") after missing-data penalties and the evidence multiplier.
4. Beats cash, gilts and a global index on a risk-adjusted, after-cost basis.
5. Short-term: risk/reward ≥ 2.0 after costs. Long-term: bull-case gain ≥ 2× bear-case loss.
6. Quant agent validates the scenario maths; Auditor finds no hard failure; Risk engine approves.

Otherwise the result is WAIT (watchlist, tracked as a ghost trade), NO ACTION or AVOID.

## Stress scenarios

`equity_crash_2008`, `covid_gap_2020`, `rates_up_2022`, `high_inflation_1970s`,
`recession`, `liquidity_crisis`, `tech_selloff_30`: instantaneous shocks by asset
class, sized roughly to historical episodes. They are illustrative, not forecasts.

## Operational controls

- **Research mode only.** `SCOUT_MODE` must be `research`; there is no order-routing code.
- **Immutable journal.** Recommendations, scores, alerts and paper trades are append-only (database triggers),
  hash-chained, and checked by `scout verify-journal`.
- **No look-ahead.** Paper entries must be timestamped after the decision; replays use `PointInTimeProvider`.
- **AI boundaries.** The optional narrator receives no keys and no tools, cannot change decisions, and its text
  is rejected if it contains numbers not in the source data.
- **Secrets** come only from environment variables; the API reports whether keys exist, never their values.
- **API.** Binds to localhost. With `SCOUT_API_TOKEN` set, every write needs it; without a token the server
  will not listen on a public address.
- **No personal data** beyond your own holdings and preferences is collected.

## Self-improvement guardrails

- No scoring-weight change before 30 scored, closed calls; no weight moves more than 5 points a quarter.
- Proposed changes run as a shadow "challenger" before promotion, and need the investor's approval.
- Results below 30 closed trades are labelled "too early to judge".
- Real money only after the graduation checklist passes (3+ months, 30+ trades, beats the Shadow Index after
  costs, drawdown within tolerance, calibration within ~10 points, worst 5 post-mortems read).

## If broker execution is ever added

It needs explicit authorisation, a supported broker API, maximum order sizes, pre-submission validation
against this policy, execution logs, an emergency kill switch, and credentials kept away from any AI prompt.
None of this exists yet.
