import { useCallback, useEffect, useState } from "react";
import { Link, useParams } from "react-router";
import { PageHeader } from "../components/AppShell";
import { Badge, StateBadge } from "../components/Badge";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { EmptyState } from "../components/EmptyState";
import { ApprovalChain, auditEvents, stepEvents } from "../components/RunTimeline";
import { StatTile } from "../components/StatTile";
import { Timeline } from "../components/Timeline";
import { api, fmtDateTime, fmtInr, taskTitle, workflowTitle, type RunDetail } from "../lib/api";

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
  const { run, steps, open_tasks, audit, waiting } = data;
  const touches = Array.from(new Set(steps.filter((s) => s.human_touch).map((s) => s.human_touch_kind ?? "human")));
  const events = stepEvents(steps);
  const auditRows = auditEvents(audit);

  return (
    <>
      <PageHeader eyebrow={<Link to="/runs">← Runs</Link>} title={workflowTitle(run.workflow_id)} lead={<span className="num">{run.run_id} · {run.subject_type} {run.subject_id} · started {fmtDateTime(run.started_at)}</span>} actions={<><StateBadge state={run.state} /><Button variant="secondary" onClick={() => void load()}>Refresh</Button></>} />
      <div className="mb-6 grid gap-4 sm:grid-cols-4">
        <StatTile label="Steps" value={steps.filter((s) => s.state === "done").length} unit={`/ ${steps.length}`} hint="done" />
        <StatTile label="Cost" value={fmtInr(run.cost_inr)} hint="measured from the ledger" />
        <StatTile label="Human touches" value={touches.length ? touches.join(", ") : "none"} hint={data.back_office_touch ? "back office involved" : "no back-office touch"} />
        <StatTile label="Waiting on" value={waiting?.text ?? (open_tasks.length ? "named people" : "nobody")} hint={waiting?.kind === "human" ? "a named person decides" : waiting?.kind === "wait" ? "an event or a date" : waiting?.kind === "confidential" ? "handler not named" : "no human task is open"} />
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
                      <span>Waiting on <span className="font-semibold text-ink">{t.waiting?.text ?? t.assignee_name ?? "a named approver"}</span></span>
                      {t.decision_id && <Badge tone="accent">reserved</Badge>}
                      <Link to={`/inbox/task:${t.task_id}`} className="ml-auto">Open in Inbox →</Link>
                    </div>
                    {t.waiting && t.waiting.chain.length > 1 && <ApprovalChain chain={t.waiting.chain} position={t.waiting.position} total={t.waiting.total} className="mt-2 divide-y divide-line text-xs" />}
                    {t.waiting?.next_text && <p className="mt-1 text-xs text-ink-3">{t.waiting.next_text}</p>}
                  </li>
                ))}
              </ul>
            )}
          </Card>
          <Card eyebrow="Hash-chained" title="Audit" animate={false}>
            {auditRows.length ? <Timeline events={auditRows} /> : <p className="text-sm text-ink-3">No audit rows visible to you for this run.</p>}
          </Card>
        </div>
      </div>
    </>
  );
}
