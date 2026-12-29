"""Who a request is waiting on, said plainly: a named person with their role, never a step id.

The same answer serves the Inbox, the Leave and Runs lists, the run detail and the chat, so every
surface agrees. Confidential routes (complaints, POSH, whistleblowing, security tasks) name no
handler at all; they say only that the matter is with the responsible officer.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import psycopg

from peopleos.kernel.clock import parse_duration

ROLE_LABELS: dict[str, str] = {
    "reporting_manager": "manager",
    "manager": "manager",
    "hr_bp": "HR business partner",
    "hr_head": "Head of HR",
    "hr_ops": "HR operations",
    "finance_controller": "finance controller",
    "finance_owner": "finance owner",
    "it_head": "head of IT",
    "it_owner": "IT owner",
    "admin_owner": "admin owner",
    "policy_owner": "policy owner",
    "compliance": "compliance",
    "compliance_lead": "compliance lead",
    "icc_officer": "Internal Committee officer",
    "recruiter": "recruiter",
    "hiring_manager": "hiring manager",
    "delegate": "delegate",
    "ceo": "CEO",
}
CONFIDENTIAL_WORKFLOWS = frozenset({"helpdesk.complaint.v1"})
CONFIDENTIAL_TASK_KINDS = frozenset({"security"})
CONFIDENTIAL_TEXT = "the responsible officer (confidential route; the handler is not named)"
_TOKEN_RE = re.compile(r"\[[A-Z_]+_?\d*\]|\b[A-Z]{2,}_[0-9a-f]{4,}\b")


def human_label(role: str | None) -> str:
    """`reporting_manager` -> `manager`, `user:E10002` -> `named approver`, unknown -> spaced."""
    r = str(role or "").strip()
    if not r:
        return "named approver"
    if r.startswith("user:"):
        return "named approver"
    return ROLE_LABELS.get(r, r.replace("_", " "))


def humanize_duration(iso: str | None) -> str:
    """`PT48H` -> `48 hours`, `P5D` -> `5 days`, `PT30M` -> `30 minutes`."""
    if not iso:
        return ""
    try:
        total = int(parse_duration(str(iso)).total_seconds())
    except Exception:  # noqa: BLE001 - a malformed SLA string is shown as written
        return str(iso)
    if total % 86400 == 0 and total >= 86400:
        n = total // 86400
        return f"{n} day" + ("s" if n != 1 else "")
    if total % 3600 == 0:
        n = total // 3600
        return f"{n} hour" + ("s" if n != 1 else "")
    n = max(1, total // 60)
    return f"{n} minute" + ("s" if n != 1 else "")


def _when(value: Any) -> str:
    if isinstance(value, datetime):
        return value.strftime("%d %b %Y, %H:%M")
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value).strftime("%d %b %Y, %H:%M")
        except ValueError:
            return value
    return ""


def _iso(value: Any) -> str | None:
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value) if value else None


def _json(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


@dataclass
class Person:
    name: str
    role: str
    label: str
    user_id: str
    position: int  # 1-based place in the chain
    status: str  # approved | declined | current | next | escalated

    @property
    def text(self) -> str:
        return f"{self.name} ({self.label})"

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "role": self.role,
            "label": self.label,
            "user_id": self.user_id,
            "position": self.position,
            "status": self.status,
            "text": self.text,
        }


@dataclass
class Waiting:
    kind: str  # human | wait | system | paused | none | confidential
    text: str
    people: list[Person] = field(default_factory=list)  # whose turn it is now
    chain: list[Person] = field(default_factory=list)  # everyone, in order
    position: int = 0  # 1-based step in the chain, 0 when there is no chain
    total: int = 0
    mode: str = ""
    step_id: str | None = None
    step_title: str | None = None
    next_text: str = ""
    due: str | None = None
    timeout_text: str = ""
    task_id: str | None = None
    run_id: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "text": self.text,
            "people": [p.as_dict() for p in self.people],
            "chain": [p.as_dict() for p in self.chain],
            "position": self.position,
            "total": self.total,
            "mode": self.mode,
            "step_id": self.step_id,
            "step_title": self.step_title,
            "next_text": self.next_text,
            "due": self.due,
            "timeout_text": self.timeout_text,
            "task_id": self.task_id,
            "run_id": self.run_id,
        }


def _join(names: list[str], word: str = "and") -> str:
    if not names:
        return ""
    if len(names) == 1:
        return names[0]
    return ", ".join(names[:-1]) + f" {word} " + names[-1]


def is_confidential(workflow_id: str | None, task: dict[str, Any] | None = None) -> bool:
    if workflow_id in CONFIDENTIAL_WORKFLOWS:
        return True
    if task is not None:
        if task.get("kind") in CONFIDENTIAL_TASK_KINDS:
            return True
        ctx = _json(task.get("context")) or {}
        if isinstance(ctx, dict) and ctx.get("confidential"):
            return True
    return False


def chain_of(
    conn: psycopg.Connection[Any], task: dict[str, Any], *, resolver: Any = None
) -> list[Person]:
    """The task's approver chain with each person's standing: approved, declined, current, next
    or escalated. Sequential chains advance one name at a time; parallel ones are all current
    until each has recorded a decision.

    When the resolver is given, a `reporting_manager` entry filled by someone other than the
    subject's manager on record (no manager, or the manager was the requester) is labelled as
    standing in, so nobody is called a manager who is not one."""
    chain = _json(task.get("chain")) or []
    if not isinstance(chain, list):
        return []
    manager_uid: str | None = None
    if (
        resolver is not None
        and task.get("subject_id")
        and task.get("subject_type", "employee")
        in (
            "employee",
            None,
            "",
        )
    ):
        try:
            mgr = resolver.manager_of(conn, str(task["subject_id"]))
            manager_uid = mgr.user_id if mgr else ""
        except Exception:  # noqa: BLE001 - labelling must never break a listing
            manager_uid = None
    decided: dict[str, str] = {}
    for r in conn.execute(
        "select approver_user_id, decision from approval where task_id = %s order by approval_id",
        (task["task_id"],),
    ).fetchall():
        decided[str(r["approver_user_id"])] = str(r["decision"])
    pos = int(task.get("chain_position") or 0)
    status_task = str(task.get("status") or "open")
    out: list[Person] = []
    for i, entry in enumerate(chain):
        if not isinstance(entry, dict):
            continue
        uid = str(entry.get("user_id") or "")
        role = str(entry.get("role") or "")
        if uid in decided:
            status = "approved" if decided[uid] == "approved" else "declined"
        elif status_task != "open":
            status = "next"  # the task ended before this person was asked
        elif task.get("mode") == "parallel":
            status = "current"
        elif i == pos or uid == str(task.get("assignee_user_id") or ""):
            status = "escalated" if entry.get("escalated") else "current"
        elif i < pos:
            status = "approved"
        else:
            status = "next"
        label = human_label(role)
        if role == "reporting_manager" and manager_uid is not None and uid != manager_uid:
            label = (
                "standing in for the manager (no manager on record)"
                if manager_uid == ""
                else "standing in for the manager"
            )
        out.append(
            Person(
                name=str(entry.get("name") or uid or "a named approver"),
                role=role,
                label=label,
                user_id=uid,
                position=i + 1,
                status=status,
            )
        )
    return out


def for_task(
    conn: psycopg.Connection[Any],
    task: dict[str, Any],
    *,
    workflow_id: str | None = None,
    next_step_title: str | None = None,
    resolver: Any = None,
) -> Waiting:
    """What one human task is waiting on."""
    if is_confidential(workflow_id, task):
        return Waiting(
            kind="confidential",
            text=CONFIDENTIAL_TEXT,
            task_id=str(task["task_id"]),
            run_id=task.get("run_id"),
            step_id=(_json(task.get("context")) or {}).get("step_id"),
        )
    ctx = _json(task.get("context")) or {}
    if not isinstance(ctx, dict):
        ctx = {}
    chain = chain_of(conn, task, resolver=resolver)
    current = [p for p in chain if p.status in ("current", "escalated")]
    upcoming = [p for p in chain if p.status == "next"]
    status = str(task.get("status") or "open")
    sla = ctx.get("sla") if isinstance(ctx.get("sla"), dict) else {}
    due = _iso(task.get("sla_due"))
    if status != "open":
        decided_by = next((p for p in chain if p.status in ("approved", "declined")), None)
        verb = {"approved": "approved", "rejected": "declined", "resolved": "resolved"}.get(
            status, status
        )
        who = f" by {decided_by.text}" if decided_by else ""
        return Waiting(
            kind="none",
            text=f"nobody: {verb}{who}",
            chain=chain,
            position=len(chain),
            total=len(chain),
            mode=str(task.get("mode") or ""),
            task_id=str(task["task_id"]),
            run_id=task.get("run_id"),
            step_id=ctx.get("step_id"),
            step_title=ctx.get("title"),
        )
    if task.get("mode") == "parallel":
        names = [p.text for p in current]
        text = _join(names) + (" (each of them decides)" if len(names) > 1 else "")
        position = len([p for p in chain if p.status == "approved"]) + 1
    else:
        names = [p.text for p in current] or [
            f"{task.get('assignee_name') or 'a named approver'} ({human_label(None)})"
        ]
        text = names[0]
        if any(p.status == "escalated" for p in current):
            text += ", after escalation"
        position = current[0].position if current else int(task.get("chain_position") or 0) + 1
    if upcoming:
        next_text = f"Then {_join([p.text for p in upcoming])} decides."
        if len(upcoming) > 1:
            next_text = f"Then {_join([p.text for p in upcoming])} decide, in that order."
    elif next_step_title:
        next_text = f"Then: {next_step_title}."
    else:
        next_text = "Then the workflow continues by itself and you are told the outcome."
    timeout_text = ""
    if sla:
        remind = humanize_duration(str(sla.get("remind") or ""))
        escalate_after = humanize_duration(str(sla.get("escalate_after") or ""))
        escalate_to = human_label(str(sla.get("escalate_to") or "hr_head"))
        who = _join([p.name for p in current]) or "the approver"
        parts = []
        if remind:
            parts.append(f"a reminder goes to {who} after {remind}")
        if escalate_after:
            parts.append(f"the decision escalates to the {escalate_to} after {escalate_after}")
        if parts:
            timeout_text = (
                "If nobody decides, " + " and ".join(parts) + ". Nothing is approved automatically."
            )
    return Waiting(
        kind="human",
        text=text,
        people=current,
        chain=chain,
        position=position,
        total=len(chain),
        mode=str(task.get("mode") or "sequential"),
        step_id=ctx.get("step_id"),
        step_title=ctx.get("title"),
        next_text=next_text,
        due=due,
        timeout_text=timeout_text,
        task_id=str(task["task_id"]),
        run_id=task.get("run_id"),
    )


def _step_title(registry: Any, workflow_id: str | None, step_id: str | None) -> str | None:
    if registry is None or not workflow_id or not step_id:
        return None
    wf = getattr(registry, "workflows", {}).get(workflow_id)
    if wf is None:
        return None
    step = wf.find(step_id) if hasattr(wf, "find") else None
    title = getattr(step, "title", None) if step is not None else None
    return str(title) if title else None


def strip_number(title: str | None) -> str:
    """Workflow step titles carry a leading number ("4. Long leave..."): drop it for prose."""
    return re.sub(r"^\d+(\s*-\s*\d+)?\.\s*", "", title or "").strip()


def for_run(
    conn: psycopg.Connection[Any],
    run_id: str,
    *,
    registry: Any = None,
    viewer_emp_id: str | None = None,
    resolver: Any = None,
) -> Waiting:
    """What a whole run is waiting on: its open human tasks first, then a waiting step (an event
    from the person, a timer), then the system itself."""
    run = conn.execute(
        "select run_id, workflow_id, state, subject_id, error from workflow_run where run_id = %s",
        (run_id,),
    ).fetchone()
    if run is None:
        return Waiting(kind="none", text="nobody: no such run", run_id=run_id)
    wf_id = str(run["workflow_id"])
    state = str(run["state"])
    if state in ("completed", "failed", "cancelled"):
        return Waiting(kind="none", text=f"nobody: {state}", run_id=run_id)
    if is_confidential(wf_id):
        return Waiting(kind="confidential", text=CONFIDENTIAL_TEXT, run_id=run_id)
    tasks = [
        dict(r)
        for r in conn.execute(
            "select * from human_task where run_id = %s and status = 'open' order by created_at",
            (run_id,),
        ).fetchall()
    ]
    if tasks:
        waits = [for_task(conn, t, workflow_id=wf_id, resolver=resolver) for t in tasks]
        first = waits[0]
        if len(waits) > 1:
            first.text = _join([w.text for w in waits])
            for w in waits[1:]:
                first.people.extend(w.people)
        first.run_id = run_id
        return first
    if state == "paused":
        return Waiting(
            kind="paused",
            text="HR operations (the run is paused"
            + (f": {run['error']}" if run["error"] else "")
            + ")",
            run_id=run_id,
            next_text="HR can resume it from the run page.",
        )
    waiting = conn.execute(
        """select step_id, wait_event, wait_until, human_touch_kind from step_run
            where run_id = %s and state = 'waiting' order by step_run_id desc limit 1""",
        (run_id,),
    ).fetchone()
    if waiting is not None:
        title = strip_number(_step_title(registry, wf_id, waiting["step_id"])) or str(
            waiting["step_id"]
        ).replace("_", " ")
        due = _iso(waiting["wait_until"])
        until = f", until {_when(waiting['wait_until'])}" if waiting["wait_until"] else ""
        kind = str(waiting["human_touch_kind"] or "")
        if kind in ("employee", "candidate"):
            who = (
                "you"
                if viewer_emp_id and viewer_emp_id == str(run["subject_id"] or "")
                else ("the candidate" if kind == "candidate" else "the employee")
            )
            text = f"{who}: {title}{until}"
        elif waiting["wait_event"]:
            text = f"an update from another system: {title}{until}"
        else:
            text = f"the calendar: {title}{until}"
        return Waiting(
            kind="wait",
            text=text,
            step_id=str(waiting["step_id"]),
            step_title=title,
            due=due,
            run_id=run_id,
            next_text="The run continues by itself when that happens"
            + (" or when the time is up." if waiting["wait_until"] else "."),
        )
    return Waiting(kind="system", text="the system (working on the next step)", run_id=run_id)


def short_text(
    conn: psycopg.Connection[Any],
    run_id: str,
    *,
    registry: Any = None,
    viewer_emp_id: str | None = None,
    resolver: Any = None,
) -> str:
    """The one-line "Waiting on" for lists."""
    return for_run(
        conn, run_id, registry=registry, viewer_emp_id=viewer_emp_id, resolver=resolver
    ).text


def route_text(people: list[Person]) -> str:
    """`Meera Rao, your manager` for the chat's confirmation line."""
    if not people:
        return ""
    first = people[0]
    return f"{first.name}, your {first.label}" if first.label != first.name else first.name
