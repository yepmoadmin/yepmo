from scout import demo


def test_simulated_demo_runs_end_to_end():
    out = demo.run(steps=12)
    assert out["label"].startswith("SIMULATED")
    assert out["journal_chain"][0] is True
    assert out["counts"]["evaluations"] == 13 * 6
