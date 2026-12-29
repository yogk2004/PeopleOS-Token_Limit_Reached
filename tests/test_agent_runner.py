"""Agent steps through the real runner and gateway (fake providers): confidence gate, fail-safe."""

from __future__ import annotations

import pytest

from peopleos.kernel.db import DbContext
from peopleos.kernel.models.agent_runner import GatewayAgentRunner
from peopleos.kernel.models.config import load_models_config
from peopleos.kernel.models.fake import FakeProvider
from peopleos.kernel.models.gateway import build_gateway
from peopleos.kernel.models.providers import ProviderError
from peopleos.kernel.models.router import Capacity
from peopleos.kernel.pdp.governance import Governance
from peopleos.kernel.principal import Principal

pytestmark = [pytest.mark.db, pytest.mark.governance]
LAPTOP = Capacity(
    ram_total_gb=7.8,
    ram_available_gb=4.0,
    installed=frozenset({"qwen2.5:1.5b"}),
    ollama_ok=True,
    source="injected",
)


@pytest.fixture
def fake_gateway(kernel, envelope):
    cfg = load_models_config().model_copy(deep=True)
    fakes = {
        name: FakeProvider(name, p, installed=["qwen2.5:1.5b"] if name == "ollama" else None)
        for name, p in cfg.providers.items()
    }
    gw = build_gateway(
        kernel.settings,
        Governance.load(),
        providers=fakes,
        envelope=envelope,
        config=cfg,
        hardware_profile="ram_4gb",
        capacity=LAPTOP,
    )
    previous = kernel.engine.agent_runner
    kernel.engine.agent_runner = GatewayAgentRunner(gw)
    yield fakes, gw
    kernel.engine.agent_runner = previous


def _start(kernel, emp_id):
    with kernel.db.tx(ctx=DbContext.system()) as conn:
        return kernel.engine.start_run(
            conn,
            "demo.agent",
            principal=Principal.system(),
            subject_type="employee",
            subject_id=emp_id,
        )


def _status(kernel, run_id):
    with kernel.db.tx(ctx=DbContext.system()) as conn:
        return kernel.engine.status(conn, run_id)


def _tasks(kernel, run_id):
    with kernel.db.tx(ctx=DbContext.system()) as conn:
        return [
            dict(r)
            for r in conn.execute(
                "select * from human_task where run_id = %s order by created_at", (run_id,)
            ).fetchall()
        ]


def test_confident_answer_completes_the_step(kernel, people, fake_gateway):
    fakes, _gw = fake_gateway
    fakes["ollama"].script.append(
        {"verdict": "documents_ok", "confidence": 0.93, "reasoning": "type and name agree"}
    )
    ravi = people["ravi.nair"]
    run_id = _start(kernel, ravi.emp_id)
    kernel.engine.run_until_idle()
    st = _status(kernel, run_id)
    step = st.step("verify")
    assert st.state == "completed" and step["state"] == "done"
    assert float(step["confidence"]) == pytest.approx(0.93)
    out = step["output"]
    assert out["verdict"] == "documents_ok" and out["calibrated"] is False
    assert out["_agent"]["model"] == "qwen2.5:1.5b" and out["_agent"]["payload_log_id"]
    assert out["_agent"]["reasoning"] == "type and name agree"
    assert not st.human_touch and float(st.cost_inr) > 0
    with kernel.db.tx(ctx=DbContext.system()) as conn:
        log = conn.execute(
            "select agent_id, purpose, masked_payload from model_payload_log where id = %s",
            (out["_agent"]["payload_log_id"],),
        ).fetchone()
        assert log["agent_id"] == "agent:doc_verifier"
        assert log["purpose"] == "agent:demo_verifier:verify"
        first_name = ravi.display_name.split()[0]
        assert first_name not in log["masked_payload"]
        n = conn.execute(
            "select count(*) as n from cost_ledger where run_id = %s", (run_id,)
        ).fetchone()["n"]
        assert n == 1
    sent = fakes["ollama"].last_request.messages[1].content
    assert first_name not in sent and "EMP_" in sent


def test_low_confidence_routes_to_a_named_human(kernel, people, fake_gateway):
    """Every model in the cascade is unsure: the router escalates twice (the limit), then the
    step goes to a named human with the model's suggestion attached, nothing decided."""
    fakes, gw = fake_gateway
    for f in fakes.values():
        f.always = {"verdict": "unclear", "confidence": 0.41}
    run_id = _start(kernel, people["ravi.nair"].emp_id)
    kernel.engine.run_until_idle()
    st = _status(kernel, run_id)
    step = st.step("verify")
    assert step["state"] == "human" and float(step["confidence"]) == pytest.approx(0.41)
    assert st.human_touch
    tasks = _tasks(kernel, run_id)
    assert tasks and tasks[0]["kind"] == "review" and tasks[0]["assignee_user_id"]
    assert tasks[0]["suggested_action"]["verdict"] == "unclear"
    routing = step["output"]["_routing"]
    assert routing["escalations"] == gw.config.routing.max_escalations
    assert routing["gate_met"] is False and len(routing["attempts"]) == 3
    with kernel.db.tx(ctx=DbContext.system()) as conn:
        rows = conn.execute(
            "select escalation from cost_ledger where run_id = %s order by id", (run_id,)
        ).fetchall()
    assert [r["escalation"] for r in rows] == [False, True, True]


def test_no_model_available_fails_safe_to_a_human(kernel, people, fake_gateway):
    fakes, _gw = fake_gateway
    for f in fakes.values():
        f.always = ProviderError("down", retryable=True, status=503)
    run_id = _start(kernel, people["ravi.nair"].emp_id)
    kernel.engine.run_until_idle()
    st = _status(kernel, run_id)
    step = st.step("verify")
    assert step["state"] == "human" and float(step["confidence"]) == 0.0
    assert step["output"]["_agent"]["reasoning"].startswith("no model answer")
    with kernel.db.tx(ctx=DbContext.system()) as conn:
        n = conn.execute(
            "select count(*) as n from cost_ledger where run_id = %s and status = 'error'",
            (run_id,),
        ).fetchone()["n"]
    assert n == 3


def test_non_json_answer_is_not_trusted(kernel, people, fake_gateway):
    fakes, _gw = fake_gateway
    for f in fakes.values():
        f.always = "Sure, the documents look fine to me!"
    run_id = _start(kernel, people["ravi.nair"].emp_id)
    kernel.engine.run_until_idle()
    step = _status(kernel, run_id).step("verify")
    assert step["state"] == "human" and float(step["confidence"]) == 0.0
    assert "not JSON" in step["output"]["_agent"]["reasoning"]
