import { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router";
import { PageHeader } from "../components/AppShell";
import { StateBadge } from "../components/Badge";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { DataTable } from "../components/DataTable";
import { EmptyState } from "../components/EmptyState";
import { Select } from "../components/Field";
import { api, fmtDateTime, fmtInr, workflowTitle, type RunRow } from "../lib/api";

const STATES = ["", "running", "waiting", "paused", "completed", "failed", "cancelled"];

export function RunsPage() {
  const navigate = useNavigate();
  const [rows, setRows] = useState<RunRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [state, setState] = useState("");
  const [workflow, setWorkflow] = useState("");

  const load = useCallback(async () => {
    try {
      const r = await api<RunRow[]>("/api/runs", { query: { state: state || undefined, workflow: workflow || undefined, limit: 100 } });
      setRows(r);
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setRows([]);
    }
  }, [state, workflow]);
  useEffect(() => { void load(); }, [load]);

  const workflows = Array.from(new Set((rows ?? []).map((r) => r.workflow_id))).sort();
  return (
    <>
      <PageHeader eyebrow="System of record" title="Runs" lead="Every workflow run with its steps, policy decisions, human touches and measured cost. HR sees all runs; everyone sees their own." actions={<Button variant="secondary" onClick={() => void load()}>Refresh</Button>} />
      <Card padded={false} animate={false}>
        <div className="flex flex-wrap gap-3 border-b border-line p-3">
          <Select label="State" className="w-44" options={STATES.map((s) => ({ value: s, label: s || "any" }))} value={state} onChange={(e) => setState(e.target.value)} />
          <Select label="Workflow" className="w-64" options={[{ value: "", label: "any" }, ...workflows.map((w) => ({ value: w, label: workflowTitle(w) }))]} value={workflow} onChange={(e) => setWorkflow(e.target.value)} />
        </div>
        {error ? (
          <EmptyState title="Could not load runs" body={error} />
        ) : (
          <DataTable<RunRow>
            loading={rows === null}
            rows={rows ?? []}
            rowKey={(r) => r.run_id}
            onRowClick={(r) => navigate(`/runs/${r.run_id}`)}
            caption="Workflow runs"
            empty={<EmptyState title="No runs" body="Start something: a leave request, a resignation, an onboarding journey, or a question in Chat." />}
            columns={[
              { key: "wf", header: "Workflow", render: (r) => <span className="font-semibold text-ink">{workflowTitle(r.workflow_id)}</span> },
              { key: "subject", header: "Subject", mono: true, render: (r) => `${r.subject_type ?? ""} ${r.subject_id ?? ""}`.trim() || "–" },
              { key: "state", header: "State", render: (r) => <StateBadge state={r.state} /> },
              { key: "waiting", header: "Waiting on", render: (r) => r.waiting_on ? <span className="font-semibold text-ink">{r.waiting_on}</span> : <span className="text-ink-3">–</span> },
              { key: "cost", header: "Cost (measured)", mono: true, align: "right", render: (r) => fmtInr(r.cost_inr) },
              { key: "started", header: "Started", mono: true, align: "right", render: (r) => fmtDateTime(r.started_at) },
              { key: "ended", header: "Ended", mono: true, align: "right", render: (r) => fmtDateTime(r.ended_at) },
              { key: "id", header: "Run", mono: true, render: (r) => r.run_id },
            ]}
          />
        )}
      </Card>
    </>
  );
}
