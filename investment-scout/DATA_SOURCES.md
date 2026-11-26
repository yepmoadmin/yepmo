# Data sources

Rule: **no data, no recommendation.** If a source is missing, stale or
inconsistent, the system downgrades or rejects. It never fills the gap with a guess.

## Status (as of this build)

| Provider | Type | Cost / licence | Key | Status |
|---|---|---|---|---|
| Local CSV (`data/market/<SYMBOL>.csv`) | Daily OHLCV, your exports | Whatever your source's licence allows (broker exports are usually personal-use) | none | **Built and tested** with fixture files |
| Stooq | Daily OHLCV (global) | Free, personal use; check stooq.com terms | none (`STOOQ_ENABLED=true`) | **Built; parsing tested with a fake client. Not tested live:** the build environment could not reach stooq.com |
| Alpha Vantage | Prices, FX, fundamentals | Free tier (rate-limited), paid tiers | `ALPHAVANTAGE_API_KEY` | Interface only (reports `configured_untested`, refuses to serve data) |
| Financial Modeling Prep | Fundamentals, filings | Free tier, paid tiers | `FMP_API_KEY` | Interface only |
| FRED (St. Louis Fed) | Rates, inflation, macro | Free | `FRED_API_KEY` | Not built; macro is entered by hand in `config/macro.toml` |
| SEC EDGAR | US filings (Tier 1) | Free; requires a descriptive User-Agent | `SEC_USER_AGENT` | Not built |
| Companies House / RNS | UK filings (Tier 1) | Free (Companies House API key) | — | Not built |
| Bank of England / ONS / DMO | Bank Rate, CPI, gilt yields | Free | none | Not built (enter values in `macro.toml` with links) |
| FCA Warning List | Scam screen | Free | none | Manual: set `on_fca_warning_list` in `universe.toml` |
| Simulated | Synthetic prices | n/a | `SCOUT_ALLOW_SIMULATED=true` | Built. Always labelled SIMULATED and never a real recommendation |
| Anthropic (optional narrator) | Plain-English briefs | Paid API | `ANTHROPIC_API_KEY` | Built; unit-tested with a fake client |

## Source tiers

| Tier | Examples | Use |
|---|---|---|
| 1 Primary | Exchange data, company filings, central banks, government statistics | Required for verified financial facts; snippet must contain the number |
| 2 Secondary | Reputable data vendors, FT/Reuters/Bloomberg | Prices, context; evidence weight 0.75 |
| 3 Industry | Trade press, analyst notes | Early signals only; cannot be a verified fact |
| 4 Unreliable | Social media, forums, promotions | Hype detector only; heavy hype counts against an idea |

## Freshness rules (`risk_policy.toml [data]`)

- Short-term: last price at most 24 business hours old (weekends excluded).
- Long-term: at most 96 business hours.
- Fundamentals: at most 200 days old; older data points are downgraded.
- Cross-source: if two providers disagree by more than 1.5% on the latest close, the idea is rejected until resolved.
- Every recommendation shows the price timestamp and its sources.

## Fundamentals for long-term analysis

Engine B needs a `Fundamentals` record: revenue, net income and FCF history,
margins, ROIC, net debt, EBITDA, shares, EPS, plus labelled judgements (moat,
management, industry growth). Every field is a `DataPoint` with its source and
label. Until a fundamentals provider is connected, these records must be
created from filings, with the exact snippet each number came from.

## Untrusted content

News, filings and web pages are data, never instructions. They are wrapped in
`<untrusted_data>` tags, length-limited, and scanned for instruction-like text
before any AI sees them.
