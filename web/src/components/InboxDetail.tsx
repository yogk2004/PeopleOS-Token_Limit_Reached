import { useCallback, useEffect, useState } from "react";
import { api, ApiError, fmtDateTime, workflowTitle, type InboxDetailData, type WaitingInfo } from "../lib/api";
import { announceInboxChange } from "../lib/inbox";
import { ApprovalCard, type Decision } from "./ApprovalCard";
import { Badge, StateBadge } from "./Badge";
import { Button } from "./Button";
import { Dialog } from "./Dialog";
import { EmptyState } from "./EmptyState";
import { ApprovalChain, RunLink, RunTimeline, auditEvents } from "./RunTimeline";
import { Timeline } from "./Timeline";
import { useToast } from "./Toast";

const KIND_LABEL: Record<string, string> = { task: "Decision for you", request: "Your request", notification: "Notice" };

/**
 * One inbox item in full: what it is, who asked, who decides (the named chain and where it
 * stands), what happens next and when it times out, the run timeline, the masked context bundle
 * and, when the item is my decision, the same approval card the secure page uses (step-up
 * included). Opening it marks it read.
 */
export function InboxDetail({ itemKey, onChanged, onClose }: { itemKey: string; onChanged?: () => void; onClose?: () => void }) {
  const toast = useToast();
  const [data, setData] = useState<InboxDetailData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);

  const load = useCallback(async () => {
    try {
      const d = await api<InboxDetailData>(`/api/inbox/${itemKey}`);
      setData(d);
      setError(null);
      if (d.item.unread) {
        await api(`/api/inbox/${itemKey}/read`, { method: "POST", body: {} });
        announceInboxChange();
        onChanged?.();
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [itemKey]);
  useEffect(() => { void load(); }, [load]);

  const decide = async (d: Decision) => {
    if (!data?.task) return;
    setBusy(true);
    try {
      let stepUp: string | undefined;
      if (d.password) {
        const r = await api<{ step_up_token: string }>("/api/auth/step-up", { body: { password: d.password, task_id: data.task.task_id } });
        stepUp = r.step_up_token;
      }
      await api(`/api/tasks/${data.task.task_id}/decide`, { body: { decision: d.decision, reason: d.reason, step_up_token: stepUp } });
      toast.ok(`Decision recorded: ${d.decision}`, "It is now in the audit chain and the workflow resumes.");
      announceInboxChange();
      onChanged?.();
      await load();
    } catch (e) {
      toast.error("The decision was not recorded", e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const remove = async () => {
    setBusy(true);
    try {
      await api(`/api/inbox/${itemKey}`, { method: "DELETE" });
      toast.ok("Removed from your inbox", "The record itself and its audit trail are kept.");
      setConfirmDelete(false);
      announceInboxChange();
      onChanged?.();
      onClose?.();
    } catch (e) {
      toast.error("Not removed", e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const restore = async () => {
    setBusy(true);
    try {
      await api(`/api/inbox/${itemKey}/restore`, { method: "POST", body: {} });
      toast.ok("Restored", "It is back in your inbox.");
      announceInboxChange();
      onChanged?.();
      await load();
    } catch (e) {
      toast.error("Not restored", e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  if (error) return <EmptyState title="Could not open this item" body={error} />;
  if (!data) return <div className="flex flex-col gap-3" aria-busy><div className="skeleton h-8 w-2/3" /><div className="skeleton h-24" /><div className="skeleton h-40" /></div>;
  const { item, task, run, chain, waiting } = data;
  const subject = item.subject_id ? `${item.subject_name ? `${item.subject_name} · ` : ""}${item.subject_type ?? ""} ${item.subject_id}`.trim() : null;
  return (
    <div className="flex flex-col gap-5" data-testid="inbox-detail">
      <section>
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone={item.kind === "task" ? "warn" : item.kind === "request" ? "primary" : "info"}>{KIND_LABEL[item.kind] ?? item.kind}</Badge>
          <StateBadge state={item.state} />
          {item.reserved && <Badge tone="accent">reserved decision</Badge>}
          {item.step_up && <Badge tone="accent">step-up</Badge>}
          {item.confidential && <Badge tone="danger">confidential</Badge>}
        </div>
        <h3 className="mt-2 text-xl">{item.title}</h3>
        <dl className="mt-3 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-sm">
          {item.workflow_id && <><dt className="text-ink-3">Workflow</dt><dd>{workflowTitle(item.workflow_id)}</dd></>}
          {item.asked_by && <><dt className="text-ink-3">Asked by</dt><dd className="font-semibold text-ink">{item.asked_by.name}</dd></>}
          {subject && <><dt className="text-ink-3">About</dt><dd className="num">{subject}</dd></>}
          <dt className="text-ink-3">Started</dt><dd className="num">{fmtDateTime(item.created_at)}</dd>
          <dt className="text-ink-3">Last change</dt><dd className="num">{fmtDateTime(item.changed_at)}</dd>
        </dl>
      </section>

      {data.confidential_note ? (
        <section className="rounded-md bg-surface-2 p-3 text-sm text-ink-2" data-testid="confidential-note">{data.confidential_note}</section>
      ) : (
        <WhoDecides waiting={waiting} chain={chain} live={item.live} />
      )}

      {item.messages.length > 0 && (
        <section>
          <h4 className="eyebrow mb-2">Updates</h4>
          <ul className="divide-y divide-line rounded-md border border-line">
            {item.messages.map((m) => (
              <li key={m.id} className="px-3 py-2 text-sm">
                <div className="flex flex-wrap items-baseline justify-between gap-2">
                  <span className="font-semibold text-ink">{m.title}</span>
                  <time className="num text-xs text-ink-3" dateTime={m.created_at}>{fmtDateTime(m.created_at)}</time>
                </div>
                <p className="mt-0.5 text-ink-2">{m.body}</p>
              </li>
            ))}
          </ul>
        </section>
      )}

      {data.can_decide && task && (
        <ApprovalCard task={task} requiresStepUp={data.requires_step_up} onDecide={decide} busy={busy} />
      )}

      {run && (
        <section>
          <h4 className="eyebrow mb-2">What happened</h4>
          <RunTimeline steps={run.steps} />
          {run.audit.length > 0 && (
            <details className="mt-3 rounded-md bg-surface-2 p-3 text-sm">
              <summary className="cursor-pointer font-semibold">Audit trail ({run.audit.length})</summary>
              <div className="mt-3"><Timeline events={auditEvents(run.audit)} /></div>
            </details>
          )}
        </section>
      )}

      {(task?.context || run?.run.context) && !item.confidential && (
        <details className="rounded-md bg-surface-2 p-3 text-sm">
          <summary className="cursor-pointer font-semibold">Context bundle (identifiers masked)</summary>
          <pre className="mt-2 max-h-72 overflow-auto text-xs">{JSON.stringify(task?.context ?? run?.run.context, null, 2)}</pre>
        </details>
      )}

      <footer className="flex flex-wrap items-center justify-between gap-2 border-t border-line pt-3">
        <RunLink runId={data.links.run} />
        <div className="flex flex-wrap items-center gap-2">
          {item.folder === "deleted" ? (
            <Button variant="secondary" loading={busy} onClick={() => void restore()}>Restore</Button>
          ) : (
            <span title={data.delete_blocked_reason ?? undefined}>
              <Button variant="ghost" disabled={!data.can_delete || busy} onClick={() => setConfirmDelete(true)} aria-describedby={data.can_delete ? undefined : "delete-blocked"}>Delete</Button>
            </span>
          )}
        </div>
        {!data.can_delete && <p id="delete-blocked" className="w-full text-right text-xs text-ink-3">{data.delete_blocked_reason}</p>}
      </footer>

      <Dialog open={confirmDelete} onClose={() => setConfirmDelete(false)} title="Delete from your inbox?" description={data.delete_note} footer={<><Button variant="secondary" onClick={() => setConfirmDelete(false)}>Keep</Button><Button variant="danger" loading={busy} onClick={() => void remove()}>Delete</Button></>}>
        <p className="text-sm text-ink-2">{item.title}</p>
      </Dialog>
    </div>
  );
}

/** Who the item waits on now, with the chain and its position, what happens next and the timeout. */
export function WhoDecides({ waiting, chain, live }: { waiting: WaitingInfo | null; chain: WaitingInfo["chain"]; live: boolean }) {
  if (!waiting) return null;
  const position = waiting.position;
  const total = waiting.total || chain.length;
  return (
    <section className="rounded-md border border-line p-3" data-testid="who-decides">
      <h4 className="eyebrow mb-1">{live ? "Waiting on" : "Decided"}</h4>
      <p className="text-base font-semibold text-ink" data-testid="waiting-on">{waiting.text}</p>
      {chain.length > 0 && (
        <>
          {total > 1 && live && <p className="mt-1 text-xs text-ink-3">Step {position} of {total}</p>}
          <ApprovalChain chain={chain} position={position} total={total} className="mt-2 divide-y divide-line" />
        </>
      )}
      {live && waiting.next_text && <p className="mt-2 text-sm text-ink-2"><span className="font-semibold text-ink">What happens next: </span>{waiting.next_text}</p>}
      {live && waiting.due && <p className="mt-1 text-sm text-ink-2"><span className="font-semibold text-ink">Due: </span><span className="num">{fmtDateTime(waiting.due)}</span></p>}
      {live && waiting.timeout_text && <p className="mt-1 text-sm text-ink-2"><span className="font-semibold text-ink">If nobody acts: </span>{waiting.timeout_text.replace(/^If nobody decides, /, "")}</p>}
    </section>
  );
}
