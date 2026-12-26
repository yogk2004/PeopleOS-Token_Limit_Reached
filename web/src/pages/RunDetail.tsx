import { useCallback, useEffect, useState } from "react";
import { Link, useParams } from "react-router";
import { PageHeader } from "../components/AppShell";
import { Badge, StateBadge } from "../components/Badge";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { ConfidenceMeter } from "../components/Confidence";
import { EmptyState } from "../components/EmptyState";
import { StatTile } from "../components/StatTile";
import { Timeline, type TimelineEvent } from "../components/Timeline";
import { api, fmtDateTime, fmtInr, taskTitle, workflowTitle, type RunDetail, type StepRow } from "../lib/api";

export function RunDetailPage() {
  const { runId = "" } = useParams();
  const [data, setData] = useState<RunDetail | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setData(await api<RunDetail>(`/api/runs/${runId}`));
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, [runId]);
  useEffect(() => { void load(); }, [load]);

  if (error) return <EmptyState title="Run not available" body={error} action={<Link to="/runs">Back to runs</Link>} />;
  if (!data) return <div className="skeleton h-40 w-full" />;
  const { run, steps, open_tasks, audit } = data;
  const touches = Array.from(new Set(steps.filter((s) => s.human_touch).map((s) => s.human_touch_kind ?? "human")));
  const events: TimelineEvent[] = steps.map((s) => ({
    id: String(s.step_run_id),
    at: fmtDateTime(s.ended_at ?? s.started_at),
    title: <span><span className="font-semibold">{s.step_id}</span> <span className="text-ink-3">· {s.step_type}{s.attempt > 1 ? ` · attempt ${s.attempt}` : ""}</span></span>,
    state: s.state,
    actor: s.human_touch ? `human (${s.human_touch_kind ?? "touch"})` : s.step_type === "agent" ? `agent ${s.tier ?? ""} ${s.model ?? ""}`.trim() : s.step_type === "rule" ? "rule" : "kernel",
    detail: <StepDetail step={s} />,
  }));
  const auditEvents: TimelineEvent[] = audit.map((a) => ({
    id: `a${a.seq}`,
    at: fmtDateTime(a.ts),
    title: <span><span className="font-semibold">{a.action}</span> <span className="text-ink-3">· {a.actor_type} {a.actor_id}</span></span>,
    state: a.decision || undefined,
    security: a.security,
    detail: a.output_summary && Object.keys(a.output_summary).length ? <pre className="mt-1 max-w-xl overflow-x-auto text-[11px]">{JSON.stringify(a.output_summary)}</pre> : undefined,
  }));

  return (
    <>
      <PageHeader eyebrow={<Link to="/runs">← Runs</Link>} title={workflowTitle(run.workflow_id)} lead={<span className="num">{run.run_id} · {run.subject_type} {run.subject_id} · started {fmtDateTime(run.started_at)}</span>} actions={<><StateBadge state={run.state} /><Button variant="secondary" onClick={() => void load()}>Refresh</Button></>} />
      <div className="mb-6 grid gap-4 sm:grid-cols-4">
        <StatTile label="Steps" value={steps.filter((s) => s.state === "done").length} unit={`/ ${steps.length}`} hint="done" />
        <StatTile label="Cost" value={fmtInr(run.cost_inr)} hint="measured from the ledger" />
        <StatTile label="Human touches" value={touches.length ? touches.join(", ") : "none"} hint={data.back_office_touch ? "back office involved" : "no back-office touch"} />
        <StatTile label="Open tasks" value={open_tasks.length} hint="waiting on named people" />
      </div>
      {run.error && <p role="alert" className="mb-4 rounded-md bg-danger-500/10 px-3 py-2 text-sm text-danger-700">{run.error}</p>}
      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_380px]">
        <Card eyebrow="Steps" title="What happened" animate={false}>
          <Timeline events={events} />
        </Card>
        <div className="flex flex-col gap-6">
          <Card eyebrow="Waiting" title="Open tasks" animate={false}>
            {open_tasks.length === 0 ? (
              <p className="text-sm text-ink-3">No human task is open on this run.</p>
            ) : (
              <ul className="space-y-2 text-sm">
                {open_tasks.map((t) => (
                  <li key={t.task_id} className="rounded-md bg-surface-2 p-3">
                    <div className="font-semibold text-ink">{taskTitle(t)}</div>
                    <div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-ink-2">
                      <span>with {t.assignee_name ?? t.assignee_user_id ?? "a named chain"}</span>
                      {t.decision_id && <Badge tone="accent">reserved</Badge>}
                      <Link to="/" className="ml-auto">Open inbox →</Link>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </Card>
          <Card eyebrow="Hash-chained" title="Audit" animate={false}>
            {auditEvents.length ? <Timeline events={auditEvents} /> : <p className="text-sm text-ink-3">No audit rows visible to you for this run.</p>}
          </Card>
        </div>
      </div>
    </>
  );
}

function StepDetail({ step }: { step: StepRow }) {
  const pdp = step.pdp_decision;
  return (
    <div className="mt-1 flex flex-col gap-1 text-xs text-ink-2">
      {pdp?.decision && <span>policy: <Badge tone={pdp.decision === "ALLOW" ? "ok" : pdp.decision === "DENY" ? "danger" : "warn"}>{pdp.decision}</Badge> {pdp.reason_code ?? ""}</span>}
      {step.confidence !== null && step.step_type === "agent" && <ConfidenceMeter value={Number(step.confidence)} threshold={0.7} calibrated={Boolean((step.output as { calibrated?: boolean } | null)?.calibrated)} className="max-w-sm" />}
      {step.wait_event && <span>waiting for event <code>{step.wait_event}</code>{step.wait_until ? ` until ${fmtDateTime(step.wait_until)}` : ""}</span>}
      {step.error && <span className="text-danger-700">{step.error}</span>}
      {Number(step.cost_inr) > 0 && <span className="num">cost {fmtInr(step.cost_inr)}</span>}
    </div>
  );
}
