import { useCallback, useEffect, useState, type FormEvent } from "react";
import { useNavigate } from "react-router";
import { PageHeader } from "../components/AppShell";
import { Badge, StateBadge } from "../components/Badge";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { DataTable } from "../components/DataTable";
import { EmptyState } from "../components/EmptyState";
import { Input, Textarea } from "../components/Field";
import { Tabs } from "../components/Tabs";
import { useToast } from "../components/Toast";
import { api, fmtDate, fmtDateTime, fmtInr, plusDaysIso } from "../lib/api";
import { useAuth } from "../lib/auth";

interface JourneyRow {
  run_id: string;
  subject_id: string;
  state: string;
  started_at: string;
  ended_at: string | null;
  cost_inr: number | null;
  name_token?: string | null;
  title?: string | null;
  team?: string | null;
  steps_done?: number;
  steps_parked?: number;
  back_office_touches?: number;
  waiting_on?: string | null;
  waiting_step?: string | null;
}
interface NotStarted { emp_id: string; name_token: string; title: string; join_date: string | null }

const DOC_TYPES = ["pan_card", "aadhaar", "relieving_letter", "address_proof", "education_certificate", "bank_proof"];
const POLICIES = ["code_of_conduct", "posh", "it_acceptable_use", "leave_policy", "data_protection"];

export function OnboardingPage() {
  const { me } = useAuth();
  const toast = useToast();
  const navigate = useNavigate();
  const isHr = (me?.roles ?? []).some((r) => r === "hr_ops" || r === "hr_head");
  const [runs, setRuns] = useState<JourneyRow[] | null>(null);
  const [notStarted, setNotStarted] = useState<NotStarted[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<"journeys" | "actions">("journeys");

  const load = useCallback(async () => {
    try {
      const r = await api<{ runs: JourneyRow[]; not_started: NotStarted[] }>("/api/onboarding/journeys");
      setRuns(r.runs);
      setNotStarted(r.not_started);
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setRuns([]);
    }
  }, []);
  useEffect(() => { void load(); }, [load]);

  const start = async (emp_id: string) => {
    try {
      await api("/api/onboarding/start", { body: { emp_id, join_date: plusDaysIso(21) } });
      toast.ok("Journey started", `${emp_id}: fifteen steps, two light touches, agents do the rest.`);
      window.setTimeout(() => void load(), 1000);
    } catch (e) {
      toast.error("Could not start", e instanceof Error ? e.message : String(e));
    }
  };

  return (
    <>
      <PageHeader eyebrow="Onboarding" title="Onboarding" lead="Fifteen steps from offer to the day-30 check-in. Agents verify documents from features extracted in code, provision through connectors and nudge; the manager confirms once." actions={<Button variant="secondary" onClick={() => void load()}>Refresh</Button>} />
      <Card padded={false} animate={false}>
        <Tabs className="px-3 pt-1" value={tab} onChange={(v) => setTab(v as typeof tab)} items={[{ id: "journeys", label: isHr ? "All journeys" : "My journey", count: runs?.length }, { id: "actions", label: isHr ? "Not started" : "My to-dos", count: isHr ? notStarted.length : undefined }]} />
        {tab === "journeys" && (error ? (
          <EmptyState title="Could not load" body={error} />
        ) : (
          <DataTable<JourneyRow>
            loading={runs === null}
            rows={runs ?? []}
            rowKey={(r) => r.run_id}
            onRowClick={(r) => navigate(`/runs/${r.run_id}`)}
            caption="Onboarding journeys"
            empty={<EmptyState title="No journeys yet" body={isHr ? "Start one from the Not started tab." : "HR starts your journey after the offer is accepted."} />}
            columns={[
              { key: "who", header: "Joiner", render: (r) => <span className="font-semibold text-ink">{r.name_token ?? r.subject_id}</span> },
              { key: "role", header: "Role / team", render: (r) => [r.title, r.team].filter(Boolean).join(" · ") || "–" },
              { key: "progress", header: "Steps", mono: true, render: (r) => (r.steps_done !== undefined ? `${r.steps_done} done · ${r.steps_parked ?? 0} parked` : "–") },
              { key: "touch", header: "Back-office touches", render: (r) => (r.back_office_touches === undefined ? "–" : <Badge tone={r.back_office_touches ? "warn" : "ok"}>{r.back_office_touches}</Badge>) },
              { key: "state", header: "State", render: (r) => <StateBadge state={r.state} /> },
              { key: "waiting", header: "Waiting on", render: (r) => r.waiting_on ? <span className="font-semibold text-ink">{r.waiting_on}</span> : <span className="text-ink-3">–</span> },
              { key: "cost", header: "Cost", mono: true, align: "right", render: (r) => fmtInr(r.cost_inr) },
              { key: "started", header: "Started", mono: true, align: "right", render: (r) => fmtDateTime(r.started_at) },
            ]}
          />
        ))}
        {tab === "actions" && (isHr ? (
          <DataTable<NotStarted>
            rows={notStarted}
            rowKey={(r) => r.emp_id}
            caption="Pre-boarding joiners without a journey"
            empty={<EmptyState title="Everyone is on a journey" body="New pre-boarding records appear here." />}
            columns={[
              { key: "who", header: "Joiner", render: (r) => <span className="font-semibold text-ink">{r.name_token}</span> },
              { key: "title", header: "Role", render: (r) => r.title },
              { key: "join", header: "Join date", mono: true, nowrap: true, render: (r) => fmtDate(r.join_date) },
              { key: "go", header: "", align: "right", render: (r) => <Button size="sm" onClick={() => void start(r.emp_id)}>Start journey</Button> },
            ]}
          />
        ) : (
          <JoinerActions empId={me?.emp_id ?? ""} onDone={() => void load()} />
        ))}
      </Card>
    </>
  );
}

function JoinerActions({ empId, onDone }: { empId: string; onDone: () => void }) {
  const toast = useToast();
  const [doc, setDoc] = useState({ doc_type: "pan_card", text: "", issuer: "", issued_on: "" });
  const [docs, setDocs] = useState<Array<typeof doc>>([]);
  const [acks, setAcks] = useState<string[]>([]);
  const [reply, setReply] = useState("");
  const [busy, setBusy] = useState<string | null>(null);

  const post = async (label: string, path: string, body?: unknown) => {
    setBusy(label);
    try {
      await api(path, { method: "POST", body: body ?? {} });
      toast.ok(label, "Recorded; the waiting step resumes.");
      onDone();
    } catch (e) {
      toast.error(`${label} failed`, e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  if (!empId) return <EmptyState title="No employee record" body="Only joiners have onboarding to-dos." />;
  return (
    <div className="grid gap-6 p-4 lg:grid-cols-3">
      <Card eyebrow="Step 3" title="Documents" animate={false}>
        <form onSubmit={(e: FormEvent) => { e.preventDefault(); setDocs([...docs, doc]); setDoc({ ...doc, text: "", issuer: "", issued_on: "" }); }} className="flex flex-col gap-3">
          <Input label="Document type" list="doc-types" value={doc.doc_type} onChange={(e) => setDoc({ ...doc, doc_type: e.target.value })} required />
          <datalist id="doc-types">{DOC_TYPES.map((d) => <option key={d} value={d} />)}</datalist>
          <Textarea label="Document text (synthetic)" rows={3} value={doc.text} onChange={(e) => setDoc({ ...doc, text: e.target.value })} hint="Only features extracted in code leave this field; the text itself is never stored or sent to a model." />
          <Input label="Issuer" value={doc.issuer} onChange={(e) => setDoc({ ...doc, issuer: e.target.value })} />
          <Input label="Issued on" type="date" value={doc.issued_on} onChange={(e) => setDoc({ ...doc, issued_on: e.target.value })} />
          <Button type="submit" variant="secondary" size="sm">Add to batch ({docs.length})</Button>
        </form>
        <Button className="mt-3" loading={busy === "Documents submitted"} disabled={!docs.length} onClick={() => void post("Documents submitted", `/api/onboarding/${empId}/documents`, { documents: docs.map((d) => ({ doc_type: d.doc_type, text: d.text, issuer: d.issuer || null, issued_on: d.issued_on || null })), consent: true }).then(() => setDocs([]))}>
          Submit {docs.length} document(s) with consent
        </Button>
      </Card>
      <Card eyebrow="Step 10" title="Policies" animate={false}>
        <ul className="space-y-2 text-sm">
          {POLICIES.map((p) => (
            <li key={p}>
              <label className="flex items-center gap-2">
                <input type="checkbox" checked={acks.includes(p)} onChange={(e) => setAcks(e.target.checked ? [...acks, p] : acks.filter((x) => x !== p))} />
                {p.replace(/_/g, " ")}
              </label>
            </li>
          ))}
        </ul>
        <Button className="mt-3" loading={busy === "Policies acknowledged"} disabled={!acks.length} onClick={() => void post("Policies acknowledged", `/api/onboarding/${empId}/acknowledge`, { policies: acks })}>Acknowledge</Button>
        <Button className="mt-3 ml-2" variant="secondary" loading={busy === "Marked ready"} onClick={() => void post("Marked ready", `/api/onboarding/${empId}/ready`)}>I am ready for day one</Button>
      </Card>
      <Card eyebrow="Step 15" title="Day-30 check-in" animate={false}>
        <Textarea label="How is it going?" rows={5} value={reply} onChange={(e) => setReply(e.target.value)} hint="A small model summarises sentiment and themes for HR; identifiers are masked first." />
        <Button className="mt-3" loading={busy === "Check-in sent"} disabled={!reply.trim()} onClick={() => void post("Check-in sent", `/api/onboarding/${empId}/checkin`, { reply }).then(() => setReply(""))}>Send check-in</Button>
      </Card>
    </div>
  );
}
