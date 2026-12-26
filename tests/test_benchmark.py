"""The benchmark harness drives every family through the real engine and measures it."""

from __future__ import annotations

import pytest

from peopleos.kernel.db import DbContext

pytestmark = [pytest.mark.db, pytest.mark.slow]


def test_small_scripted_benchmark_measures_every_family(kernel, scripted, settings, mocks_client):
    import mocks.app as mocks
    from peopleos.benchmark.harness import Harness, load_config, persist, summary_lines

    cfg = load_config()
    for fake in scripted.fakes.values():
        fake.fail_rate = 0.0
    h = Harness(
        kernel,
        config=cfg,
        sizes={"onboarding": 2, "exit": 1, "leave": 6, "helpdesk": 6},
        fault_rate=0.0,
        seed=3,
        tag="test-bench",
        password=settings.demo_password,
        mocks_module=mocks,
        scripted=True,
        echo=lambda _m: None,
    )
    results = h.run()
    fams = results["families"]
    assert fams["onboarding"]["runs"] == 2 and fams["onboarding"]["completed"] == 2, fams[
        "onboarding"
    ]["by_state"]
    assert fams["onboarding"]["automation"]["no_back_office_touch"] == 1.0
    assert (
        fams["onboarding"]["automation"]["no_human_touch"] == 0.0
    )  # the joiner and the manager touch it
    assert fams["onboarding"]["model_calls"] >= 6  # three model steps per journey
    assert fams["exit"]["runs"] >= 1 and fams["exit"]["completed"] >= 1, fams["exit"]["by_state"]
    assert fams["exit"]["escalation"]["reserved_rate"] == 1.0  # acceptance and release are reserved
    assert fams["leave"]["runs"] == 6 and fams["leave"]["completed"] == 6, fams["leave"]["by_state"]
    assert fams["leave"]["model_calls"] == 0 and fams["leave"]["cost_inr"]["mean"] == 0.0
    assert fams["helpdesk"]["runs"] == 6 and fams["helpdesk"]["completed"] == 6, fams["helpdesk"][
        "by_state"
    ]
    assert fams["helpdesk"]["semantic_cache_hits"] >= 1
    assert results["projection"]["members"] == 1795 and results["projection"]["lines"]
    assert results["modelled"]["per_run_inr"]["onboarding"] > 0
    assert results["human_actions_played"] >= 6
    assert all(
        m["cycle_time"]["simulated_seconds"]["n"] == m["completed"]
        for m in fams.values()
        if m.get("runs")
    )
    out = persist(kernel, results, cfg)
    assert out.exists()
    with kernel.db.tx(ctx=DbContext.system()) as conn:
        row = conn.execute("select results from benchmark_run where tag = 'test-bench'").fetchone()
    assert row["results"]["families"]["leave"]["completed"] == 6
    assert any("monthly projection" in line for line in summary_lines(results))
