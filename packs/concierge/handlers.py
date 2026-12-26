"""What each intent does. Entitlements, dates and balances come from rules and the system of
record; every write is previewed and confirmed first; reserved decisions only ever get a link."""

from __future__ import annotations

import secrets
from datetime import date, timedelta
from typing import Any

from fastapi import HTTPException

from peopleos.kernel.channels.base import Action, OutboundMessage
from peopleos.kernel.db import DbContext
from peopleos.kernel.errors import KernelError, PolicyDenied
from peopleos.kernel.pdp.pdp import PolicyRequest
from peopleos.kernel.tasks.service import TaskError

LEAVE_NAMES = {"CL": "casual leave", "EL": "earned leave", "SL": "sick leave"}
Reply = tuple[OutboundMessage, dict[str, Any] | None]
NO_MODEL = "no model for the decision"


def _fmt(d: date) -> str:
    return d.strftime("%a %d %b %Y")


def _mod(k: Any, pack: str, file: str) -> Any:
    return k.registry.load_module(pack, file)


# ---- help -------------------------------------------------------------------------------------
def help_text(p: Any) -> Reply:
    lines = [
        "I can help with:",
        "• Leave: “leave balance”, or “2 days casual leave from 2027-01-05”.",
        "• Policy questions from the handbook, with sources: “what is the work from home policy?”",
        "• Status: “status” lists your requests and who they are waiting on.",
        "• Resignation: “I want to resign” starts the process; a named human decides.",
    ]
    if p.has_role("manager", "hr_bp", "hr_ops", "hr_head", "it_head", "finance_controller"):
        lines.append(
            "• Approvals: “tasks”, then “approve <task id> because <reason>”. "
            "Reserved decisions open the secure page instead."
        )
    return (
        OutboundMessage(
            "\n".join(lines),
            kind="answer",
            footnote="Every action passes the policy check. Nothing is auto-approved.",
        ),
        None,
    )


# ---- leave ------------------------------------------------------------------------------------
def leave_balance(k: Any, p: Any) -> Reply:
    if not p.emp_id:
        return OutboundMessage("This account has no employee record.", kind="error"), None
    data = _mod(k, "leave", "api.py").balance_for(k, p, p.emp_id)
    facts = [
        (
            f"{LEAVE_NAMES[t].capitalize()} ({t})",
            f"{data['balances'][t]:g} of {data['entitlements'][t]} days",
        )
        for t in ("CL", "EL", "SL")
    ]
    return (
        OutboundMessage(
            "Your leave balances today:",
            kind="answer",
            facts=facts,
            footnote="From the leave ledger (system of record) · " + NO_MODEL,
            link="/leave",
        ),
        None,
    )


def leave_request(k: Any, p: Any, text: str, slots: Any, today: date) -> Reply:
    if not p.emp_id:
        return OutboundMessage("This account has no employee record.", kind="error"), None
    nlu = _mod(k, "concierge", "nlu.py")
    lt = slots.leave_type or nlu.leave_type(text) or "CL"
    from_d, to_d = slots.from_date, slots.to_date or slots.from_date
    if from_d is None:
        return (
            OutboundMessage(
                f"Which dates? For example “{LEAVE_NAMES[lt]} from 2027-01-05 to 2027-01-06” or "
                "“sick leave tomorrow”.",
                kind="answer",
            ),
            None,
        )
    assert to_d is not None
    if to_d < from_d:
        from_d, to_d = to_d, from_d
    cal = k.calendar
    working = cal.working_days_between(from_d - timedelta(days=1), to_d)
    if working == 0:
        return (
            OutboundMessage(
                f"{_fmt(from_d)} to {_fmt(to_d)} falls on weekends or holidays; there is no "
                "working day to book.",
                kind="answer",
            ),
            None,
        )
    data = _mod(k, "leave", "api.py").balance_for(k, p, p.emp_id)
    balance = float(data["balances"][lt])
    after = balance - working
    if after < 0:
        verdict = (
            f"That is {abs(after):g} day(s) beyond your balance, so the policy owner (HR) must "
            "approve it as an exception."
        )
    elif lt == "EL" and working > 3 and (from_d - today).days < 7:
        verdict = "Earned leave over three days at short notice goes to your manager for one tap."
    else:
        verdict = "Within entitlement: the rule approves it, no human needed."
    token = secrets.token_urlsafe(6)
    text_out = (
        f"{LEAVE_NAMES[lt].capitalize()} from {_fmt(from_d)} to {_fmt(to_d)} is {working} working "
        f"day(s). Your balance is {balance:g} days; {after:g} after this request. {verdict} Submit?"
    )
    pending = {
        "type": "leave.request",
        "token": token,
        "request": {
            "leave_type": lt,
            "from_date": from_d.isoformat(),
            "to_date": to_d.isoformat(),
            "reason": text[:300],
        },
    }
    msg = OutboundMessage(
        text_out,
        kind="confirm",
        facts=[
            ("Type", LEAVE_NAMES[lt]),
            ("Dates", f"{_fmt(from_d)} to {_fmt(to_d)}"),
            ("Working days", str(working)),
            ("Balance after", f"{after:g} days"),
        ],
        actions=[
            Action("confirm", "Yes, submit", value=f"confirm:{token}", style="primary"),
            Action("cancel", "Change", value="cancel"),
        ],
        footnote="Entitlement check by rule leave.entitlement_check · " + NO_MODEL,
    )
    return msg, pending


# ---- resignation ------------------------------------------------------------------------------
def resign(k: Any, p: Any, text: str, today: date) -> Reply:
    if not p.emp_id:
        return OutboundMessage("This account has no employee record.", kind="error"), None
    with k.db.tx(ctx=DbContext.system()) as conn:
        row = conn.execute(
            """select e.band_key, e.status, m.first_name as m_first, m.last_name as m_last
                 from employment e
                 left join employment me on me.emp_id = e.manager_emp_id and me.valid_to is null
                 left join person m on m.person_id = me.person_id
                where e.emp_id = %s and e.valid_to is null""",
            (p.emp_id,),
        ).fetchone()
    if row is None:
        return OutboundMessage("I cannot find your current employment record.", kind="error"), None
    if row["status"] in ("on_notice", "exited"):
        return (
            OutboundMessage(
                "A resignation is already on record for you. Say “status” to follow it.",
                kind="answer",
            ),
            None,
        )
    band = k.company.band(row["band_key"])
    earliest = today + timedelta(days=band.notice_days)
    manager = " ".join(x for x in (row["m_first"], row["m_last"]) if x) or "your reporting manager"
    token = secrets.token_urlsafe(6)
    msg = OutboundMessage(
        "I'm sorry to hear that. I can start the process; I cannot accept it. Your notice is "
        f"{band.notice_days} days, so the earliest last working day is about {_fmt(earliest)}. "
        f"{manager} will review first, then HR. Start?",
        kind="confirm",
        facts=[
            ("Notice", f"{band.notice_days} days"),
            ("Earliest last day", _fmt(earliest)),
            ("Reviewed by", f"{manager}, then HR"),
        ],
        actions=[
            Action("confirm", "Yes, start", value=f"confirm:{token}", style="danger"),
            Action("cancel", "Not now", value="cancel"),
        ],
        footnote="Reserved: resignation.accept · a named human decides · every step audited",
    )
    pending = {
        "type": "resign",
        "token": token,
        "request": {"note": text[:500], "manager": manager},
    }
    return msg, pending


# ---- confirm / cancel -------------------------------------------------------------------------
def confirm(k: Any, p: Any, pending: dict[str, Any], channel: str) -> Reply:
    kind = pending.get("type")
    req = dict(pending.get("request") or {})
    try:
        if kind == "leave.request":
            res = _mod(k, "leave", "api.py").request_leave_for(
                k,
                p,
                p.emp_id,
                req["leave_type"],
                date.fromisoformat(req["from_date"]),
                date.fromisoformat(req["to_date"]),
                req.get("reason", ""),
            )
            run = (res.get("started_runs") or [""])[0]
            return (
                OutboundMessage(
                    "Submitted. The entitlement rule decides now and the ledger updates itself; I "
                    "will post the outcome here.",
                    kind="answer",
                    facts=[
                        (
                            "Request",
                            f"{LEAVE_NAMES[req['leave_type']]} {req['from_date']} to {req['to_date']}",
                        )
                    ],
                    footnote="Rule: leave.entitlement_check · " + NO_MODEL,
                    link=f"/leave?run={run}" if run else "/leave",
                ),
                None,
            )
        if kind == "resign":
            res = _mod(k, "exit", "api.py").file_resignation(
                k, p, p.emp_id, note=req.get("note", "")
            )
            run = (res.get("started_runs") or [""])[0]
            return (
                OutboundMessage(
                    f"Submitted to {req.get('manager') or 'your manager'} and then HR. Nothing is "
                    "final until they decide. I will update you here.",
                    kind="answer",
                    footnote="Reserved: resignation.accept · approver named · all steps audited",
                    link=f"/exit?run={run}" if run else "/exit",
                ),
                None,
            )
    except HTTPException as exc:
        return OutboundMessage(f"Not submitted: {exc.detail}", kind="error"), None
    except KernelError as exc:
        return OutboundMessage(f"Not submitted: {exc}", kind="error"), None
    return OutboundMessage("I do not know how to carry out that confirmation.", kind="error"), None


# ---- status / tasks / decide --------------------------------------------------------------------
def status(k: Any, p: Any) -> Reply:
    with k.db.tx(ctx=DbContext.system()) as conn:
        runs = conn.execute(
            """select run_id, workflow_id, state, started_at from workflow_run
                where subject_id = %s or principal->>'sub' = %s
                order by started_at desc limit 6""",
            (p.emp_id or "-", p.user_id),
        ).fetchall()
        facts: list[tuple[str, str]] = []
        for r in runs:
            wf = k.registry.workflows.get(r["workflow_id"])
            title = (wf.title if wf and wf.title else r["workflow_id"]).strip()
            tasks = conn.execute(
                "select assignee_name, kind from human_task where run_id = %s and status = 'open'",
                (r["run_id"],),
            ).fetchall()
            waiting = conn.execute(
                "select step_id from step_run where run_id = %s and state in ('human','waiting','paused')",
                (r["run_id"],),
            ).fetchall()
            detail = str(r["state"])
            if tasks:
                names = ", ".join(str(t["assignee_name"] or "a named approver") for t in tasks)
                detail += f"; with {names}"
            elif waiting:
                detail += "; waiting on " + ", ".join(str(w["step_id"]) for w in waiting)
            facts.append((f"{title} · {r['started_at']:%d %b}", detail))
    if not facts:
        return OutboundMessage("You have no requests yet.", kind="answer"), None
    return OutboundMessage("Your recent requests:", kind="answer", facts=facts, link="/runs"), None


def my_tasks(k: Any, p: Any) -> Reply:
    with k.db.tx(ctx=p.to_db_context()) as conn:
        d = k.pdp.decide(
            conn,
            PolicyRequest(p, action="read:tasks", resource_type="human_task", purpose="chat inbox"),
        )
        if not d.allowed:
            return OutboundMessage(f"Not allowed: {d.reason}", kind="error"), None
        tasks = [
            t for t in k.tasks.inbox(conn, p, status="open") if t["assignee_user_id"] == p.user_id
        ]
    if not tasks:
        return OutboundMessage("Nothing is waiting for you.", kind="answer"), None
    facts = []
    reserved_any = False
    for t in tasks:
        title = (t.get("context") or {}).get("title") or t.get("action") or t["kind"]
        if _is_reserved(t):
            reserved_any = True
            facts.append((str(title), f"{t['task_id']} · reserved: decide on the secure page"))
        else:
            facts.append((str(title), f"reply: approve {t['task_id']} because <reason>"))
    actions = [Action("inbox", "Open inbox", url="/")] if reserved_any else []
    return (
        OutboundMessage(
            f"{len(tasks)} task(s) assigned to you:",
            kind="answer",
            facts=facts,
            actions=actions,
            link="/",
            footnote="A reason is always required. Reserved decisions need re-authentication.",
        ),
        None,
    )


def _is_reserved(task: dict[str, Any]) -> bool:
    ctx = task.get("context") or {}
    return (
        bool(task.get("decision_id"))
        or task.get("reason_code") == "reserved"
        or bool(ctx.get("step_up_required"))
    )


def decide(k: Any, p: Any, task_id: str, decision: str, reason: str, channel: str) -> Reply:
    if not reason.strip():
        return (
            OutboundMessage(
                f"A reason is required: “{'approve' if decision == 'approved' else 'reject'} {task_id} because <reason>”.",
                kind="answer",
            ),
            None,
        )
    with k.db.tx(ctx=DbContext.system()) as conn:
        try:
            task = k.tasks.get(conn, task_id)
        except TaskError:
            return OutboundMessage(f"I cannot find a task {task_id}.", kind="error"), None
        if _is_reserved(task):
            return (
                OutboundMessage(
                    "This is a reserved decision. It needs re-authentication on the secure page; "
                    "chat alone never completes it.",
                    kind="link",
                    link=f"/?task={task_id}",
                    actions=[
                        Action(
                            "open", "Open the secure page", url=f"/?task={task_id}", style="primary"
                        )
                    ],
                    footnote="Guardrail: reserved approvals require step-up authentication.",
                ),
                None,
            )
        d = k.pdp.decide(
            conn,
            PolicyRequest(
                p,
                action="task.decide",
                resource_type="human_task",
                resource_id=task_id,
                is_write=True,
            ),
        )
        if not d.allowed:
            return OutboundMessage(f"Not allowed: {d.reason}", kind="error"), None
        try:
            task = k.tasks.decide(conn, task_id, p, decision, reason.strip(), None, channel=channel)
        except (TaskError, PolicyDenied, KernelError) as exc:
            return OutboundMessage(f"Not recorded: {exc}", kind="error"), None
    title = (task.get("context") or {}).get("title") or task.get("action") or task["kind"]
    return (
        OutboundMessage(
            f"Recorded: {decision} on “{title}”. It is in the audit chain and the workflow resumes.",
            kind="answer",
            footnote=f"Decided by you over {channel}; reason stored with the approval.",
        ),
        None,
    )


# ---- policy question / complaint --------------------------------------------------------------
def policy_question(k: Any, p: Any, text: str, channel: str) -> Reply:
    hd = _mod(k, "helpdesk", "api.py")
    try:
        res = hd.ask_question(k, p, text, channel, record_message=False)
    except HTTPException as exc:
        return OutboundMessage(f"I could not take that question: {exc.detail}", kind="error"), None
    if res.get("kind") == "complaint":
        return complaint_reply(str(res.get("route_type")), str(res.get("complaint_id"))), None
    run = (res.get("started_runs") or [""])[0]
    return (
        OutboundMessage(
            "Looking that up in the handbook. I will answer here with the sources in a moment; "
            "if I am not sure, your HR business partner reviews the answer first.",
            kind="pending",
            link=f"/chat?run={run}" if run else None,
        ),
        None,
    )


ROUTE_WORDS = {
    "posh": "the Internal Committee (POSH)",
    "whistleblower": "the compliance lead",
    "grievance": "the Head of HR",
}


def complaint_reply(route_type: str, complaint_id: str) -> OutboundMessage:
    return OutboundMessage(
        "Thank you for telling me. This has been routed confidentially to "
        f"{ROUTE_WORDS.get(route_type, 'the responsible officer')}. No model and no chat log "
        f"holds the text; only they can read it. Reference {complaint_id}.",
        kind="answer",
        footnote="Model-blind route · stored encrypted in the ICC vault",
    )


# ---- dispatch ---------------------------------------------------------------------------------
def dispatch(
    k: Any,
    p: Any,
    intent: str,
    text: str,
    slots: Any,
    channel: str,
    today: date,
    intents: list[Any],
) -> Reply:
    for idef in intents:
        if idef.name == intent and idef.handler:
            file, _, func = idef.handler.partition(":")
            fn = getattr(k.registry.load_module(idef.pack, file), func)
            out = fn(k, p, text, slots, channel)
            return out if isinstance(out, tuple) else (out, None)
    if intent == "leave.balance":
        return leave_balance(k, p)
    if intent == "leave.request":
        return leave_request(k, p, text, slots, today)
    if intent == "resign":
        return resign(k, p, text, today)
    if intent == "status":
        return status(k, p)
    if intent == "tasks":
        return my_tasks(k, p)
    if intent == "policy.question":
        return policy_question(k, p, text, channel)
    return help_text(p)
