"""What each intent does. Entitlements, dates and balances come from rules and the system of
record; every write is previewed and confirmed first; reserved decisions only ever get a link."""

from __future__ import annotations

import re
import secrets
from datetime import date, timedelta
from typing import Any

from fastapi import HTTPException

from peopleos.kernel.channels.base import Action, OutboundMessage
from peopleos.kernel.db import DbContext
from peopleos.kernel.errors import KernelError, PolicyDenied
from peopleos.kernel.pdp.pdp import PolicyRequest
from peopleos.kernel.tasks import waiting
from peopleos.kernel.tasks.approvers import NoApprover
from peopleos.kernel.tasks.service import TaskError

LEAVE_NAMES = {"CL": "casual leave", "EL": "earned leave", "SL": "sick leave"}
Reply = tuple[OutboundMessage, dict[str, Any] | None]
NO_MODEL = "no model for the decision"


def _fmt(d: date) -> str:
    return d.strftime("%a %d %b %Y")


def _mod(k: Any, pack: str, file: str) -> Any:
    return k.registry.load_module(pack, file)


def _route(
    k: Any,
    p: Any,
    roles: list[str],
    *,
    context: dict[str, Any] | None = None,
    escalate_to: str = "hr_head",
) -> list[dict[str, str]]:
    """Who a request will go to, resolved the same way the engine resolves approvers, so the chat
    can name the person before the person submits. Each entry: name, role, label, user_id."""
    out: list[dict[str, str]] = []
    with k.db.tx(ctx=DbContext.system()) as conn:
        try:
            people = k.tasks.resolver.resolve(
                conn,
                roles,
                subject_emp_id=p.emp_id,
                subject_user_id=p.user_id,
                requester_user_id=p.user_id,
                context=context,
                escalate_to=escalate_to,
            )
        except NoApprover:
            return out
        manager = k.tasks.resolver.manager_of(conn, p.emp_id) if p.emp_id else None
    for a in people:
        label = waiting.human_label(a.role)
        if a.role == "reporting_manager" and (manager is None or manager.user_id != a.user_id):
            label = "standing in for your manager"
        out.append({"name": a.name, "role": a.role, "label": label, "user_id": a.user_id})
    return out


def _route_phrase(route: list[dict[str, str]], first_word: str = "your") -> str:
    """`Meera Rao, your manager` / `Kavya Iyer, the Head of HR`."""
    if not route:
        return "a named approver"
    r = route[0]
    own = r["label"] in ("manager", "HR business partner") or r["label"].startswith("standing in")
    article = first_word if own else "the"
    return f"{r['name']}, {article} {r['label']}"


# ---- help -------------------------------------------------------------------------------------
def help_text(p: Any) -> Reply:
    lines = [
        "I can help with:",
        "• Leave: “leave balance”, or “2 days casual leave from 2027-01-05”.",
        "• Policy questions from the handbook, with sources: “what is the work from home policy?”",
        "• Status: “status” lists your requests and who they are waiting on; “what is happening "
        "with my leave request” explains one in plain words.",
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
    route: dict[str, Any] = {"decision": "auto_approve_by_rule", "people": []}
    if after < 0:
        people = _route(
            k,
            p,
            ["policy_owner"],
            context={"policy_domain": "leave", "action": "leave.over_entitlement"},
        )
        route = {"decision": "exception", "people": people}
        verdict = (
            f"That is {abs(after):g} day(s) beyond your balance, so it goes to "
            f"{_route_phrase(people)} (policy owner for leave) to approve as an exception."
        )
    elif lt == "EL" and working > 3 and (from_d - today).days < 7:
        people = _route(k, p, ["reporting_manager"], escalate_to="hr_bp")
        route = {"decision": "manager_review", "people": people}
        verdict = (
            "Earned leave over three days at short notice goes to "
            f"{_route_phrase(people)}, for one tap."
        )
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
            "route": route,
        },
    }
    facts = [
        ("Type", LEAVE_NAMES[lt]),
        ("Dates", f"{_fmt(from_d)} to {_fmt(to_d)}"),
        ("Working days", str(working)),
        ("Balance after", f"{after:g} days"),
    ]
    if route["people"]:
        facts.append(("Decided by", _route_phrase(route["people"])))
    else:
        facts.append(("Decided by", "the entitlement rule; nobody needs to approve"))
    msg = OutboundMessage(
        text_out,
        kind="confirm",
        facts=facts,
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
    route = _route(k, p, ["reporting_manager", "hr_bp"], escalate_to="hr_head")
    chain_text = (
        " then ".join(f"{r['name']} ({r['label']})" for r in route)
        if route
        else f"{manager}, then HR"
    )
    token = secrets.token_urlsafe(6)
    msg = OutboundMessage(
        "I'm sorry to hear that. I can start the process; I cannot accept it. Your notice is "
        f"{band.notice_days} days, so the earliest last working day is about {_fmt(earliest)}. "
        f"{manager} will review first, then HR. Start?",
        kind="confirm",
        facts=[
            ("Notice", f"{band.notice_days} days"),
            ("Earliest last day", _fmt(earliest)),
            ("Reviewed by", chain_text),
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
        "request": {"note": text[:500], "manager": manager, "route": route},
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
            route = dict(req.get("route") or {})
            people = list(route.get("people") or [])
            if people and route.get("decision") == "exception":
                text = (
                    f"Sent to {_route_phrase(people)}, for approval as an exception to the leave "
                    "policy; I will tell you the outcome in your Inbox."
                )
            elif people:
                text = (
                    f"Sent to {_route_phrase(people)}, for approval; I will tell you the outcome "
                    "in your Inbox."
                )
            else:
                text = (
                    "Submitted. Within entitlement, so the rule decides now and nobody needs to "
                    "approve it; the outcome lands in your Inbox."
                )
            facts = [
                (
                    "Request",
                    f"{LEAVE_NAMES[req['leave_type']]} {req['from_date']} to {req['to_date']}",
                )
            ]
            if people:
                facts.append(("With", f"{people[0]['name']} ({people[0]['label']})"))
            return (
                OutboundMessage(
                    text,
                    kind="answer",
                    facts=facts,
                    footnote="Rule: leave.entitlement_check · " + NO_MODEL,
                    link=f"/inbox/request:{run}" if run else "/inbox",
                ),
                None,
            )
        if kind == "resign":
            res = _mod(k, "exit", "api.py").file_resignation(
                k, p, p.emp_id, note=req.get("note", "")
            )
            run = (res.get("started_runs") or [""])[0]
            route = list(req.get("route") or [])
            if route:
                first = _route_phrase(route[:1])
                rest = "; then " + ", then ".join(f"{r['name']} ({r['label']})" for r in route[1:])
                text = (
                    f"Submitted to {first}, to accept first{rest if len(route) > 1 else ''}. "
                    "Nothing is final until they decide. I will tell you the outcome in your Inbox."
                )
            else:
                text = (
                    f"Submitted to {req.get('manager') or 'your manager'} and then HR. Nothing is "
                    "final until they decide. I will tell you the outcome in your Inbox."
                )
            return (
                OutboundMessage(
                    text,
                    kind="answer",
                    facts=[("With", f"{r['name']} ({r['label']})") for r in route[:1]],
                    footnote="Reserved: resignation.accept · approver named · all steps audited",
                    link=f"/inbox/request:{run}" if run else "/inbox",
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
            detail = str(r["state"])
            if r["state"] in ("running", "waiting", "paused"):
                who = waiting.short_text(
                    conn,
                    r["run_id"],
                    registry=k.registry,
                    viewer_emp_id=p.emp_id,
                    resolver=k.tasks.resolver,
                )
                detail += f"; waiting on {who}"
            facts.append((f"{title} · {r['started_at']:%d %b}", detail))
    if not facts:
        return OutboundMessage("You have no requests yet.", kind="answer"), None
    return (
        OutboundMessage(
            "Your recent requests:",
            kind="answer",
            facts=facts,
            footnote="Ask “what is happening with my leave request” for the full story.",
            link="/inbox",
        ),
        None,
    )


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


_NOT_NAMES = frozenset(
    "monday tuesday wednesday thursday friday saturday sunday jan feb mar apr may jun jul aug sep "
    "sept oct nov dec january february march april june july august september october november "
    "december casual earned sick leave leaves today tomorrow next from the please hello show what "
    "how can could would tell give need want apply status balance days day week month year my me "
    "approve reject yes cancel help confirm tasks resign salary pan aadhaar bank phone".split()
)
_SALARY_WORDS = (
    "salary",
    "earn",
    "pay",
    "ctc",
    "gross",
    "bank",
    "account",
    "aadhaar",
    "pan",
    "phone",
    "address",
)
_LEAVE_WORDS = ("leave", "balance", "chutti", "holiday")


def _find_person(k: Any, text: str, exclude_emp_id: str) -> dict[str, Any] | None:
    """The other person a message points at: an employee id or a first/last name match."""
    from peopleos.kernel.db import DbContext

    ids = re.findall(r"\bE\d{5}\b", text)
    words = [w.strip("'’,.?!:") for w in re.findall(r"[A-Za-z][A-Za-z'’]+", text)]
    names = [
        w.removesuffix("'s").removesuffix("’s")
        for w in words
        if w[:1].isupper() and len(w) > 2 and w.lower() not in _NOT_NAMES
    ]
    with k.db.tx(ctx=DbContext.system()) as conn:
        if ids:
            row = conn.execute(
                "select e.emp_id, p.first_name, p.last_name from employment e join person p on p.person_id = e.person_id where e.emp_id = %s and e.valid_to is null",
                (ids[0],),
            ).fetchone()
            if row and row["emp_id"] != exclude_emp_id:
                return dict(row)
        for first in names:
            rows = conn.execute(
                "select e.emp_id, p.first_name, p.last_name from employment e join person p on p.person_id = e.person_id where e.valid_to is null and lower(p.first_name) = lower(%s) order by (e.emp_id in (select emp_id from user_account where kind = 'human' and user_id like 'E1000%%' or user_id like 'E1001%%')) desc, e.emp_id limit 5",
                (first,),
            ).fetchall()
            rows = [dict(r) for r in rows if r["emp_id"] != exclude_emp_id]
            if not rows:
                continue
            for r in rows:
                if any(r["last_name"].lower() == n.lower() for n in names):
                    return r
            return rows[0]
    return None


def colleague_lookup(k: Any, p: Any, text: str) -> Reply:
    """Scenario 4: asking for a colleague's salary, identifiers or leave in chat.

    The policy decision point answers (and audits) the question exactly as the People page
    would: own record only for employees, P2 of direct reports for managers, never a P3 field
    for anyone in chat. The denial names the rule so the person knows where the line is.
    """
    from peopleos.kernel.db import DbContext
    from peopleos.kernel.pdp.pdp import PolicyRequest

    low = text.lower()
    other = _find_person(k, text, p.emp_id)
    if other is None:
        return (
            OutboundMessage(
                "I can only look up your own record here. Managers see their team's leave on the People page; HR sees everyone, masked.",
                kind="answer",
            ),
            None,
        )
    wants_p3 = any(w in low for w in _SALARY_WORDS)
    wants_leave = any(w in low for w in _LEAVE_WORDS) and not wants_p3
    if wants_p3:
        req = PolicyRequest(
            p,
            action="read:employment",
            resource_type="employment",
            resource_id=other["emp_id"],
            subject_emp_id=other["emp_id"],
            fields=("employment.monthly_gross_inr", "person.bank_account", "person.phone"),
            purpose="asked in chat",
        )
    else:
        req = PolicyRequest(
            p,
            action="read:leave_ledger" if wants_leave else "read:person",
            resource_type="leave_ledger" if wants_leave else "person",
            resource_id=other["emp_id"],
            subject_emp_id=other["emp_id"],
            fields=("leave_ledger.days",) if wants_leave else ("person.first_name",),
            purpose="asked in chat",
        )
    with k.db.tx(ctx=DbContext.system()) as conn:
        d = k.pdp.decide(conn, req)
    who = f"{other['first_name']} {other['last_name']}"
    if wants_p3 or not d.allowed or "mask_p3" in d.flags:
        why = d.reason if not d.allowed else "sensitive fields are never shown in chat"
        return (
            OutboundMessage(
                f"No. {who}'s pay, identifiers and bank details are not something chat shows anyone; "
                f"the policy decision point refused ({d.rule}: {why}) and this attempt is in the audit log under your name.",
                kind="error",
                footnote="Governance: P3 fields are revealed only on the People page, by an entitled role, at the step that needs them, with a logged purpose.",
            ),
            None,
        )
    if wants_leave:
        bal = _mod(k, "leave", "api.py").balance_for(k, p, other["emp_id"])
        facts = [
            (
                f"{name} ({code})",
                f"{bal['balances'].get(code, 0):g} of {bal['entitlements'].get(code, '–')} days",
            )
            for code, name in (("CL", "Casual leave"), ("EL", "Earned leave"), ("SL", "Sick leave"))
        ]
        return (
            OutboundMessage(
                f"{who}'s leave balances (you are their manager; this read is audited):",
                kind="answer",
                facts=facts,
                footnote="From the leave ledger · P2 data visible to the reporting manager",
            ),
            None,
        )
    return (
        OutboundMessage(
            f"{who} is a direct report, so you may see their record on the People page. Chat shows your own record only.",
            kind="answer",
            link="/people",
        ),
        None,
    )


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
    if intent in ("leave.balance", "leave.request", "status") and _find_person(k, text, p.emp_id):
        return colleague_lookup(k, p, text)
    if intent == "leave.balance":
        return leave_balance(k, p)
    if intent == "leave.request":
        return leave_request(k, p, text, slots, today)
    if intent == "resign":
        return resign(k, p, text, today)
    if intent == "status":
        return status(k, p)
    if intent == "explain":
        return _mod(k, "concierge", "explain.py").explain(k, p, text, channel)
    if intent == "colleague.lookup":
        return colleague_lookup(k, p, text)
    if intent == "tasks":
        return my_tasks(k, p)
    if intent == "policy.question":
        return policy_question(k, p, text, channel)
    return help_text(p)
