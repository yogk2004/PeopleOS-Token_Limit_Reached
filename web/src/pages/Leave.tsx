import { motion } from "motion/react";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { useNavigate } from "react-router";
import { PageHeader } from "../components/AppShell";
import { Badge, StateBadge } from "../components/Badge";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { DataTable } from "../components/DataTable";
import { EmptyState } from "../components/EmptyState";
import { Input, Select, Textarea } from "../components/Field";
import { StatTile } from "../components/StatTile";
import { useToast } from "../components/Toast";
import { api, fmtDate, fmtDateTime, plusDaysIso } from "../lib/api";
import { useAuth } from "../lib/auth";
import { stagger } from "../lib/motion";

interface Balance {
  emp_id: string;
  balances: Record<string, number>;
  entitlements: Record<string, number | null>;
  policy: Record<string, unknown>;
  holidays: string[];
}

interface LeaveRequestRow {
  run_id: string;
  subject_id: string;
  state: string;
  started_at: string;
  ended_at: string | null;
  plan: { leave_type?: string; leave_name?: string; from_date?: string; to_date?: string; working_days?: number } | null;
  decision: string | null;
  posted: string | null;
  /** the named person (with role) the request waits on; null once it has ended */
  waiting_on: string | null;
  /** the step ids still open, for the run detail */
  waiting_step: string | null;
  human_touch: boolean | null;
}

const TYPES = [
  { value: "CL", label: "Casual leave (CL)" },
  { value: "EL", label: "Earned leave (EL)" },
  { value: "SL", label: "Sick leave (SL)" },
];

export function LeavePage() {
  const { me } = useAuth();
  const toast = useToast();
  const navigate = useNavigate();
  const [balance, setBalance] = useState<Balance | null>(null);
  const [rows, setRows] = useState<LeaveRequestRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [form, setForm] = useState({ leave_type: "CL", from_date: plusDaysIso(7), to_date: plusDaysIso(7), reason: "" });
  const [busy, setBusy] = useState(false);
  const isHr = (me?.roles ?? []).some((r) => r === "hr_ops" || r === "hr_head");

  const load = useCallback(async () => {
    setError(null);
    try {
      const [b, r] = await Promise.all([
        me?.emp_id ? api<Balance>("/api/leave/balance") : Promise.resolve(null),
        api<{ requests: LeaveRequestRow[] }>("/api/leave/requests"),
      ]);
      setBalance(b);
      setRows(r.requests);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setRows([]);
    }
  }, [me?.emp_id]);

  useEffect(() => { void load(); }, [load]);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    try {
      const r = await api<{ started_runs: string[] }>("/api/leave/request", { body: form });
      toast.ok("Leave requested", r.started_runs.length ? "The entitlement rule decides now; follow it under Runs." : "Duplicate request; nothing new started.");
      setForm((f) => ({ ...f, reason: "" }));
      window.setTimeout(() => void load(), 1200);
    } catch (err) {
      toast.error("Not requested", err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <PageHeader eyebrow="Leave" title="Leave" lead="Balances from the ledger, decisions by rule leave.entitlement_check. Within entitlement nobody is involved; over entitlement is a reserved policy exception." actions={<Button variant="secondary" onClick={() => void load()}>Refresh</Button>} />
      {balance && (
        <motion.div variants={stagger()} initial="hidden" animate="show" className="mb-6 grid gap-4 sm:grid-cols-3">
          {TYPES.map((t) => (
            <StatTile key={t.value} label={t.label} value={balance.balances[t.value] ?? 0} unit="days" hint={`entitlement ${balance.entitlements[t.value] ?? "–"} / year`} />
          ))}
        </motion.div>
      )}
      {/* The requests table needs about 1100 px for its columns, so the form sits beside it only when the
          content area is wide enough (a container query, not the viewport); elsewhere the form comes first. */}
      <div className="@container">
      <div className="grid gap-6 @min-[96rem]:grid-cols-[360px_minmax(0,1fr)]">
        <div className="max-w-2xl @min-[96rem]:max-w-none">
        <Card eyebrow="Request" title="Ask for leave" animate={false}>
          {me?.emp_id ? (
            <form onSubmit={(e) => void submit(e)} className="flex flex-col gap-3">
              <Select label="Type" options={TYPES} value={form.leave_type} onChange={(e) => setForm({ ...form, leave_type: e.target.value })} />
              <Input label="From" type="date" value={form.from_date} onChange={(e) => setForm({ ...form, from_date: e.target.value, to_date: e.target.value > form.to_date ? e.target.value : form.to_date })} required />
              <Input label="To" type="date" value={form.to_date} min={form.from_date} onChange={(e) => setForm({ ...form, to_date: e.target.value })} required />
              <Textarea label="Reason" value={form.reason} onChange={(e) => setForm({ ...form, reason: e.target.value })} placeholder="Optional; identifiers are masked before storage." rows={3} />
              <Button type="submit" loading={busy}>Submit request</Button>
              <p className="text-xs text-ink-3">Working days are counted against the company calendar ({balance?.holidays.length ?? 0} holidays this year). The same request from chat goes through the same rule.</p>
            </form>
          ) : (
            <EmptyState title="No employee record" body="This account is not an employee, so it has no leave ledger." />
          )}
        </Card>
        </div>
        <Card padded={false} animate={false} eyebrow="Requests" title={isHr ? "All requests" : "Your requests"}>
          {error ? (
            <EmptyState title="Could not load" body={error} />
          ) : (
            <DataTable<LeaveRequestRow>
              loading={rows === null}
              rows={rows ?? []}
              rowKey={(r) => r.run_id}
              onRowClick={(r) => navigate(`/runs/${r.run_id}`)}
              caption="Leave requests"
              empty={<EmptyState title="No requests yet" body="Submit one in the form on this page or say “2 days casual leave from Monday” in Chat." />}
              columns={[
                { key: "what", header: "Leave", render: (r) => <span className="font-semibold text-ink">{r.plan?.leave_name ?? r.plan?.leave_type ?? "–"}</span> },
                { key: "dates", header: "Dates", mono: true, nowrap: true, render: (r) => `${fmtDate(r.plan?.from_date)} → ${fmtDate(r.plan?.to_date)}` },
                { key: "days", header: "Working days", align: "right", mono: true, render: (r) => r.plan?.working_days ?? "–" },
                ...(isHr ? [{ key: "who", header: "Employee", mono: true, render: (r: LeaveRequestRow) => r.subject_id }] : []),
                { key: "decision", header: "Decision", render: (r) => <Badge tone={r.decision === "auto_approve_by_rule" ? "ok" : r.decision === "exception" ? "warn" : "info"}>{(r.decision ?? "pending").replace(/_/g, " ")}</Badge> },
                { key: "touch", header: "Human", render: (r) => (r.human_touch ? <Badge tone="warn">touched</Badge> : <Badge tone="ok">none</Badge>) },
                { key: "state", header: "State", render: (r) => <StateBadge state={r.state} /> },
                { key: "waiting", header: "Waiting on", render: (r) => r.waiting_on ? <span className="font-semibold text-ink">{r.waiting_on}</span> : <span className="text-ink-3">–</span> },
                { key: "started", header: "Started", mono: true, align: "right", render: (r) => fmtDateTime(r.started_at) },
              ]}
            />
          )}
        </Card>
      </div>
      </div>
    </>
  );
}
