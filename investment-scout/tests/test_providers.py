from datetime import datetime, timezone

import pytest

from scout.data.providers import (CSVProvider, DataUnavailable, KeyedProviderStub, PointInTimeProvider,
                                  ProviderChain, SimulatedProvider, StooqProvider)
from scout.models import Label

CSV = "Date,Open,High,Low,Close,Volume\n2026-11-02,10,11,9.5,10.5,1000\n2026-11-03,10.5,10.8,10.1,bad,1000\n2026-11-04,10.6,10.9,10.2,10.7,1200\n"


def test_csv_provider_parses_and_skips_bad_rows(tmp_path):
    (tmp_path / "ABC.csv").write_text(CSV)
    p = CSVProvider(tmp_path)
    s = p.history("ABC")
    assert [b.close for b in s.bars] == [10.5, 10.7]          # malformed row skipped, never invented
    assert p.status()["state"] == "operational"
    with pytest.raises(DataUnavailable):
        p.history("MISSING")


def test_unconfigured_and_stub_providers_are_honest(tmp_path, monkeypatch):
    assert CSVProvider(tmp_path / "nope").status()["state"] == "not_configured"
    monkeypatch.setenv("FMP_API_KEY", "x")
    stub = KeyedProviderStub("fmp", "FMP_API_KEY", "docs")
    assert stub.status()["state"] == "configured_untested"
    with pytest.raises(DataUnavailable):
        stub.history("AAPL")
    assert stub.status()["state"] == "configured_untested"


def test_stooq_parses_with_fake_client():
    class R:
        status_code = 200
        text = CSV

    class C:
        def get(self, url, headers):
            assert "stooq.com" in url
            return R()
    s = StooqProvider(enabled=True, client=C()).history("abc.uk")
    assert len(s.bars) == 2 and s.source.url


def test_chain_reports_all_failures():
    with pytest.raises(DataUnavailable) as e:
        ProviderChain([CSVProvider("/nonexistent")]).history("X")
    assert "no providers configured" in str(e.value)


def test_simulated_is_labelled_and_point_in_time_hides_future():
    sim = SimulatedProvider(days=100)
    s = sim.history("X")
    assert s.label == Label.SIMULATED
    cut = s.bars[49].ts
    pit = PointInTimeProvider(sim, cut)
    assert pit.history("X").last.ts == cut
    assert pit.next_bar_after("X", cut) is None                # tomorrow's bar is invisible
    assert PointInTimeProvider(sim, s.bars[60].ts).next_bar_after("X", cut).ts == s.bars[50].ts
