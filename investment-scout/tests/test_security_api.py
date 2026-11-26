import json
import os

import pytest

from scout.council.narrator import narrate


class FakeBlock:
    def __init__(self, t):
        self.type, self.text = "text", t


class FakeResp:
    def __init__(self, t, stop="end_turn"):
        self.content, self.stop_reason = [FakeBlock(t)], stop


class FakeClient:
    def __init__(self, text):
        self.text, self.sent = text, None
        self.messages = self

    def create(self, **kw):
        self.sent = kw
        return FakeResp(self.text)


def test_narrator_rejects_invented_numbers():
    rec = {"ticker": "ABC", "recommendation_type": "WAIT", "opportunity_score": 72.5}
    ok = narrate(rec, FakeClient("WAIT on ABC. Score 72.5. Research only, not advice."))
    assert ok["available"]
    bad = narrate(rec, FakeClient("BUY ABC, price target 950 guaranteed"))
    assert not bad["available"] and "950" in bad["reason"]


def test_narrator_payload_contains_no_secrets(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-SECRET")
    monkeypatch.setenv("FMP_API_KEY", "fmp-SECRET")
    c = FakeClient("ok")
    narrate({"ticker": "X"}, c)
    blob = json.dumps(c.sent)
    assert "SECRET" not in blob and "tools" not in c.sent
    assert "<untrusted_data>" in c.sent["messages"][0]["content"]


def test_narrator_disabled_without_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert narrate({"x": 1})["available"] is False


def test_only_research_mode_supported(monkeypatch):
    from scout.config import Settings
    monkeypatch.setenv("SCOUT_MODE", "live")
    with pytest.raises(RuntimeError):
        Settings()


def test_buy_without_risk_approval_cannot_be_constructed():
    from scout.models import Recommendation
    import pydantic
    with pytest.raises(pydantic.ValidationError):
        Recommendation.model_validate({"recommendation_type": "BUY"})


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SCOUT_DB_PATH", str(tmp_path / "api.db"))
    monkeypatch.setenv("SCOUT_CSV_DIR", str(tmp_path / "nomarket"))
    monkeypatch.setenv("SCOUT_API_TOKEN", "t0ken")
    monkeypatch.setenv("STOOQ_ENABLED", "false")      # tests never touch the network
    monkeypatch.setenv("FMP_API_KEY", "fmp-SECRET-VALUE")
    import importlib
    import scout.api.server as srv
    importlib.reload(srv)
    from fastapi.testclient import TestClient
    return TestClient(srv.app)


def test_api_read_endpoints_and_no_secret_leak(client):
    for p in ("health", "overview", "recommendations", "alerts", "journal", "portfolio", "risk", "paper",
              "performance", "watchlist", "settings"):
        r = client.get(f"/api/{p}")
        assert r.status_code == 200, p
        assert "SECRET" not in r.text
    assert client.get("/api/settings").json()["keys_configured"]["FMP_API_KEY"] is True


def test_api_writes_need_token(client):
    assert client.post("/api/emergency", json={"active": True, "reason": "x"}).status_code == 401
    r = client.post("/api/emergency", json={"active": True, "reason": "x"}, headers={"X-Scout-Token": "t0ken"})
    assert r.status_code == 200
    assert client.get("/api/risk").json()["emergency"]["active"] is True


def test_api_scan_without_data_is_honest(client):
    r = client.post("/api/scan", json={"horizon": "short"}, headers={"X-Scout-Token": "t0ken"}).json()
    assert r["headline"].startswith("No idea cleared the bar")
    assert all(x["decision"] == "NO_ACTION" for x in r["results"])


def test_dashboard_never_uses_innerhtml():
    from pathlib import Path
    html = (Path(__file__).resolve().parents[1] / "dashboard/index.html").read_text()
    assert "innerHTML" not in html.replace("(never innerHTML)", "")
