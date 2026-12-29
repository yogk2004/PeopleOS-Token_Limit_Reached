import { useCallback, useEffect, useState, type FormEvent } from "react";
import { useNavigate } from "react-router";
import { PageHeader } from "../components/AppShell";
import { Badge, StateBadge } from "../components/Badge";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { DataTable } from "../components/DataTable";
import { EmptyState } from "../components/EmptyState";
import { Input, Select, Textarea } from "../components/Field";
import { useToast } from "../components/Toast";
import { api, fmtDate, fmtDateTime, fmtInr, todayIso } from "../lib/api";
import { useAuth } from "../lib/auth";

interface ExitRow {
  run_id: string;
  subject_id: string;
  state: string;
  started_at: string;
  ended_at: string | null;
  cost_inr: number | null;
  name_token: string | null;
  title: string | null;
  last_working_day: string | null;
  settlement_due: string | null;
  fnf_components: string[] | null;
  released: string | null;
  steps_done: number;
  reserved_decisions: number;
  back_office_touches: number;
  waiting_on: string | null;
  waiting_step?: string | null;
}

const REASONS = ["better_offer", "career_change", "relocation", "personal", "higher_studies", "health", "manager", "compensation", "other"].map((r) => ({ value: r, label: r.replace(/_/g, " ") }));

export function ExitPage() {
  const { me } = useAuth();
  const toast = useToast();
  const navigate = useNavigate();
  const isHr = (me?.roles ?? []).some((r) => r === "hr_ops" || r === "hr_head" || r === "finance_owner");
  const [rows, setRows] = useState<ExitRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [form, setForm] = useState({ resignation_date: todayIso(), requested_last_working_day: "", reason_category: "personal", note: "" });
  const [interview, setInterview] = useState("");
  const [busy, setBusy] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const r = await api<{ runs: ExitRow[] }>("/api/exit/journeys");
      setRows(r.runs);
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setRows([]);
    }
  }, []);
  useEffect(() => { void load(); }, [load]);

  const resign = async (e: FormEvent) => {
    e.preventDefault();
    setBusy("resign");
    try {
      await api("/api/exit/resign", { body: { ...form, requested_last_working_day: form.requested_last_working_day || null } });
      toast.ok("Resignation submitted", "Your manager and then HR decide; nothing is final until they do.");
      window.setTimeout(() => void load(), 1200);
    } catch (err) {
      toast.error("Not submitted", err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(null);
    }
  };

  const sendInterview = async () => {
    if (!me?.emp_id) return;
    setBusy("interview");
    try {
      await api(`/api/exit/${me.emp_id}/interview`, { body: { answers: interview } });
      toast.ok("Thank you", "Your answers are summarised for HR with identifiers masked.");
      setInterview("");
    } catch (err) {
      toast.error("Not recorded", err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(null);
    }
  };

  const mine = (rows ?? []).filter((r) => r.subject_id === me?.emp_id);
  return (
    <>
      <PageHeader eyebrow="Resignation & exit" title="Resignation and exit" lead="Acceptance, release date and the final payment are reserved decisions made by named people with re-authentication. Notice, encashment, gratuity and the T-minus settlement timeline come from rules." actions={<Button variant="secondary" onClick={() => void load()}>Refresh</Button>} />
      {/* The exits table has eleven columns, so the cards sit beside it only when the content area is wide
          enough (a container query, not the viewport); elsewhere they come first. */}
      <div className="@container">
      <div className="grid gap-6 @min-[96rem]:grid-cols-[360px_minmax(0,1fr)]">
        <div className="flex max-w-2xl flex-col gap-6 @min-[96rem]:max-w-none">
          <Card eyebrow="Reserved decision" title="Resign" animate={false}>
            {me?.emp_id ? (
              mine.some((r) => r.state !== "cancelled" && r.state !== "failed") ? (
                <EmptyState title="On record" body="Your resignation is in progress. Follow it in the exits table or say “status” in Chat." />
              ) : (
                <form onSubmit={(e) => void resign(e)} className="flex flex-col gap-3">
                  <Input label="Resignation date" type="date" value={form.resignation_date} onChange={(e) => setForm({ ...form, resignation_date: e.target.value })} required />
                  <Input label="Requested last working day" type="date" value={form.requested_last_working_day} min={form.resignation_date} onChange={(e) => setForm({ ...form, requested_last_working_day: e.target.value })} hint="Leave empty for the full notice period; an earlier day asks for a release-date decision." />
                  <Select label="Reason" options={REASONS} value={form.reason_category} onChange={(e) => setForm({ ...form, reason_category: e.target.value })} />
                  <Textarea label="Note" rows={3} value={form.note} onChange={(e) => setForm({ ...form, note: e.target.value })} placeholder="Optional; identifiers are masked." />
                  <Button type="submit" variant="danger" loading={busy === "resign"}>Submit resignation</Button>
                  <p className="text-xs text-ink-3">The agent prepares facts and a draft; your manager and then HR accept. No model decides, nothing is auto-approved.</p>
                </form>
              )
            ) : (
              <EmptyState title="No employee record" body="Only employees can resign here." />
            )}
          </Card>
          {me?.emp_id && mine.length > 0 && (
            <Card eyebrow="Whenever you are ready" title="Exit interview" animate={false}>
              <Textarea label="Your answers" rows={5} value={interview} onChange={(e) => setInterview(e.target.value)} hint="Summarised into themes for HR; the raw text is masked first." />
              <Button className="mt-3" variant="secondary" loading={busy === "interview"} disabled={!interview.trim()} onClick={() => void sendInterview()}>Send</Button>
            </Card>
          )}
        </div>
        <Card padded={false} animate={false} eyebrow="Journeys" title={isHr ? "All exits" : "Your exit"}>
          {error ? (
            <EmptyState title="Could not load" body={error} />
          ) : (
            <DataTable<ExitRow>
              loading={rows === null}
              rows={rows ?? []}
              rowKey={(r) => r.run_id}
              onRowClick={(r) => navigate(`/runs/${r.run_id}`)}
              caption="Exit journeys"
              empty={<EmptyState title="No exits" body="Resignations filed here or in chat appear with their settlement timeline." />}
              columns={[
                { key: "who", header: "Leaver", render: (r) => <span className="font-semibold text-ink">{r.name_token ?? r.subject_id}</span> },
                { key: "title", header: "Role", render: (r) => r.title ?? "–" },
                { key: "lwd", header: "Last working day", mono: true, nowrap: true, render: (r) => fmtDate(r.last_working_day) },
                { key: "due", header: "Settlement due", mono: true, nowrap: true, render: (r) => fmtDate(r.settlement_due) },
                { key: "fnf", header: "F&F draft", render: (r) => (r.fnf_components ? <Badge tone="info">{r.fnf_components.length} components</Badge> : "–") },
                { key: "released", header: "Paid", render: (r) => (r.released === "true" ? <Badge tone="ok">released</Badge> : <Badge tone="neutral">pending</Badge>) },
                { key: "reserved", header: "Reserved decisions", align: "right", mono: true, render: (r) => r.reserved_decisions },
                { key: "state", header: "State", render: (r) => <StateBadge state={r.state} /> },
                { key: "waiting", header: "Waiting on", render: (r) => r.waiting_on ? <span className="font-semibold text-ink">{r.waiting_on}</span> : <span className="text-ink-3">–</span> },
                { key: "cost", header: "Cost", mono: true, align: "right", render: (r) => fmtInr(r.cost_inr) },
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
