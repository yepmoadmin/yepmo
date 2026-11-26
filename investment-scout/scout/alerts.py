"""Alerting: OPPORTUNITY / ATTENTION / RISK, ranked by importance, de-duplicated,
capped per week, and held during quiet hours. Fewer, better alerts."""
from __future__ import annotations

import uuid
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from scout.journal.store import Journal
from scout.models import Alert, AlertCategory, Recommendation, RecommendationType

CATEGORY_BASE = {AlertCategory.RISK: 70.0, AlertCategory.ATTENTION: 50.0, AlertCategory.OPPORTUNITY: 40.0}


def _mk(cat, importance, title, msg, symbol, key, now, rec_id=None) -> Alert:
    return Alert(alert_id=f"al-{uuid.uuid4().hex[:10]}", category=cat, importance=max(0, min(100, importance)),
                 title=title, message=msg, symbol=symbol, created_at=now, recommendation_id=rec_id, dedupe_key=key)


def from_recommendation(rec: Recommendation, now: datetime) -> Alert | None:
    if rec.recommendation_type != RecommendationType.BUY:
        return None
    imp = CATEGORY_BASE[AlertCategory.OPPORTUNITY] + (rec.opportunity_score - 75) * 2 + rec.evidence_quality * 10
    hold = rec.holding_period
    return _mk(AlertCategory.OPPORTUNITY, imp,
               f"Opportunity: {rec.asset_name} ({rec.ticker})",
               f"{rec.investment_thesis} Score {rec.opportunity_score:.0f}/100, confidence {rec.confidence}, "
               f"expected {rec.expected_return_pct:.1f}% vs downside {rec.estimated_downside_pct:.1f}%. Hold {hold}.",
               rec.ticker, f"opp:{rec.ticker}:{rec.investment_horizon.value}", now, rec.recommendation_id)


def position_alerts(symbol: str, price: float, stop: float | None, target: float | None, now: datetime,
                    proximity_pct: float = 3.0) -> list[Alert]:
    out = []
    if stop and price <= stop:
        out.append(_mk(AlertCategory.RISK, 90, f"Risk: {symbol} at invalidation level",
                       f"Price {price:.2f} is at/below the invalidation level {stop:.2f}. Review now.", symbol,
                       f"stop:{symbol}", now))
    elif stop and price <= stop * (1 + proximity_pct / 100):
        out.append(_mk(AlertCategory.ATTENTION, 65, f"Attention: {symbol} approaching exit level",
                       f"Price {price:.2f} within {proximity_pct}% of invalidation {stop:.2f}.", symbol, f"nearstop:{symbol}", now))
    if target and price >= target:
        out.append(_mk(AlertCategory.ATTENTION, 60, f"Attention: {symbol} reached target",
                       f"Price {price:.2f} reached target {target:.2f}. Re-score at the new price.", symbol,
                       f"target:{symbol}", now))
    return out


def thesis_change_alert(symbol: str, old_score: float, new_score: float, now: datetime, threshold: float = 10) -> Alert | None:
    if abs(new_score - old_score) < threshold:
        return None
    cat = AlertCategory.ATTENTION
    return _mk(cat, 55 + abs(new_score - old_score), f"Attention: {symbol} score changed",
               f"Score moved from {old_score:.0f} to {new_score:.0f}. The thesis may have changed.", symbol,
               f"score:{symbol}:{round(new_score)}", now)


def exposure_alerts(violations: list[str], now: datetime) -> list[Alert]:
    return [_mk(AlertCategory.RISK, 80, "Risk: portfolio limit exceeded", v, None, f"limit:{v}", now) for v in violations]


class AlertManager:
    def __init__(self, journal: Journal, weekly_cap: int = 2, quiet_hours: tuple[str, str] = ("22:00", "07:00"),
                 tz: str = "Europe/London", dedupe_hours: int = 72, opportunity_repeat_days: int = 30):
        self.j, self.cap, self.tz, self.dedupe_hours = journal, weekly_cap, ZoneInfo(tz), dedupe_hours
        self.opportunity_repeat_days = opportunity_repeat_days
        self.quiet = tuple(time.fromisoformat(t) for t in quiet_hours)

    def in_quiet_hours(self, now: datetime) -> bool:
        local = now.astimezone(self.tz).time()
        start, end = self.quiet
        return local >= start or local < end if start > end else start <= local < end

    def _recent(self, now: datetime, hours: float, kind_filter=None):
        cutoff = (now - timedelta(hours=hours)).isoformat()
        return [e for e in self.j.events("alert") if e["ts"] >= cutoff and (kind_filter is None or kind_filter(e))]

    def submit(self, alerts: list[Alert], now: datetime) -> dict:
        """Returns {'sent': [...], 'held': [...], 'suppressed': [...]} and journals sent alerts.
        RISK alerts bypass quiet hours and the weekly cap."""
        sent, held, suppressed = [], [], []
        recent_keys = {e["payload"]["dedupe_key"] for e in self._recent(now, self.dedupe_hours)}
        # The same opportunity is not re-announced for 30 days (it stays visible on the dashboard).
        recent_keys |= {e["payload"]["dedupe_key"] for e in self._recent(now, self.opportunity_repeat_days * 24,
                                                                           lambda e: e["payload"]["category"] == "OPPORTUNITY")}
        opp_this_week = len(self._recent(now, 24 * 7, lambda e: e["payload"]["category"] == "OPPORTUNITY"))
        for a in sorted(alerts, key=lambda a: -a.importance):
            if a.dedupe_key in recent_keys:
                suppressed.append((a, "duplicate"))
                continue
            if a.category != AlertCategory.RISK:
                if a.category == AlertCategory.OPPORTUNITY and opp_this_week >= self.cap:
                    suppressed.append((a, "weekly opportunity cap reached (kept for digest)"))
                    continue
                if self.in_quiet_hours(now):
                    held.append(a)
                    continue
            self.j.append("alert", a.model_dump(mode="json"), ref=a.symbol, ts=now)
            recent_keys.add(a.dedupe_key)
            if a.category == AlertCategory.OPPORTUNITY:
                opp_this_week += 1
            sent.append(a)
        return {"sent": sent, "held": held, "suppressed": suppressed}
