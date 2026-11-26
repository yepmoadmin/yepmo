"""Learning engine: calibration, forecast accuracy, after-cost performance,
breakdowns by strategy/asset class, and the graduation checklist. Results
below the minimum sample size are labelled 'too early to judge'."""
from __future__ import annotations

from collections import defaultdict

import numpy as np

MIN_SAMPLE = 30


def calibration(trades: list[dict], neutral_band: float = 2.0) -> dict:
    """Groups closed trades by stated confidence (0..1) and compares with the
    actual rate of beating the benchmark. Also returns the Brier score."""
    bands: dict[str, list[int]] = defaultdict(list)
    probs, outcomes = [], []
    for t in trades:
        conf, excess = t.get("confidence"), t.get("excess_pct")
        if conf is None or excess is None:
            continue
        win = 1 if excess > neutral_band else 0
        lo = min(int(conf * 10) * 10, 90)
        bands[f"{lo}-{lo + 10}%"].append(win)
        probs.append(conf)
        outcomes.append(win)
    table = {b: {"n": len(v), "hit_rate": round(sum(v) / len(v), 3)} for b, v in sorted(bands.items())}
    brier = float(np.mean((np.array(probs) - np.array(outcomes)) ** 2)) if probs else None
    gap = None
    if probs:
        gap = abs(float(np.mean(probs)) - float(np.mean(outcomes))) * 100
    return {"bands": table, "brier": brier, "mean_confidence_gap_pts": gap, "n": len(probs),
            "status": "too early to judge" if len(probs) < MIN_SAMPLE else "ok"}


def performance(trades: list[dict]) -> dict:
    rets = np.array([t["return_pct"] for t in trades], float) / 100 if trades else np.array([])
    if len(rets) == 0:
        return {"n": 0, "status": "no closed trades"}
    excess = [t["excess_pct"] for t in trades if t.get("excess_pct") is not None]
    equity = np.cumprod(1 + rets)
    peak = np.maximum.accumulate(np.concatenate([[1.0], equity]))[1:]
    sd = rets.std(ddof=1) if len(rets) > 1 else 0.0
    downside = np.sqrt(np.mean(np.minimum(rets, 0) ** 2))
    return {"n": len(rets), "mean_return_pct": round(float(rets.mean() * 100), 2),
            "hit_rate_vs_benchmark": round(float(np.mean([e > 2.0 for e in excess])), 3) if excess else None,
            "mean_excess_pct": round(float(np.mean(excess)), 2) if excess else None,
            "per_trade_sharpe": round(float(rets.mean() / sd), 3) if sd > 0 else None,
            "per_trade_sortino": round(float(rets.mean() / downside), 3) if downside > 0 else None,
            # Drawdown of the trade sequence if each trade used the whole account
            # (a conservative upper bound; real positions are sized smaller).
            "trade_sequence_drawdown_pct": round(float((equity / peak - 1).min() * 100), 2),
            "status": "too early to judge" if len(rets) < MIN_SAMPLE else "ok"}


def breakdown(trades: list[dict], key: str) -> dict:
    groups: dict[str, list[dict]] = defaultdict(list)
    for t in trades:
        groups[str(t.get(key) or "unknown")].append(t)
    return {k: performance(v) for k, v in groups.items()}


def graduation_checklist(closed: list[dict], months_tested: float, beat_shadow_after_costs: bool,
                         max_drawdown_pct: float, tolerance_pct: float, worst5_reviewed: bool) -> dict:
    cal = calibration(closed)
    items = {
        "3+ months of testing and 30+ closed trades": months_tested >= 3 and len(closed) >= MIN_SAMPLE,
        "beat the Shadow Index after all costs": beat_shadow_after_costs,
        "largest drawdown within stated tolerance": abs(max_drawdown_pct) <= tolerance_pct,
        "calibration within ~10 points": cal["mean_confidence_gap_pts"] is not None and cal["mean_confidence_gap_pts"] <= 10,
        "investor has read post-mortems of the worst 5 trades": worst5_reviewed,
    }
    return {"items": items, "ready_for_real_money_consideration": all(items.values())}
