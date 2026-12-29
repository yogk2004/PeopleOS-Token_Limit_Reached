"""The Inbox: one list per person of the decisions waiting for them, the notifications addressed
to them and their own requests in flight, with the read and soft-delete state of a mail client.

Three kinds of item share one list and one key format:

* `task:<task_id>`: a human task where I am the named approver (or one of the parallel approvers,
  or I already recorded a decision);
* `request:<run_id>`: a workflow run about me or started by me, shown as "Waiting on <name,
  role>" while it is live;
* `notification:<id>`: a notification addressed to me that belongs to neither of the above.

A notification that is about one of my tasks or requests is folded into that item, like a new
message in a mail thread: the item becomes unread again and carries the message in its detail.
An item is in Inbox while it is live or unread, moves to Completed once it is finished and read,
and goes to Deleted when the person deletes it. Deleting never touches `human_task`,
`notification`, `workflow_run` or the audit chain: only this person's `inbox_item_state` row
changes, and the deletion itself is audited.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import psycopg

from peopleos.kernel.audit import AuditEvent, append
from peopleos.kernel.pii.patterns import mask_text
from peopleos.kernel.principal import Principal
from peopleos.kernel.tasks import waiting

KINDS = ("task", "notification", "request")
FOLDERS = ("inbox", "completed", "deleted")
LIVE_RUN_STATES = ("running", "waiting", "paused")
DELETE_NOTE = (
    "This removes it from your inbox only. The action itself and its audit record are kept "
    "permanently in the database."
)
DECIDE_FIRST = "This decision is still waiting for you; decide it first."
_RUN_RE = re.compile(r"\brun_[0-9a-f]{6,}\b")
_TASK_RE = re.compile(r"\btask_[0-9a-f]{6,}\b")
TASK_KIND_LABELS = {
    "approval": "approval",
    "review": "review",
    "exception": "exception",
    "conflict": "conflict",
    "outage": "outage",
    "security": "security task",
    "dsar": "data request",
    "budget": "budget check",
}


class InboxError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


def parse_key(key: str) -> tuple[str, str]:
    kind, sep, item_id = (key or "").partition(":")
    if not sep or kind not in KINDS or not item_id:
        raise InboxError(
            400, "an inbox key looks like task:<id>, request:<run id> or notification:<id>"
        )
    return kind, item_id


def _json(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _iso(value: Any) -> str | None:
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value) if value else None


def _mask_deep(value: Any) -> Any:
    """Mask identifiers in every string of a context bundle before it is shown."""
    if isinstance(value, str):
        return mask_text(value)[0]
    if isinstance(value, dict):
        return {k: _mask_deep(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_mask_deep(v) for v in value]
    return value


@dataclass
class Item:
    key: str
    kind: str
    id: str
    title: str
    summary: str
    live: bool
    changed_at: datetime
    created_at: datetime
    state: str
    read_at: datetime | None = None
    deleted_at: datetime | None = None
    run_id: str | None = None
    task_id: str | None = None
    workflow_id: str | None = None
    subject_type: str | None = None
    subject_id: str | None = None
    subject_name: str | None = None
    asked_by: dict[str, str] | None = None
    waiting_on: str = ""
    waiting: dict[str, Any] | None = None
    needs_my_decision: bool = False
    reserved: bool = False
    step_up: bool = False
    confidential: bool = False
    notification_ids: list[int] = field(default_factory=list)
    messages: list[dict[str, Any]] = field(default_factory=list)
    link: str = ""

    @property
    def unread(self) -> bool:
        return self.read_at is None or self.read_at < self.changed_at

    @property
    def folder(self) -> str:
        if self.deleted_at is not None:
            return "deleted"
        if self.live or self.unread:
            return "inbox"
        return "completed"

    @property
    def can_delete(self) -> bool:
        return not (self.kind == "task" and self.needs_my_decision)

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "kind": self.kind,
            "id": self.id,
            "title": self.title,
            "summary": self.summary,
            "state": self.state,
            "folder": self.folder,
            "unread": self.unread,
            "live": self.live,
            "read_at": _iso(self.read_at),
            "deleted_at": _iso(self.deleted_at),
            "changed_at": self.changed_at.isoformat(),
            "created_at": self.created_at.isoformat(),
            "run_id": self.run_id,
            "task_id": self.task_id,
            "workflow_id": self.workflow_id,
            "subject_type": self.subject_type,
            "subject_id": self.subject_id,
            "subject_name": self.subject_name,
            "asked_by": self.asked_by,
            "waiting_on": self.waiting_on,
            "waiting": self.waiting,
            "needs_my_decision": self.needs_my_decision,
            "reserved": self.reserved,
            "step_up": self.step_up,
            "confidential": self.confidential,
            "messages": self.messages,
            "can_delete": self.can_delete,
            "delete_blocked_reason": None if self.can_delete else DECIDE_FIRST,
            "link": self.link or f"/inbox/{self.key}",
            "run_link": f"/runs/{self.run_id}" if self.run_id and not self.confidential else None,
        }


class InboxService:
    """Builds the list for one person. Queries run on the connection given; the API opens it as
    the system after the policy decision point has allowed `read:inbox` for the person's own
    items, and every query below filters on that person's user id and employee id."""

    def __init__(self, registry: Any = None, resolver: Any = None) -> None:
        self.registry = registry
        self.resolver = resolver

    # ---- building the list -----------------------------------------------------------
    def _names(self, conn: psycopg.Connection[Any], user_ids: set[str]) -> dict[str, str]:
        ids = [u for u in user_ids if u]
        if not ids:
            return {}
        rows = conn.execute(
            """select u.user_id, coalesce(nullif(trim(p.first_name || ' ' || p.last_name), ''), u.user_id) as name
                 from user_account u left join person p on p.person_id = u.person_id
                where u.user_id = any(%s)""",
            (ids,),
        ).fetchall()
        return {str(r["user_id"]): str(r["name"]) for r in rows}

    def _employee_names(self, conn: psycopg.Connection[Any], emp_ids: set[str]) -> dict[str, str]:
        ids = [e for e in emp_ids if e]
        if not ids:
            return {}
        rows = conn.execute(
            """select e.emp_id, p.first_name || ' ' || p.last_name as name
                 from employment e join person p on p.person_id = e.person_id
                where e.emp_id = any(%s) and e.valid_to is null""",
            (ids,),
        ).fetchall()
        return {str(r["emp_id"]): str(r["name"]) for r in rows}

    def _workflow_title(self, workflow_id: str) -> str:
        wf = getattr(self.registry, "workflows", {}).get(workflow_id) if self.registry else None
        title = getattr(wf, "title", "") if wf is not None else ""
        return str(title).strip() or workflow_id

    def _state_rows(
        self, conn: psycopg.Connection[Any], user_id: str
    ) -> dict[tuple[str, str], dict[str, Any]]:
        rows = conn.execute(
            "select item_kind, item_id, read_at, deleted_at from inbox_item_state where user_id = %s",
            (user_id,),
        ).fetchall()
        return {(str(r["item_kind"]), str(r["item_id"])): dict(r) for r in rows}

    def all_items(self, conn: psycopg.Connection[Any], p: Principal) -> list[Item]:
        me, emp = p.user_id, p.emp_id or "-"
        tasks = [
            dict(r)
            for r in conn.execute(
                """select t.* from human_task t
                    where t.assignee_user_id = %s
                       or (t.mode = 'parallel' and t.chain @> %s::jsonb)
                       or exists (select 1 from approval a where a.task_id = t.task_id and a.approver_user_id = %s)
                    order by t.created_at desc limit 300""",
                (me, json.dumps([{"user_id": me}]), me),
            ).fetchall()
        ]
        runs = [
            dict(r)
            for r in conn.execute(
                """select run_id, workflow_id, state, subject_type, subject_id, principal, started_at, ended_at,
                          context->'inputs' as inputs, context->'vars' as vars
                     from workflow_run
                    where (subject_id = %s or principal->>'sub' = %s) and workflow_id not like 'demo.%%'
                    order by started_at desc limit 300""",
                (emp, me),
            ).fetchall()
        ]
        notes = [
            dict(r)
            for r in conn.execute(
                """select id, title, body, link, card, read_at, created_at from notification
                    where user_id = %s and channel = 'web' order by created_at desc limit 400""",
                (me,),
            ).fetchall()
        ]
        task_ids = {str(t["task_id"]) for t in tasks}
        run_ids = {str(r["run_id"]) for r in runs}
        # a notification about somebody else's task on one of my runs (the requester's "Update")
        other_task_ids: set[str] = set()
        parsed: list[tuple[dict[str, Any], str, str]] = []
        for n in notes:
            card = _json(n.get("card")) or {}
            card = card if isinstance(card, dict) else {}
            link = str(n.get("link") or "")
            tid = str(card.get("task_id") or "") or _first(_TASK_RE, link)
            rid = str(card.get("run_id") or "") or _first(_RUN_RE, link)
            parsed.append((n, tid, rid))
            if tid and tid not in task_ids:
                other_task_ids.add(tid)
        run_of_task: dict[str, str] = {}
        if other_task_ids:
            for r in conn.execute(
                "select task_id, run_id from human_task where task_id = any(%s)",
                (list(other_task_ids),),
            ).fetchall():
                if r["run_id"]:
                    run_of_task[str(r["task_id"])] = str(r["run_id"])
        folded: dict[str, list[dict[str, Any]]] = {}
        standalone: list[dict[str, Any]] = []
        for n, tid, rid in parsed:
            key: str | None = None
            if tid and tid in task_ids:
                key = f"task:{tid}"
            else:
                run_ref: str | None = rid or (run_of_task.get(tid) if tid else None)
                if run_ref and run_ref in run_ids:
                    key = f"request:{run_ref}"
            if key is None:
                standalone.append(n)
            else:
                folded.setdefault(key, []).append(n)
        states = self._state_rows(conn, me)
        names = self._names(
            conn,
            {str(t.get("requester_user_id") or "") for t in tasks}
            | {str((r.get("principal") or {}).get("sub") or "") for r in runs},
        )
        emp_names = self._employee_names(
            conn,
            {
                str(t.get("subject_id") or "")
                for t in tasks
                if (t.get("subject_type") or "employee") == "employee"
            },
        )
        items: list[Item] = []

        def message(n: dict[str, Any]) -> dict[str, Any]:
            return {
                "id": int(n["id"]),
                "title": n["title"],
                "body": n["body"],
                "link": n.get("link"),
                "created_at": n["created_at"].isoformat(),
                "read_at": _iso(n.get("read_at")),
            }

        for t in tasks:
            ctx = _json(t.get("context")) or {}
            ctx = ctx if isinstance(ctx, dict) else {}
            key = f"task:{t['task_id']}"
            msgs = folded.get(key, [])
            changed = max([t["created_at"]] + [m["created_at"] for m in msgs])
            st = states.get(("task", str(t["task_id"])), {})
            is_open = t["status"] == "open"
            decided_by_me = conn.execute(
                "select 1 from approval where task_id = %s and approver_user_id = %s limit 1",
                (t["task_id"], me),
            ).fetchone()
            mine_now = is_open and (
                t.get("assignee_user_id") == me
                or (t.get("mode") == "parallel" and decided_by_me is None)
            )
            wf_id = None
            if t.get("run_id"):
                wf_row = conn.execute(
                    "select workflow_id from workflow_run where run_id = %s", (t["run_id"],)
                ).fetchone()
                wf_id = str(wf_row["workflow_id"]) if wf_row else None
            confidential = waiting.is_confidential(wf_id, t)
            requester = str(t.get("requester_user_id") or "")
            subject_id = str(t.get("subject_id") or "")
            subject_name = None if confidential else emp_names.get(subject_id)
            asked_by = None
            if requester and not confidential:
                asked_by = {
                    "user_id": requester,
                    "name": "you" if requester == me else names.get(requester, requester),
                }
            kind_label = TASK_KIND_LABELS.get(str(t["kind"]), str(t["kind"]))
            if is_open:
                summary = (
                    f"Waiting for your decision ({kind_label})"
                    if mine_now
                    else f"{kind_label.capitalize()} in progress"
                )
            else:
                summary = f"{kind_label.capitalize()}: {t['status']}"
            items.append(
                Item(
                    key=key,
                    kind="task",
                    id=str(t["task_id"]),
                    title=waiting.strip_number(
                        str(ctx.get("title") or t.get("action") or t["kind"])
                    ),
                    summary=summary,
                    live=is_open,
                    changed_at=changed,
                    created_at=t["created_at"],
                    state=str(t["status"]),
                    read_at=st.get("read_at"),
                    deleted_at=st.get("deleted_at"),
                    run_id=t.get("run_id"),
                    task_id=str(t["task_id"]),
                    workflow_id=wf_id,
                    subject_type=t.get("subject_type"),
                    subject_id=subject_id or None,
                    subject_name=subject_name,
                    asked_by=asked_by,
                    waiting_on="you" if mine_now else "",
                    needs_my_decision=mine_now,
                    reserved=bool(t.get("decision_id")) or t.get("reason_code") == "reserved",
                    step_up=bool(ctx.get("step_up_required")),
                    confidential=confidential,
                    notification_ids=[int(m["id"]) for m in msgs],
                    messages=[message(m) for m in msgs],
                )
            )
        for r in runs:
            key = f"request:{r['run_id']}"
            msgs = folded.get(key, [])
            changed = max(
                [r["started_at"]]
                + ([r["ended_at"]] if r["ended_at"] else [])
                + [m["created_at"] for m in msgs]
            )
            st = states.get(("request", str(r["run_id"])), {})
            live = r["state"] in LIVE_RUN_STATES
            wf_id = str(r["workflow_id"])
            confidential = waiting.is_confidential(wf_id)
            starter = str((r.get("principal") or {}).get("sub") or "")
            waiting_on = ""
            wait_dict: dict[str, Any] | None = None
            if live:
                w = waiting.for_run(
                    conn,
                    str(r["run_id"]),
                    registry=self.registry,
                    viewer_emp_id=p.emp_id,
                    resolver=self.resolver,
                )
                waiting_on = w.text
                wait_dict = w.as_dict()
            title = self._workflow_title(wf_id)
            detail = self._request_detail(r)
            if detail:
                title = f"{title}: {detail}"
            if live:
                summary = f"Waiting on {waiting_on}" if waiting_on else "In progress"
            else:
                summary = {
                    "completed": "Completed",
                    "failed": "Failed",
                    "cancelled": "Cancelled",
                }.get(str(r["state"]), str(r["state"]))
            items.append(
                Item(
                    key=key,
                    kind="request",
                    id=str(r["run_id"]),
                    title=title,
                    summary=summary,
                    live=live,
                    changed_at=changed,
                    created_at=r["started_at"],
                    state=str(r["state"]),
                    read_at=st.get("read_at"),
                    deleted_at=st.get("deleted_at"),
                    run_id=str(r["run_id"]),
                    workflow_id=wf_id,
                    subject_type=r.get("subject_type"),
                    subject_id=r.get("subject_id"),
                    asked_by={
                        "user_id": starter,
                        "name": "you" if starter == me else names.get(starter, starter),
                    }
                    if starter
                    else None,
                    waiting_on=waiting_on,
                    waiting=wait_dict,
                    confidential=confidential,
                    notification_ids=[int(m["id"]) for m in msgs],
                    messages=[message(m) for m in msgs],
                )
            )
        for n in standalone:
            key = f"notification:{n['id']}"
            st = states.get(("notification", str(n["id"])), {})
            items.append(
                Item(
                    key=key,
                    kind="notification",
                    id=str(n["id"]),
                    title=str(n["title"]),
                    summary=str(n["body"] or "")[:160],
                    live=True,
                    changed_at=n["created_at"],
                    created_at=n["created_at"],
                    state="notice",
                    read_at=st.get("read_at") or n.get("read_at"),
                    deleted_at=st.get("deleted_at"),
                    run_id=_first(_RUN_RE, str(n.get("link") or "")) or None,
                    notification_ids=[int(n["id"])],
                    messages=[message(n)],
                    link=f"/inbox/{key}",
                )
            )
        return items

    @staticmethod
    def _request_detail(run: dict[str, Any]) -> str:
        """A short, non-sensitive description from the run's own inputs (leave dates, for one)."""
        vars_ = _json(run.get("vars")) or {}
        plan = vars_.get("plan") if isinstance(vars_, dict) else None
        if isinstance(plan, dict) and plan.get("from_date"):
            days = plan.get("working_days")
            what = str(plan.get("leave_name") or plan.get("leave_type") or "leave")
            start, end = _day(plan.get("from_date")), _day(plan.get("to_date"))
            span = f"{start} to {end}" if end and end != start else start
            if isinstance(days, int | float):
                unit = "day" if days == 1 else "days"
                return f"{days:g} {unit} {what}, {span}"
            return f"{what}, {span}"
        return ""

    def items(
        self, conn: psycopg.Connection[Any], p: Principal, folder: str = "inbox"
    ) -> list[Item]:
        if folder not in FOLDERS:
            raise InboxError(400, f"folder must be one of {', '.join(FOLDERS)}")
        chosen = [i for i in self.all_items(conn, p) if i.folder == folder]
        if folder == "inbox":
            chosen.sort(
                key=lambda i: (not i.unread, not i.needs_my_decision, -i.changed_at.timestamp())
            )
        else:
            chosen.sort(key=lambda i: -i.changed_at.timestamp())
        return chosen

    def summary(self, conn: psycopg.Connection[Any], p: Principal) -> dict[str, Any]:
        items = self.all_items(conn, p)
        inbox = [i for i in items if i.folder == "inbox"]
        return {
            "unread": sum(1 for i in inbox if i.unread),
            "open_tasks": sum(1 for i in inbox if i.needs_my_decision),
            "inbox": len(inbox),
            "completed": sum(1 for i in items if i.folder == "completed"),
            "deleted": sum(1 for i in items if i.folder == "deleted"),
        }

    def find(self, conn: psycopg.Connection[Any], p: Principal, key: str) -> Item:
        kind, item_id = parse_key(key)
        for item in self.all_items(conn, p):
            if item.kind == kind and item.id == item_id:
                return item
        raise InboxError(404, "that item is not in your inbox")

    # ---- the detail --------------------------------------------------------------------
    def detail(self, conn: psycopg.Connection[Any], p: Principal, key: str) -> dict[str, Any]:
        item = self.find(conn, p, key)
        out: dict[str, Any] = {
            "item": item.as_dict(),
            "task": None,
            "run": None,
            "chain": [],
            "waiting": None,
        }
        task_id = item.task_id
        run_id = item.run_id
        if item.kind == "notification" and item.messages:
            card_task = _TASK_RE.search(str(item.messages[0].get("link") or ""))
            task_id = card_task.group(0) if card_task else None
        task: dict[str, Any] | None = None
        if task_id:
            row = conn.execute("select * from human_task where task_id = %s", (task_id,)).fetchone()
            task = dict(row) if row else None
        if task and not run_id:
            run_id = task.get("run_id")
        run_row = (
            conn.execute("select * from workflow_run where run_id = %s", (run_id,)).fetchone()
            if run_id
            else None
        )
        wf_id = str(run_row["workflow_id"]) if run_row else item.workflow_id
        confidential = item.confidential or waiting.is_confidential(wf_id, task)
        if task is not None and not confidential:
            approvals = conn.execute(
                "select approval_id, approver_user_id, decision, reason, step_up_verified, channel, decided_at from approval where task_id = %s order by approval_id",
                (task_id,),
            ).fetchall()
            t = {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in task.items()}
            t["approvals"] = [{**dict(a), "decided_at": _iso(a["decided_at"])} for a in approvals]
            t["context"] = _mask_deep(_json(task.get("context")) or {})
            out["task"] = t
            w = waiting.for_task(conn, task, workflow_id=wf_id, resolver=self.resolver)
            out["chain"] = [c.as_dict() for c in w.chain]
            out["waiting"] = w.as_dict()
        if run_row is not None and not confidential:
            steps = [
                {
                    k: (
                        v.isoformat()
                        if isinstance(v, datetime)
                        else (float(v) if type(v).__name__ == "Decimal" else v)
                    )
                    for k, v in dict(s).items()
                }
                for s in conn.execute(
                    "select * from step_run where run_id = %s order by step_run_id", (run_id,)
                ).fetchall()
            ]
            open_tasks = [
                dict(r)
                for r in conn.execute(
                    "select * from human_task where run_id = %s and status = 'open' order by created_at",
                    (run_id,),
                ).fetchall()
            ]
            audit = [
                {**dict(a), "ts": _iso(a["ts"])}
                for a in conn.execute(
                    "select seq, ts, actor_type, actor_id, action, decision, output_summary, security from audit_event where run_id = %s order by seq",
                    (run_id,),
                ).fetchall()
            ]
            run = {
                k: (
                    v.isoformat()
                    if isinstance(v, datetime)
                    else (float(v) if type(v).__name__ == "Decimal" else v)
                )
                for k, v in dict(run_row).items()
            }
            ctx = _json(run.get("context")) or {}
            run["context"] = {
                "inputs": _mask_deep(ctx.get("inputs") if isinstance(ctx, dict) else {})
            }
            out["run"] = {
                "run": run,
                "steps": steps,
                "open_tasks": [
                    {
                        **{
                            k: (v.isoformat() if isinstance(v, datetime) else v)
                            for k, v in t.items()
                        },
                        "waiting": waiting.for_task(
                            conn, t, workflow_id=wf_id, resolver=self.resolver
                        ).as_dict(),
                    }
                    for t in open_tasks
                ],
                "audit": audit,
                "title": self._workflow_title(wf_id or ""),
            }
            if out["waiting"] is None:
                run_wait = waiting.for_run(
                    conn,
                    str(run_id),
                    registry=self.registry,
                    viewer_emp_id=p.emp_id,
                    resolver=self.resolver,
                ).as_dict()
                out["waiting"] = run_wait
                if run_wait.get("chain"):
                    out["chain"] = run_wait["chain"]
        if confidential:
            out["waiting"] = waiting.Waiting(
                kind="confidential", text=waiting.CONFIDENTIAL_TEXT, run_id=run_id
            ).as_dict()
            out["confidential_note"] = (
                "This matter is routed confidentially. The person handling it is not named here, "
                "and no model ever sees it."
            )
        out["can_decide"] = bool(task and task["status"] == "open" and item.needs_my_decision)
        out["requires_step_up"] = bool(
            task and (_json(task.get("context")) or {}).get("step_up_required")
        )
        out["can_delete"] = item.can_delete
        out["delete_blocked_reason"] = None if item.can_delete else DECIDE_FIRST
        out["delete_note"] = DELETE_NOTE
        out["links"] = {
            "inbox": f"/inbox/{item.key}",
            "run": f"/runs/{run_id}" if run_id and not confidential else None,
        }
        return out

    # ---- read / delete / restore -------------------------------------------------------
    def _upsert(
        self,
        conn: psycopg.Connection[Any],
        p: Principal,
        item: Item,
        *,
        read: bool | None = None,
        deleted: bool | None = None,
    ) -> None:
        now = datetime.now(UTC)
        conn.execute(
            """insert into inbox_item_state(user_id, item_kind, item_id, read_at, deleted_at)
               values (%s, %s, %s, %s, %s)
               on conflict (user_id, item_kind, item_id) do update set
                 read_at = case when %s then excluded.read_at else inbox_item_state.read_at end,
                 deleted_at = case when %s then excluded.deleted_at else inbox_item_state.deleted_at end,
                 updated_at = now()""",
            (
                p.user_id,
                item.kind,
                item.id,
                now if read else None,
                now if deleted else None,
                read is not None,
                deleted is not None,
            ),
        )

    def mark_read(self, conn: psycopg.Connection[Any], p: Principal, key: str) -> Item:
        item = self.find(conn, p, key)
        self._upsert(conn, p, item, read=True)
        if item.notification_ids:
            conn.execute(
                "update notification set read_at = coalesce(read_at, now()) where user_id = %s and id = any(%s)",
                (p.user_id, item.notification_ids),
            )
        return self.find(conn, p, key)

    def delete(self, conn: psycopg.Connection[Any], p: Principal, key: str) -> Item:
        item = self.find(conn, p, key)
        if not item.can_delete:
            raise InboxError(409, DECIDE_FIRST)
        self._upsert(conn, p, item, deleted=True)
        self._audit(conn, p, item, "inbox.item_deleted")
        return self.find(conn, p, key)

    def restore(self, conn: psycopg.Connection[Any], p: Principal, key: str) -> Item:
        item = self.find(conn, p, key)
        self._upsert(conn, p, item, deleted=False)
        self._audit(conn, p, item, "inbox.item_restored")
        return self.find(conn, p, key)

    @staticmethod
    def _audit(conn: psycopg.Connection[Any], p: Principal, item: Item, action: str) -> None:
        append(
            conn,
            AuditEvent(
                actor_type="human",
                actor_id=p.user_id,
                action=action,
                decision="INFO",
                run_id=item.run_id or "",
                subject_type="inbox_item",
                subject_id=item.key,
                output_summary={
                    "key": item.key,
                    "kind": item.kind,
                    "note": "inbox state only; the task, notification, run and audit rows are kept",
                },
            ),
        )


def _day(value: Any) -> str:
    """`2027-01-04` -> `04 Jan 2027`; anything else is shown as written."""
    try:
        return datetime.fromisoformat(str(value)).strftime("%d %b %Y") if value else ""
    except ValueError:
        return str(value)


def _first(pattern: re.Pattern[str], text: str) -> str:
    """The first match of the pattern in the text, or an empty string."""
    m = pattern.search(text)
    return m.group(0) if m else ""
