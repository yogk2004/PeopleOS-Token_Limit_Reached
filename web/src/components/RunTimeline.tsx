import { Link } from "react-router";
import { fmtDateTime, fmtInr, type AuditRow, type StepRow, type WaitingPerson } from "../lib/api";
import { Badge } from "./Badge";
import { ConfidenceMeter } from "./Confidence";
import { Timeline, type TimelineEvent } from "./Timeline";

/** One timeline event per step: what ran, who touched it, the policy decision, confidence and cost. */
export function stepEvents(steps: StepRow[]): TimelineEvent[] {
  return steps.map((s) => ({
    id: String(s.step_run_id),
    at: s.ended_at ?? s.started_at ?? new Date(0).toISOString(),
    title: <span><span className="font-semibold">{s.step_id}</span> <span className="text-ink-3">· {s.step_type}{s.attempt > 1 ? ` · attempt ${s.attempt}` : ""}</span></span>,
    state: s.state,
    actor: s.human_touch ? `human (${s.human_touch_kind ?? "touch"})` : s.step_type === "agent" ? `agent ${s.tier ?? ""} ${s.model ?? ""}`.trim() : s.step_type === "rule" ? "rule" : "kernel",
    detail: <StepDetail step={s} />,
  }));
}

export function auditEvents(audit: AuditRow[]): TimelineEvent[] {
  return audit.map((a) => ({
    id: `a${a.seq}`,
    at: a.ts,
    title: <span><span className="font-semibold">{a.action}</span> <span className="text-ink-3">· {a.actor_type} {a.actor_id}</span></span>,
    state: a.decision || undefined,
    security: a.security,
    detail: a.output_summary && Object.keys(a.output_summary).length ? <pre className="mt-1 max-w-xl overflow-x-auto text-[11px]">{JSON.stringify(a.output_summary)}</pre> : undefined,
  }));
}

export function RunTimeline({ steps }: { steps: StepRow[] }) {
  return <Timeline events={stepEvents(steps)} />;
}

export function StepDetail({ step }: { step: StepRow }) {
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

const STATUS_LABEL: Record<string, string> = { approved: "approved", declined: "declined", current: "deciding now", next: "next", escalated: "escalated to" };
const STATUS_TONE: Record<string, "ok" | "danger" | "warn" | "neutral" | "accent"> = { approved: "ok", declined: "danger", current: "warn", next: "neutral", escalated: "accent" };

/**
 * The approval chain as people, in order: "Step 1 of 2: Meera Rao (manager), deciding now; next:
 * Kavya Iyer (HR business partner)". Never a step id.
 */
export function ApprovalChain({ chain, position, total, className }: { chain: WaitingPerson[]; position?: number; total?: number; className?: string }) {
  if (!chain.length) return null;
  const n = total || chain.length;
  return (
    <ol className={className} aria-label="Approval chain">
      {chain.map((c) => (
        <li key={`${c.position}-${c.user_id}`} className="flex flex-wrap items-center gap-2 py-1.5 text-sm" data-testid="chain-step">
          {n > 1 && <span className="num w-20 shrink-0 text-xs text-ink-3">Step {c.position} of {n}</span>}
          <span className={c.status === "current" || c.status === "escalated" ? "font-semibold text-ink" : "text-ink-2"}>{c.name}</span>
          <span className="text-ink-3">({c.label})</span>
          <Badge tone={STATUS_TONE[c.status] ?? "neutral"} dot={c.status === "current"}>{STATUS_LABEL[c.status] ?? c.status}</Badge>
          {position === c.position && c.status === "current" && <span className="sr-only">(current step)</span>}
        </li>
      ))}
    </ol>
  );
}

export function RunLink({ runId, className }: { runId: string | null | undefined; className?: string }) {
  if (!runId) return null;
  return <Link to={`/runs/${runId}`} className={className ?? "text-sm font-semibold text-primary hover:underline"}>Open full run →</Link>;
}
