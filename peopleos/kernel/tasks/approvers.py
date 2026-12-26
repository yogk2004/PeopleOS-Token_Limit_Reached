"""Resolve approver roles to named people using the org chart.

`reporting_manager` and `hr_bp` come from the subject's employment and org-unit rows;
`hiring_manager` and `recruiter` from the requisition (named in the task context, in the step's
inputs or evidence, or found through a candidate subject); `policy_owner` from the company's
policy-owner map; every other role name from the company's role holders. Requester, subject and approver are always
distinct: when a role resolves to a conflicting person the resolver walks up to that person's
manager, then to the configured escalation role, and finally to the Head of HR.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import psycopg

from peopleos.company.loader import CompanyConfig
from peopleos.kernel.errors import KernelError


class NoApprover(KernelError):
    pass


@dataclass(frozen=True)
class Approver:
    role: str
    user_id: str
    name: str
    emp_id: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "user_id": self.user_id,
            "name": self.name,
            "emp_id": self.emp_id,
        }


def _context_value(context: dict[str, Any], key: str) -> str | None:
    """A value from the task context: the top level first, then the step's inputs and evidence."""
    for bag in (context, context.get("inputs"), context.get("evidence")):
        if isinstance(bag, dict) and bag.get(key):
            return str(bag[key])
    return None


class ApproverResolver:
    def __init__(self, company: CompanyConfig) -> None:
        self.company = company

    # ---- lookups ----------------------------------------------------------------------
    def _person(self, conn: psycopg.Connection[Any], emp_id: str | None) -> Approver | None:
        if not emp_id:
            return None
        row = conn.execute(
            """select u.user_id, u.emp_id, p.first_name, p.last_name, e.status
                 from user_account u
                 join person p on p.person_id = u.person_id
                 join employment e on e.emp_id = u.emp_id and e.valid_to is null
                where u.emp_id = %s and u.kind = 'human' and u.active""",
            (emp_id,),
        ).fetchone()
        if row is None or row["status"] in ("exited", "archived"):
            return None
        return Approver(
            "", row["user_id"], f"{row['first_name']} {row['last_name']}", row["emp_id"]
        )

    def _by_email(self, conn: psycopg.Connection[Any], email: str | None) -> Approver | None:
        if not email:
            return None
        row = conn.execute(
            "select emp_id from user_account where lower(email) = lower(%s) and kind = 'human' and active",
            (email,),
        ).fetchone()
        return self._person(conn, row["emp_id"]) if row else None

    def _employment(self, conn: psycopg.Connection[Any], emp_id: str) -> dict[str, Any] | None:
        return conn.execute(
            "select emp_id, manager_emp_id, org_unit_id from employment where emp_id = %s and valid_to is null",
            (emp_id,),
        ).fetchone()

    def manager_of(self, conn: psycopg.Connection[Any], emp_id: str) -> Approver | None:
        emp = self._employment(conn, emp_id)
        if not emp:
            return None
        return self._person(conn, emp["manager_emp_id"])

    def _requisition(
        self, conn: psycopg.Connection[Any], context: dict[str, Any]
    ) -> dict[str, Any] | None:
        """The requisition a task is about: named in the context (top level, step inputs or
        evidence) or reached through a candidate subject."""
        req_id = _context_value(context, "requisition_id") or _context_value(context, "req_id")
        if not req_id and context.get("subject_type") == "candidate" and context.get("subject_id"):
            row = conn.execute(
                "select req_id from candidate where cand_id = %s", (str(context["subject_id"]),)
            ).fetchone()
            req_id = row["req_id"] if row else None
        if not req_id:
            return None
        return conn.execute(
            "select req_id, hiring_manager_emp_id, recruiter_emp_id from requisition where req_id = %s",
            (req_id,),
        ).fetchone()

    def hr_bp_for(self, conn: psycopg.Connection[Any], emp_id: str) -> Approver | None:
        emp = self._employment(conn, emp_id)
        unit_id = emp["org_unit_id"] if emp else None
        seen = 0
        while unit_id and seen < 6:
            unit = conn.execute(
                "select unit_id, parent_id, hr_bp_emp_id from org_unit where unit_id = %s",
                (unit_id,),
            ).fetchone()
            if not unit:
                break
            if unit["hr_bp_emp_id"]:
                found = self._person(conn, unit["hr_bp_emp_id"])
                if found:
                    return found
            unit_id = unit["parent_id"]
            seen += 1
        return self._by_email(conn, self.company.role_holder("hr_bp"))

    def _for_role(
        self,
        conn: psycopg.Connection[Any],
        role: str,
        subject_emp_id: str,
        context: dict[str, Any],
        department: str | None,
    ) -> Approver | None:
        if role == "reporting_manager":
            return self.manager_of(conn, subject_emp_id) if subject_emp_id else None
        if role == "hr_bp":
            return (
                self.hr_bp_for(conn, subject_emp_id)
                if subject_emp_id
                else self._by_email(conn, self.company.role_holder("hr_bp", department))
            )
        if role in ("hiring_manager", "recruiter"):
            column = f"{role}_emp_id"
            emp_id = _context_value(context, column)
            if not emp_id:
                req = self._requisition(conn, context)
                emp_id = req[column] if req else None
            if not emp_id and role == "recruiter":
                return self._by_email(conn, self.company.role_holder("recruiter", department))
            return self._person(conn, emp_id)
        if role == "policy_owner":
            domain = str(
                context.get("policy_domain") or (context.get("action") or "").split(".")[0]
            )
            owner_role = self.company.policy_owner_role(domain)
            if owner_role == "policy_owner":
                owner_role = "hr_head"
            return self._for_role(conn, owner_role, subject_emp_id, context, department)
        if role.startswith("user:"):
            row = conn.execute(
                "select emp_id from user_account where user_id = %s", (role[5:],)
            ).fetchone()
            return self._person(conn, row["emp_id"]) if row else None
        return self._by_email(conn, self.company.role_holder(role, department))

    # ---- public -----------------------------------------------------------------------
    def resolve(
        self,
        conn: psycopg.Connection[Any],
        roles: list[str],
        *,
        subject_emp_id: str = "",
        subject_user_id: str = "",
        requester_user_id: str = "",
        context: dict[str, Any] | None = None,
        escalate_to: str = "hr_head",
        subject_type: str = "",
        subject_id: str = "",
    ) -> list[Approver]:
        context = dict(context or {})
        if subject_type and subject_id:
            context.setdefault("subject_type", subject_type)
            context.setdefault("subject_id", subject_id)
        department = None
        if subject_emp_id:
            emp = self._employment(conn, subject_emp_id)
            if emp and emp["org_unit_id"]:
                unit = conn.execute(
                    "select unit_id, kind, parent_id from org_unit where unit_id = %s",
                    (emp["org_unit_id"],),
                ).fetchone()
                dep_unit = (
                    unit["parent_id"]
                    if unit and unit["kind"] == "team"
                    else (unit["unit_id"] if unit else None)
                )
                if dep_unit and str(dep_unit).startswith("dept:"):
                    department = str(dep_unit)[5:]
        excluded = {x for x in (subject_user_id, requester_user_id) if x}
        chosen: list[Approver] = []
        for role in roles:
            cand = self._for_role(conn, role, subject_emp_id, context, department)
            hops = 0
            while (
                cand is not None
                and (cand.user_id in excluded or any(c.user_id == cand.user_id for c in chosen))
                and hops < 4
            ):
                cand = self.manager_of(conn, cand.emp_id)
                hops += 1
            if (
                cand is None
                or cand.user_id in excluded
                or any(c.user_id == cand.user_id for c in chosen)
            ):
                cand = self._for_role(conn, escalate_to, subject_emp_id, context, department)
            if (
                cand is None
                or cand.user_id in excluded
                or any(c.user_id == cand.user_id for c in chosen)
            ):
                cand = self._by_email(conn, self.company.role_holder("hr_head"))
                if cand is not None and (
                    cand.user_id in excluded or any(c.user_id == cand.user_id for c in chosen)
                ):
                    cand = self._by_email(conn, self.company.role_holder("ceo"))
            if cand is None or cand.user_id in excluded:
                raise NoApprover(f"no distinct human approver for role {role}")
            chosen.append(Approver(role, cand.user_id, cand.name, cand.emp_id))
        return chosen
