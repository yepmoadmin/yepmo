import sqlite3
from datetime import timedelta

import numpy as np
import pytest

from conftest import NOW, make_series, uptrend
from scout import backtest
from scout.alerts import AlertManager, position_alerts, thesis_change_alert
from scout.journal import learning
from scout.journal.paper import PaperBroker
from scout.journal.store import Journal
from scout.models import Alert, AlertCategory


def test_journal_append_only_and_tamper_evident(tmp_path):
    path = tmp_path / "j.db"
    j = Journal(path)
    j.append("recommendation", {"x": 1}, ref="r1")
    j.append("outcome", {"y": 2}, ref="r1")
    assert j.verify_chain() == (True, "ok")
    with pytest.raises(sqlite3.DatabaseError):
        j.db.execute("UPDATE events SET payload='{}' WHERE seq=1")
    with pytest.raises(sqlite3.DatabaseError):
        j.db.execute("DELETE FROM events")
    j.db.rollback()
    j.db.close()
    # tamper by bypassing the triggers: detected by the hash chain
    raw = sqlite3.connect(path)
    raw.execute("DROP TRIGGER events_no_update")
    raw.execute("UPDATE events SET payload='{\"x\":999}' WHERE seq=1")
    raw.commit()
    ok, msg = Journal(path).verify_chain()
    assert not ok and "altered" in msg


def test_paper_trading_blocks_look_ahead_and_counts_costs():
    b = PaperBroker(Journal(), 10_000)
    with pytest.raises(ValueError):
        b.open("auto_follow", "A", 10, 100, NOW - timedelta(hours=1), 5, decision_ts=NOW)
    tid = b.open("auto_follow", "A", 10, 100, NOW + timedelta(days=1), 5, decision_ts=NOW, benchmark_entry=50,
                 benchmark_symbol="IDX", confidence=0.6)
    assert b.cash("auto_follow") == pytest.approx(10_000 - 1005)
    res = b.close(tid, 110, NOW + timedelta(days=20), 5, "target", benchmark_exit=52)
    assert res["return_pct"] == pytest.approx((1095 / 1005 - 1) * 100)
    assert res["excess_pct"] == pytest.approx(res["return_pct"] - 4.0)
    with pytest.raises(ValueError):
        b.close(tid, 120, NOW + timedelta(days=30), 0, "again")


def test_delisted_counts_as_total_loss():
    b = PaperBroker(Journal(), 10_000)
    tid = b.open("auto_follow", "Z", 10, 100, NOW + timedelta(days=1), 0, decision_ts=NOW)
    assert b.close(tid, 50, NOW + timedelta(days=5), 0, "suspended", delisted=True)["return_pct"] == pytest.approx(-100)


def test_insufficient_paper_cash():
    b = PaperBroker(Journal(), 1000)
    with pytest.raises(ValueError):
        b.open("picks", "A", 100, 100, NOW + timedelta(days=1), 0, decision_ts=NOW)


def test_calibration_and_performance_labels():
    trades = [{"confidence": 0.7, "excess_pct": 5 if i % 10 < 7 else -5, "return_pct": 3} for i in range(40)]
    cal = learning.calibration(trades)
    assert cal["bands"]["70-80%"]["hit_rate"] == pytest.approx(0.7)
    assert cal["mean_confidence_gap_pts"] == pytest.approx(0, abs=1e-9) and cal["status"] == "ok"
    assert learning.performance(trades[:5])["status"] == "too early to judge"
    g = learning.graduation_checklist(trades, 1, True, 10, 25, False)
    assert not g["ready_for_real_money_consideration"]


def _alert(cat, key, imp=50):
    return Alert(alert_id=key, category=cat, importance=imp, title=key, message="m", created_at=NOW, dedupe_key=key)


def test_alert_dedupe_cap_quiet_hours():
    j = Journal()
    m = AlertManager(j, weekly_cap=2)
    day = NOW.replace(hour=12)
    out = m.submit([_alert(AlertCategory.OPPORTUNITY, k) for k in ("a", "b", "c")], day)
    assert len(out["sent"]) == 2 and len(out["suppressed"]) == 1
    out = m.submit([_alert(AlertCategory.OPPORTUNITY, "a")], day + timedelta(days=8))
    assert out["suppressed"][0][1] == "duplicate"     # same opportunity not re-announced within 30 days
    night = NOW.replace(hour=23)
    out = m.submit([_alert(AlertCategory.ATTENTION, "z"), _alert(AlertCategory.RISK, "r", 90)], night)
    assert [a.dedupe_key for a in out["sent"]] == ["r"] and out["held"][0].dedupe_key == "z"


def test_position_and_thesis_alerts():
    assert position_alerts("A", 94, 95, 120, NOW)[0].category == AlertCategory.RISK
    assert position_alerts("A", 97, 95, 120, NOW)[0].category == AlertCategory.ATTENTION
    assert thesis_change_alert("A", 80, 78, NOW) is None
    assert thesis_change_alert("A", 80, 60, NOW).category == AlertCategory.ATTENTION


def test_backtest_point_in_time_and_gaps():
    s = make_series(uptrend(500, seed=8, drift=0.001))
    r = backtest.run(s, cost_pct_round_trip=0.3)
    for t in r.trades:
        assert t.entry_idx >= 211                      # first possible fill is the bar after warm-up
        assert t.exit_idx >= t.entry_idx
        assert t.entry == pytest.approx(s.bars[t.entry_idx].open * 1.0015)   # filled at next open + costs
    assert any("production-ready" in n for n in r.notes)


def test_backtest_gap_through_stop_fills_at_open():
    # Build a series that triggers a long, then gaps down 30% overnight.
    closes = list(uptrend(260, seed=3, drift=0.002, vol=0.004))
    s = make_series(closes + [closes[-1] * 0.7] * 5)
    bars = s.bars
    bars[-5] = bars[-5].model_copy(update={"open": closes[-1] * 0.7, "high": closes[-1] * 0.71, "low": closes[-1] * 0.69})
    s = s.model_copy(update={"bars": bars})
    r = backtest.run(s, cost_pct_round_trip=0.0, warmup=210, max_hold=100)
    gapped = [t for t in r.trades if t.reason == "gap through stop"]
    if gapped:
        assert gapped[-1].exit == pytest.approx(closes[-1] * 0.7, rel=1e-3)
