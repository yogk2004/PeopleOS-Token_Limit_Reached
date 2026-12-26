import { useState } from "react";
import { taskTitle, type Task } from "../lib/api";
import { Badge, StateBadge } from "./Badge";
import { Button } from "./Button";
import { Card } from "./Card";
import { Input, Textarea } from "./Field";

export interface Decision { decision: "approved" | "rejected"; reason: string; password?: string }

/** A reserved or review decision: who, what, why, with the step-up password when the registry
 *  requires it. The buttons never auto-approve anything; the API checks the named approver again. */
export function ApprovalCard({ task, requiresStepUp, onDecide, busy }: { task: Task; requiresStepUp: boolean; onDecide: (d: Decision) => Promise<void>; busy?: boolean }) {
  const [reason, setReason] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const submit = async (decision: Decision["decision"]) => {
    if (!reason.trim()) return setError("A reason is required; it goes into the audit log.");
    if (requiresStepUp && !password) return setError("Re-enter your password to confirm this reserved decision.");
    setError(null);
    await onDecide({ decision, reason: reason.trim(), password: requiresStepUp ? password : undefined });
    setPassword("");
  };
  return (
    <Card eyebrow={task.kind.replace(/_/g, " ")} title={taskTitle(task)} actions={<StateBadge state={task.status} />}>
      <dl className="grid grid-cols-2 gap-x-4 gap-y-2 text-sm">
        <dt className="text-ink-3">Subject</dt><dd className="num">{task.subject_type ?? "–"} {task.subject_id ?? ""}</dd>
        <dt className="text-ink-3">Named approver</dt><dd>{task.assignee_name ?? task.assignee_user_id ?? "(parallel chain)"}</dd>
        <dt className="text-ink-3">Reason code</dt><dd>{task.reason_code ?? "–"}</dd>
        <dt className="text-ink-3">Created</dt><dd className="num">{new Date(task.created_at).toLocaleString()}</dd>
        <dt className="text-ink-3">Guarantees</dt>
        <dd className="flex flex-wrap gap-1">
          <Badge tone="primary">named approver</Badge>
          {requiresStepUp && <Badge tone="accent">step-up</Badge>}
          <Badge tone="neutral">no auto-approve</Badge>
        </dd>
      </dl>
      {task.suggested_action && (
        <details className="mt-3 rounded-md bg-surface-2 p-3 text-sm">
          <summary className="cursor-pointer font-semibold">What the agent proposes</summary>
          <pre className="mt-2 overflow-x-auto text-xs">{JSON.stringify(task.suggested_action, null, 2)}</pre>
        </details>
      )}
      <div className="mt-4 flex flex-col gap-3">
        <Textarea label="Your reason" value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Why you approve or reject; this is recorded in the audit chain." required />
        {requiresStepUp && (
          <Input label="Confirm your password" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} hint="Reserved decisions need a fresh step-up; it expires in five minutes." required />
        )}
        {error && <p role="alert" className="text-sm text-danger-700">{error}</p>}
        <div className="flex justify-end gap-2">
          <Button variant="secondary" loading={busy} onClick={() => void submit("rejected")}>Reject</Button>
          <Button loading={busy} onClick={() => void submit("approved")}>Approve</Button>
        </div>
      </div>
    </Card>
  );
}
