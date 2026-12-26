"""Pydantic models for everything a pack declares. Validation errors name the file and field."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

StepType = Literal[
    "skill", "agent", "rule", "human_task", "wait", "parallel", "subflow", "emit", "set", "end"
]


class OnError(BaseModel):
    retry: int = 3
    backoff: str = "PT30S"
    then: Literal["human_task", "fail", "continue"] = "human_task"
    owner_role: str | None = None  # who gets the outage task (defaults to the connector owner)


class BranchDef(BaseModel):
    id: str
    title: str = ""
    steps: list[StepDef]


class StepDef(BaseModel):
    id: str
    type: StepType
    title: str = ""
    when: str | None = None
    next: str | None = None
    save_as: str | None = None
    human_touch_kind: str | None = None
    # skill
    skill: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    action: str | None = None
    # agent
    agent: str | None = None
    tier: str | None = None
    confidence_threshold: float | None = None
    on_low_confidence: Literal["human_task", "fallback_rule", "fail"] = "human_task"
    fallback_rule: str | None = None
    review_roles: list[str] = Field(default_factory=list)
    # rule
    rule: str | None = None
    inputs: dict[str, Any] = Field(default_factory=dict)
    # human task
    kind: str = "approval"
    assignees: list[str] = Field(default_factory=list)
    mode: str | None = None
    on_reject: str | None = None
    sla: dict[str, Any] = Field(default_factory=dict)
    evidence: dict[str, Any] = Field(default_factory=dict)
    # wait
    until_event: str | None = None
    match: str | None = None
    timeout: str | None = None
    on_timeout: str | None = None
    reminders: list[str] = Field(default_factory=list)
    # parallel
    branches: list[BranchDef] = Field(default_factory=list)
    # subflow
    workflow: str | None = None
    subflow_inputs: dict[str, Any] = Field(default_factory=dict)
    # emit
    event: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    # set
    set: dict[str, Any] = Field(default_factory=dict)
    on_error: OnError = Field(default_factory=OnError)

    @model_validator(mode="after")
    def _check(self) -> StepDef:
        need = {
            "skill": self.skill,
            "agent": self.agent,
            "rule": self.rule,
            "wait": self.until_event or self.timeout,
            "parallel": self.branches,
            "subflow": self.workflow,
            "emit": self.event,
            "set": self.set,
        }
        if self.type in need and not need[self.type]:
            raise ValueError(f"step {self.id!r} of type {self.type} is missing its main field")
        if self.type == "human_task" and not (self.action or self.assignees):
            raise ValueError(f"human_task step {self.id!r} needs an action (reserved) or assignees")
        return self

    @property
    def is_write(self) -> bool:
        return self.type in ("skill", "human_task", "emit", "subflow")


class TriggerDef(BaseModel):
    event: str
    when: str | None = None
    subject_type: str = "person"
    subject_id: str = "{{ event.subject_id }}"
    inputs: dict[str, Any] = Field(default_factory=dict)
    acting_as: Literal["system", "requester"] = "system"


class WorkflowDef(BaseModel):
    workflow: str
    version: str = "1.0.0"
    pack: str = ""
    title: str = ""
    description: str = ""
    trigger: TriggerDef | None = None
    budget_inr: float | None = None
    tags: list[str] = Field(default_factory=list)
    steps: list[StepDef]
    source_path: str = ""

    @model_validator(mode="after")
    def _unique_ids(self) -> WorkflowDef:
        ids: list[str] = []

        def walk(steps: list[StepDef]) -> None:
            for s in steps:
                ids.append(s.id)
                for b in s.branches:
                    walk(b.steps)

        walk(self.steps)
        dupes = {i for i in ids if ids.count(i) > 1}
        if dupes:
            raise ValueError(f"workflow {self.workflow}: duplicate step ids {sorted(dupes)}")
        return self

    # ---- navigation -------------------------------------------------------------------
    def _sequence(self, branch_id: str) -> list[StepDef]:
        if not branch_id:
            return self.steps
        parallel_id, _, bid = branch_id.partition("/")
        parent = self.find(parallel_id)
        if parent is None:
            raise KeyError(branch_id)
        for b in parent.branches:
            if b.id == bid:
                return b.steps
        raise KeyError(branch_id)

    def find(self, step_id: str) -> StepDef | None:
        def walk(steps: list[StepDef]) -> StepDef | None:
            for s in steps:
                if s.id == step_id:
                    return s
                for b in s.branches:
                    hit = walk(b.steps)
                    if hit:
                        return hit
            return None

        return walk(self.steps)

    def first(self, branch_id: str = "") -> StepDef | None:
        seq = self._sequence(branch_id)
        return seq[0] if seq else None

    def after(self, step_id: str, branch_id: str = "") -> StepDef | None:
        seq = self._sequence(branch_id)
        for i, s in enumerate(seq):
            if s.id == step_id:
                if s.next:
                    return self.find(s.next)
                return seq[i + 1] if i + 1 < len(seq) else None
        return None

    def all_steps(self) -> list[StepDef]:
        out: list[StepDef] = []

        def walk(steps: list[StepDef]) -> None:
            for s in steps:
                out.append(s)
                for b in s.branches:
                    walk(b.steps)

        walk(self.steps)
        return out


class SkillDef(BaseModel):
    name: str
    title: str = ""
    action: str = ""
    is_write: bool = True
    data_classes: list[str] = Field(default_factory=list)
    fields: list[str] = Field(default_factory=list)
    required_scope: str = ""
    agent_account: str = ""
    connector: str = ""
    builtin: str = ""
    python: str = ""  # "<file>.py:<function>" relative to the pack
    description: str = ""
    pack: str = ""

    @model_validator(mode="after")
    def _impl(self) -> SkillDef:
        if not (self.builtin or self.python):
            raise ValueError(f"skill {self.name!r} needs builtin or python")
        return self


class AgentDef(BaseModel):
    name: str
    account: str
    title: str = ""
    purpose: str = ""
    tier: str = "T1"
    confidence_threshold: float = 0.8
    data_classes: list[str] = Field(default_factory=lambda: ["P0", "P1", "P2"])
    prompt: str = ""
    output_schema: dict[str, Any] = Field(default_factory=dict)
    tools: list[str] = Field(default_factory=list)
    pack: str = ""


class ConnectorDef(BaseModel):
    name: str
    kind: Literal["http", "mock", "python"] = "http"
    base_url: str = ""
    base_url_env: str = ""
    owner_role: str = "it_owner"
    timeout_seconds: float = 10.0
    idempotency_header: str = "Idempotency-Key"
    auth_env: str = ""
    description: str = ""
    pack: str = ""


class PackManifest(BaseModel):
    pack: str
    version: str = "1.0.0"
    title: str = ""
    description: str = ""
    owner_role: str = "hr_head"
    requires_kernel: str = ">=0.1.0"
    docs: str = ""
    path: str = ""
