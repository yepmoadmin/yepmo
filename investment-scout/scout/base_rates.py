"""Empirical base rates for scenario probabilities.

Instead of inventing probabilities, the short-term engine measures, on the
asset's own past (only data before the decision date), how often a move of
+target% came before -stop% within the holding window. With few samples the
estimate is shrunk towards the random-walk prior stop/(stop+target)."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass
class BaseRate:
    p_target: float
    p_stop: float
    p_neither: float
    neither_median_return: float
    samples: int
    prior_weight: float
    note: str


def target_before_stop(close, high, low, target_pct: float, stop_pct: float, window: int,
                       step: int = 3, prior_strength: int = 30) -> BaseRate:
    c, h, l = (np.asarray(a, float) for a in (close, high, low))
    hits_t = hits_s = neither = 0
    neither_rets = []
    last_start = len(c) - window - 1
    for i in range(0, max(last_start, 0), step):
        entry = c[i]
        up, dn = entry * (1 + target_pct), entry * (1 - stop_pct)
        outcome = None
        for k in range(i + 1, i + 1 + window):
            if l[k] <= dn:        # conservative: if both touched on the same bar, count the stop
                outcome = "s"
                break
            if h[k] >= up:
                outcome = "t"
                break
        if outcome == "t":
            hits_t += 1
        elif outcome == "s":
            hits_s += 1
        else:
            neither += 1
            neither_rets.append(c[i + window] / entry - 1)
    n = hits_t + hits_s + neither
    prior_t = stop_pct / (stop_pct + target_pct)   # driftless random walk
    prior = np.array([prior_t * 0.8, (1 - prior_t) * 0.8, 0.2])
    obs = np.array([hits_t, hits_s, neither], float)
    post = (obs + prior * prior_strength) / (n + prior_strength)
    w = prior_strength / (n + prior_strength)
    return BaseRate(float(post[0]), float(post[1]), float(post[2]),
                    float(np.median(neither_rets)) if neither_rets else 0.0, n, round(w, 3),
                    f"Empirical on {n} past windows of {window} bars, shrunk towards random-walk prior (weight {w:.2f}). "
                    "Past frequencies may not repeat.")
