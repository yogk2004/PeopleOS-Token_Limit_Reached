"""The engine's `AgentRunner` backed by the gateway.

An agent step becomes one gateway call: the step's rendered inputs (or the event, inputs and
subject) go through the PII egress, the router picks the cheapest capable model, the model
answers JSON with a `confidence`, and the gateway calibrates that number against the table for
this model and agent, escalating to a more capable model when it misses the tier's gate. Any
gateway failure (no model, budget, egress refusal, bad config) returns confidence 0 with the
reason, so the engine routes the step to a named human instead of guessing.
"""

from __future__ import annotations

import json
from typing import Any

import psycopg

from peopleos.kernel.engine.executor import AgentResult
from peopleos.kernel.engine.templating import render
from peopleos.kernel.errors import KernelError
from peopleos.kernel.models.gateway import ModelGateway
from peopleos.kernel.principal import Principal
from peopleos.kernel.registry.models import AgentDef, StepDef

DEFAULT_PROMPT = """You are {title}, an assistant inside an HR back-office system.
{purpose}
Work only from the data in the user message. Personal identifiers are replaced by tokens such as
EMP_1a2b3c; keep tokens exactly as given and never guess what they stand for.
Return a JSON object with these keys: {keys}.
Always include "confidence" (a number between 0 and 1 for how sure you are) and "reasoning"
(one short sentence)."""

_SUBJECT_NAME_KEYS = ("first_name", "last_name", "name", "full_name", "display_name", "email")


class GatewayAgentRunner:
    def __init__(self, gateway: ModelGateway) -> None:
        self.gateway = gateway

    def run(
        self,
        conn: psycopg.Connection[Any],
        *,
        agent: AgentDef,
        step: StepDef,
        names: dict[str, Any],
        principal: Principal,
        run_id: str,
        step_run_id: int,
    ) -> AgentResult:
        tier = step.tier or agent.tier
        payload = self._payload(step, names)
        subject = names.get("subject") or {}
        subject_names = [str(subject[k]) for k in _SUBJECT_NAME_KEYS if subject.get(k)]
        budget_inr, workflow_id, prior_failures = self._run_meta(conn, run_id, step_run_id)
        try:
            call = self.gateway.complete(
                conn,
                tier=tier,
                purpose=f"agent:{agent.name}:{step.id}",
                system_prompt=self._system_prompt(agent, step),
                payload=payload,
                run_id=run_id,
                step_run_id=step_run_id,
                agent_id=agent.account,
                data_classes=agent.data_classes,
                json_schema=agent.output_schema or None,
                budget_inr=budget_inr,
                task_class=str(step.params.get("task_class", "simple")),
                subject_names=subject_names,
                workflow_id=workflow_id,
                calibration_task=agent.name,
                prior_failures=prior_failures,
            )
        except KernelError as exc:
            return AgentResult(
                output={},
                confidence=0.0,
                tier=tier,
                reasoning=f"no model answer: {exc}",
            )
        parsed = dict(call.parsed or {})
        raw = parsed.pop("confidence", None)
        try:
            raw_conf = min(max(float(raw), 0.0), 1.0) if raw is not None else 0.0
        except (TypeError, ValueError):
            raw_conf = 0.0
        confidence, calibrated = call.confidence, call.calibrated
        reasoning = str(parsed.pop("reasoning", "") or "")
        output = self.gateway.egress.vault.detokenise(conn, run_id, parsed)
        if not isinstance(output, dict):
            output = {"value": output}
        output["raw_confidence"] = raw_conf
        output["calibrated"] = calibrated
        output["_routing"] = {
            "chosen": call.model_key,
            "complexity": call.routing.get("complexity", {}).get("label"),
            "preference": call.routing.get("preference"),
            "escalations": call.escalations,
            "failovers": call.failovers,
            "gate": call.gate,
            "gate_met": call.gate_met,
            "attempts": [a.model_key for a in call.attempts if a.outcome != "skipped"],
        }
        if call.parsed is None:
            reasoning = f"model answer was not JSON: {call.text[:200]}"
            confidence = 0.0
        return AgentResult(
            output=output,
            confidence=confidence,
            tier=tier,
            model=call.model_name,
            provider=call.provider,
            cost_inr=call.cost_inr,
            tokens_in=call.tokens_in,
            tokens_out=call.tokens_out,
            payload_log_id=call.payload_log_id,
            reasoning=reasoning,
        )

    # ---- helpers ------------------------------------------------------------------------------
    @staticmethod
    def _payload(step: StepDef, names: dict[str, Any]) -> dict[str, Any]:
        if step.inputs:
            rendered = render(step.inputs, names)
            return dict(rendered) if isinstance(rendered, dict) else {"input": rendered}
        return {
            "event": names.get("event") or {},
            "inputs": names.get("inputs") or {},
            "subject": names.get("subject") or {},
        }

    @staticmethod
    def _system_prompt(agent: AgentDef, step: StepDef) -> str:
        keys = list((agent.output_schema or {}).get("properties", {}).keys())
        if not keys:
            keys = list(step.params.get("output_keys", [])) or ["result"]
        prompt = agent.prompt or DEFAULT_PROMPT.format(
            title=agent.title or agent.name,
            purpose=agent.purpose or "",
            keys=", ".join(json.dumps(k) for k in keys),
        )
        extra = step.params.get("prompt")
        return f"{prompt}\n\n{extra}" if extra else prompt

    @staticmethod
    def _run_meta(
        conn: psycopg.Connection[Any], run_id: str, step_run_id: int
    ) -> tuple[float | None, str, int]:
        """The run's budget and workflow, and how many earlier attempts of this step failed
        (a signal the complexity scorer uses to start higher)."""
        row = conn.execute(
            "select budget_inr, workflow_id from workflow_run where run_id = %s", (run_id,)
        ).fetchone()
        attempt = conn.execute(
            "select attempt from step_run where step_run_id = %s", (step_run_id,)
        ).fetchone()
        prior = max(0, int(attempt["attempt"]) - 1) if attempt and attempt["attempt"] else 0
        if not row:
            return None, "", prior
        budget = row["budget_inr"]
        return (float(budget) if budget is not None else None), str(row["workflow_id"] or ""), prior
