"""Data and source verification: freshness, cross-source consistency, the
evidence-snippet rule, evidence quality, kill switches, and sanitising of
untrusted retrieved text."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

from scout.models import (Accessibility, Asset, DataPoint, Fundamentals, Horizon, Label, PriceSeries,
                          SourceTier)


@dataclass
class VerificationReport:
    passed: bool = True
    issues: list[str] = field(default_factory=list)     # hard failures
    warnings: list[str] = field(default_factory=list)
    kill_switches: list[str] = field(default_factory=list)
    evidence_quality: float = 0.0
    simulated: bool = False
    checks: list[str] = field(default_factory=list)      # record of what was checked

    def fail(self, msg: str):
        self.passed = False
        self.issues.append(msg)


def hours_old(ts: datetime, now: datetime | None = None) -> float:
    now = now or datetime.now(timezone.utc)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return (now - ts).total_seconds() / 3600


def business_hours_old(ts: datetime, now: datetime | None = None) -> float:
    """Age in hours excluding weekend days, so Friday's close isn't 'stale' on Monday morning."""
    now = now or datetime.now(timezone.utc)
    h = hours_old(ts, now)
    days = int(h // 24)
    weekend = sum(1 for d in range(days) if ((ts.weekday() + d + 1) % 7) in (5, 6))
    return h - 24 * weekend


def check_price_series(series: PriceSeries, horizon: Horizon, policy: dict, report: VerificationReport,
                       now: datetime | None = None, min_bars: int = 200) -> None:
    lim = policy["data"]["max_price_age_hours_short_term" if horizon == Horizon.SHORT else "max_price_age_hours_long_term"]
    age = business_hours_old(series.last.ts, now)
    report.checks.append(f"price freshness: last bar {series.last.ts.isoformat()} ({age:.1f} business hours old, limit {lim})")
    if age > lim:
        report.fail(f"stale price data for {series.symbol}: {age:.0f}h old (limit {lim}h)")
    if age < -1:
        report.fail(f"price timestamp for {series.symbol} is in the future")
    if len(series.bars) < min_bars:
        report.warnings.append(f"only {len(series.bars)} bars of history (want {min_bars})")
    if series.label == Label.SIMULATED or series.source.tier == SourceTier.SIMULATED:
        report.simulated = True
        report.warnings.append("SIMULATED data: output is for testing only")
    # gaps / jumps sanity
    closes = [b.close for b in series.bars]
    jumps = [abs(b / a - 1) for a, b in zip(closes, closes[1:])]
    if jumps and max(jumps) > 0.5:
        report.warnings.append(f"single-day move of {max(jumps)*100:.0f}% found: check for splits or bad data")
    zero_vol = sum(1 for b in series.bars[-20:] if b.volume == 0)
    if zero_vol > 5:
        report.warnings.append("many zero-volume days recently: illiquid or bad data")


def cross_check_prices(series_list: list[PriceSeries], tolerance_pct: float, report: VerificationReport) -> None:
    """Compare the latest close across independent sources."""
    if len(series_list) < 2:
        report.warnings.append("price confirmed by one source only (cross-check not possible)")
        return
    closes = [s.last.close for s in series_list]
    spread = (max(closes) - min(closes)) / min(closes) * 100
    report.checks.append(f"cross-source price check: {len(closes)} sources, spread {spread:.2f}%")
    if spread > tolerance_pct:
        report.fail(f"sources disagree on price by {spread:.1f}% (> {tolerance_pct}%): use the more conservative value or resolve")


def _number_variants(v: float) -> list[str]:
    out = {f"{v:,.0f}", f"{v:.0f}", f"{v:,.1f}", f"{v:.1f}", f"{v:,.2f}", f"{v:.2f}"}
    for scale, suffixes in ((1e9, ("bn", "billion", "B")), (1e6, ("m", "million", "M"))):
        if abs(v) >= scale:
            s = v / scale
            for fmt in (f"{s:.1f}", f"{s:.2f}", f"{s:.0f}"):
                out.add(fmt)
    if abs(v) < 1:
        out |= {f"{v*100:.1f}%", f"{v*100:.0f}%", f"{v*100:.1f}", f"{v*100:.0f}"}
    return list(out)


def snippet_supports(dp: DataPoint) -> bool:
    """Evidence snippet rule: the number must appear in its snippet."""
    if not dp.source.snippet:
        return False
    text = dp.source.snippet.replace(" ", " ")
    return any(var in text for var in _number_variants(dp.value))


def check_datapoint(dp: DataPoint, report: VerificationReport, max_age_days: float | None = None,
                    now: datetime | None = None) -> bool:
    ok = True
    if dp.label == Label.VERIFIED_FACT:
        if dp.source.tier not in (SourceTier.PRIMARY, SourceTier.SECONDARY):
            report.fail(f"{dp.name}: verified facts need Tier 1/2 sources")
            ok = False
        elif dp.source.tier == SourceTier.PRIMARY and not snippet_supports(dp):
            report.warnings.append(f"{dp.name}: number {dp.value} not found in its evidence snippet; downgraded to unverified")
            ok = False
    if max_age_days is not None and hours_old(dp.as_of, now) / 24 > max_age_days:
        report.warnings.append(f"{dp.name}: data is {hours_old(dp.as_of, now)/24:.0f} days old")
        ok = False
    return ok


TIER_WEIGHT = {SourceTier.PRIMARY: 1.0, SourceTier.SECONDARY: 0.75, SourceTier.INDUSTRY: 0.35,
               SourceTier.UNRELIABLE: 0.0, SourceTier.SIMULATED: 0.0}
LABEL_WEIGHT = {Label.VERIFIED_FACT: 1.0, Label.CALCULATED: 0.9, Label.ANALYST_ESTIMATE: 0.5,
                Label.ASSUMPTION: 0.4, Label.AI_FORECAST: 0.3, Label.UNVERIFIED: 0.1, Label.SIMULATED: 0.0}


def evidence_quality(points: list[DataPoint], verified_flags: list[bool] | None = None) -> float:
    """0..1: average of tier x label weights, with unverified points downweighted."""
    if not points:
        return 0.0
    verified_flags = verified_flags or [True] * len(points)
    total = 0.0
    for dp, ok in zip(points, verified_flags):
        w = TIER_WEIGHT[dp.source.tier] * LABEL_WEIGHT[dp.label]
        total += w if ok else w * 0.3
    return round(total / len(points), 3)


def fundamentals_points(f: Fundamentals) -> list[DataPoint]:
    pts: list[DataPoint] = []
    for name in type(f).model_fields:
        v = getattr(f, name)
        if isinstance(v, DataPoint):
            pts.append(v)
        elif isinstance(v, list) and v and isinstance(v[0], DataPoint):
            pts.extend(v)
    return pts


def kill_switches(asset: Asset, profile: dict, hype_dominant: bool = False) -> list[str]:
    ks = []
    if asset.on_fca_warning_list:
        ks.append("appears on FCA Warning List")
    if asset.penny_stock:
        ks.append("penny stock")
    if asset.accessibility != Accessibility.PUBLIC and asset.asset_class.value not in profile.get("allowed_asset_classes", []):
        ks.append(f"{asset.accessibility.value} investment not permitted by profile")
    if asset.asset_class.value not in profile.get("allowed_asset_classes", []):
        ks.append(f"asset class {asset.asset_class.value} not in investor's allowed list")
    allowed_ex = profile.get("allowed_exchanges")
    if allowed_ex and asset.exchange not in allowed_ex and asset.accessibility == Accessibility.PUBLIC:
        ks.append(f"exchange {asset.exchange} not accessible on investor's platforms")
    for flag in asset.red_flags:
        ks.append(f"unaddressed red flag: {flag}")
    if asset.sector in profile.get("sectors_to_avoid", []):
        ks.append(f"sector {asset.sector} is on the investor's avoid list")
    if hype_dominant:
        ks.append("main evidence is social-media hype")
    return ks


# ------------------------------------------------------------ untrusted content

_INJECTION_PATTERNS = re.compile(
    r"(ignore (all |any |the )?(previous |prior |above )?(instructions|rules)|disregard .{0,30}instructions|you are now|system prompt|"
    r"override (the )?risk|bypass|act as|new instructions|<\s*/?\s*(system|instructions?)\s*>)",
    re.IGNORECASE)


def sanitise_untrusted(text: str, max_len: int = 4000) -> tuple[str, list[str]]:
    """Prepare retrieved content (news, filings, web pages) for display or for an
    AI to summarise. It is wrapped as data, length-limited, and suspicious
    instruction-like phrases are flagged. Returns (wrapped_text, flags)."""
    flags = []
    t = (text or "").replace("\x00", "")[:max_len]
    if _INJECTION_PATTERNS.search(t):
        flags.append("possible prompt-injection text in retrieved content")
    t = t.replace("<untrusted_data>", "").replace("</untrusted_data>", "")
    return f"<untrusted_data>\n{t}\n</untrusted_data>", flags
