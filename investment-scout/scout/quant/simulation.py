"""Monte Carlo, scenario, sensitivity and portfolio optimisation tools."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.optimize import minimize

from scout.models import Scenario, ScenarioSet


@dataclass
class MonteCarloResult:
    paths: int
    horizon_periods: int
    method: str
    seed: int
    mean_return: float
    median_return: float
    p05: float
    p95: float
    prob_loss: float
    prob_loss_gt_20: float
    expected_max_drawdown: float
    note: str = "Simulated distribution from historical returns. Not a forecast; history may not repeat."


def monte_carlo(returns, horizon_periods: int, paths: int = 10000, method: str = "bootstrap",
                seed: int = 7, block: int = 5) -> MonteCarloResult:
    """Simulate cumulative returns.
    bootstrap: stationary block bootstrap of historical returns (keeps fat tails / clustering).
    gbm: geometric Brownian motion fitted to log-return mean/sd."""
    r = np.asarray(returns, dtype=float)
    if len(r) < 20:
        raise ValueError("need at least 20 historical returns")
    rng = np.random.default_rng(seed)
    if method == "bootstrap":
        n = len(r)
        idx = np.empty((paths, horizon_periods), dtype=int)
        starts = rng.integers(0, n, size=(paths, (horizon_periods // block) + 1))
        for j in range(starts.shape[1]):
            for k in range(block):
                col = j * block + k
                if col >= horizon_periods:
                    break
                idx[:, col] = (starts[:, j] + k) % n
        sims = r[idx]
    elif method == "gbm":
        lr = np.log1p(r)
        mu, sd = lr.mean(), lr.std(ddof=1)
        sims = np.expm1(rng.normal(mu, sd, size=(paths, horizon_periods)))
    else:
        raise ValueError("method must be bootstrap or gbm")
    wealth = np.cumprod(1 + sims, axis=1)
    final = wealth[:, -1] - 1
    running_max = np.maximum.accumulate(np.concatenate([np.ones((paths, 1)), wealth], axis=1), axis=1)[:, 1:]
    mdd = (wealth / running_max - 1).min(axis=1)
    return MonteCarloResult(
        paths=paths, horizon_periods=horizon_periods, method=method, seed=seed,
        mean_return=float(final.mean()), median_return=float(np.median(final)),
        p05=float(np.quantile(final, 0.05)), p95=float(np.quantile(final, 0.95)),
        prob_loss=float((final < 0).mean()), prob_loss_gt_20=float((final < -0.2).mean()),
        expected_max_drawdown=float(mdd.mean()),
    )


def build_scenarios(bull: tuple[float, float], base: tuple[float, float], bear: tuple[float, float],
                    horizon_months: float, assumptions: dict[str, list[str]],
                    evidence: dict[str, list[str]] | None = None) -> ScenarioSet:
    """(probability, return_pct) per case. Validates probabilities sum to 1."""
    evidence = evidence or {}
    sc = [Scenario(name=n, probability=p, return_pct=ret, horizon_months=horizon_months,
                   assumptions=assumptions.get(n, []), evidence=evidence.get(n, []))
          for n, (p, ret) in (("bull", bull), ("base", base), ("bear", bear))]
    return ScenarioSet(scenarios=sc)


def annualise_pct(return_pct: float, horizon_months: float) -> float:
    g = 1 + return_pct / 100
    if g <= 0:
        return -100.0
    return (g ** (12 / horizon_months) - 1) * 100


def sensitivity_grid(func, base_kwargs: dict, param_a: str, values_a, param_b: str, values_b) -> np.ndarray:
    """Evaluate func over a 2-D grid of two parameters (e.g. DCF discount rate x growth)."""
    grid = np.empty((len(values_a), len(values_b)))
    for i, a in enumerate(values_a):
        for j, b in enumerate(values_b):
            kw = dict(base_kwargs)
            kw[param_a], kw[param_b] = a, b
            grid[i, j] = func(**kw)
    return grid


# ---------------------------------------------------------------- portfolio optimisation

@dataclass
class OptimisationResult:
    weights: np.ndarray
    expected_return: float
    volatility: float
    sharpe: float
    method: str


def _portfolio_stats(w, mu, cov, rf):
    ret = float(w @ mu)
    vol = float(np.sqrt(w @ cov @ w))
    return ret, vol, (ret - rf) / vol if vol > 0 else float("nan")


def optimise_portfolio(mu, cov, method: str = "max_sharpe", rf: float = 0.0,
                       max_weight: float = 1.0, min_weight: float = 0.0) -> OptimisationResult:
    """Long-only mean-variance optimisation with per-asset weight caps.
    mu: annual expected returns, cov: annual covariance.
    Note: mean-variance is very sensitive to `mu` errors; prefer min_variance or
    shrunk inputs when expected returns are uncertain."""
    mu = np.asarray(mu, dtype=float)
    cov = np.asarray(cov, dtype=float)
    n = len(mu)
    if n * max_weight < 1 - 1e-9:
        raise ValueError("max_weight too small for weights to sum to 1")
    x0 = np.full(n, 1 / n)
    bounds = [(min_weight, max_weight)] * n
    cons = [{"type": "eq", "fun": lambda w: w.sum() - 1}]
    if method == "min_variance":
        obj = lambda w: w @ cov @ w
    elif method == "max_sharpe":
        obj = lambda w: -(w @ mu - rf) / np.sqrt(w @ cov @ w)
    else:
        raise ValueError("method must be max_sharpe or min_variance")
    res = minimize(obj, x0, method="SLSQP", bounds=bounds, constraints=cons, options={"ftol": 1e-12, "maxiter": 500})
    if not res.success:
        raise RuntimeError(f"optimisation failed: {res.message}")
    w = np.clip(res.x, 0, None)
    w = w / w.sum()
    r, v, s = _portfolio_stats(w, mu, cov, rf)
    return OptimisationResult(w, r, v, s, method)
