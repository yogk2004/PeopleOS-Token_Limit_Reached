import { motion } from "motion/react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router";
import { PageHeader } from "../components/AppShell";
import { StateBadge } from "../components/Badge";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { DataTable } from "../components/DataTable";
import { Drawer } from "../components/Dialog";
import { EmptyState } from "../components/EmptyState";
import { StatTile } from "../components/StatTile";
import { Tabs } from "../components/Tabs";
import { ApprovalCard, type Decision } from "../components/ApprovalCard";
import { useToast } from "../components/Toast";
import { api, ApiError, taskIsReserved, taskNeedsStepUp, taskTitle, type Task } from "../lib/api";
import { useAuth } from "../lib/auth";
import { stagger } from "../lib/motion";

type Filter = "mine" | "open" | "done";

export function InboxPage() {
  const { me } = useAuth();
  const toast = useToast();
  const [tasks, setTasks] = useState<Task[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState<Filter>("mine");
  const [selected, setSelected] = useState<Task | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    setError(null);
    try {
      if (filter === "done") {
        const [approved, rejected] = await Promise.all([
          api<Task[]>("/api/tasks", { query: { status: "approved" } }),
          api<Task[]>("/api/tasks", { query: { status: "rejected" } }),
        ]);
        setTasks([...approved, ...rejected].sort((a, b) => (a.created_at < b.created_at ? 1 : -1)));
      } else {
        setTasks(await api<Task[]>("/api/tasks", { query: { status: "open" } }));
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setTasks([]);
    }
  }, [filter]);

  useEffect(() => { void load(); }, [load]);

  // "/?task=<id>" (the secure-page link chat gives for a reserved decision) opens that task
  const [params, setParams] = useSearchParams();
  const wanted = params.get("task");
  useEffect(() => {
    if (!wanted) return;
    let cancelled = false;
    api<Task>(`/api/tasks/${wanted}`)
      .then((t) => { if (!cancelled) setSelected(t); })
      .catch((e) => { if (!cancelled) toast.error("Could not open that task", e instanceof Error ? e.message : String(e)); })
      .finally(() => { if (!cancelled) setParams({}, { replace: true }); });
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wanted]);

  const visible = useMemo(() => {
    if (!tasks) return [];
    if (filter === "mine") return tasks.filter((t) => t.assignee_user_id === me?.user_id);
    return tasks;
  }, [tasks, filter, me]);

  const counts = useMemo(() => {
    const all = tasks ?? [];
    return {
      mine: all.filter((t) => t.assignee_user_id === me?.user_id && t.status === "open").length,
      reserved: all.filter((t) => taskIsReserved(t) && t.status === "open").length,
      review: all.filter((t) => !taskIsReserved(t) && t.status === "open").length,
    };
  }, [tasks, me]);

  const decide = async (d: Decision) => {
    if (!selected) return;
    setBusy(true);
    try {
      let stepUp: string | undefined;
      if (d.password) {
        const r = await api<{ step_up_token: string }>("/api/auth/step-up", { body: { password: d.password, task_id: selected.task_id } });
        stepUp = r.step_up_token;
      }
      await api(`/api/tasks/${selected.task_id}/decide`, { body: { decision: d.decision, reason: d.reason, step_up_token: stepUp } });
      toast.ok(`Decision recorded: ${d.decision}`, "It is now in the audit chain and the workflow resumes.");
      setSelected(null);
      await load();
    } catch (e) {
      const msg = e instanceof ApiError ? e.message : String(e);
      toast.error("The decision was not recorded", msg);
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <PageHeader eyebrow="Human tasks" title="Inbox" lead="Decisions, reviews and escalations routed to you by the policy decision point. Nothing here is auto-approved." actions={<Button variant="secondary" onClick={() => void load()}>Refresh</Button>} />
      <motion.div variants={stagger()} initial="hidden" animate="show" className="mb-6 grid gap-4 sm:grid-cols-3">
        <StatTile label="Assigned to me" value={counts.mine} hint="open tasks" />
        <StatTile label="Reserved decisions" value={counts.reserved} hint="need a named human + step-up" />
        <StatTile label="Reviews" value={counts.review} hint="low-confidence or budget checks" />
      </motion.div>
      <Card padded={false} animate={false}>
        <Tabs className="px-3 pt-1" value={filter} onChange={(v) => setFilter(v as Filter)} items={[{ id: "mine", label: "Mine" }, { id: "open", label: "All open" }, { id: "done", label: "Decided" }]} />
        {error ? (
          <EmptyState title="Could not load tasks" body={error} action={<Button variant="secondary" onClick={() => void load()}>Try again</Button>} />
        ) : (
          <DataTable<Task>
            loading={tasks === null}
            rows={visible}
            rowKey={(t) => t.task_id}
            onRowClick={setSelected}
            caption="Human tasks"
            empty={<EmptyState title="Inbox zero" body="No tasks match this view. Agents keep working; anything reserved or unsure will appear here." />}
            columns={[
              { key: "title", header: "Task", render: (t) => <span className="font-semibold text-ink">{taskTitle(t)}</span> },
              { key: "kind", header: "Kind", render: (t) => <span className="text-ink-2">{t.kind.replace(/_/g, " ")}</span> },
              { key: "subject", header: "Subject", mono: true, render: (t) => `${t.subject_type ?? ""} ${t.subject_id ?? ""}`.trim() || "–" },
              { key: "status", header: "Status", render: (t) => <StateBadge state={t.status} /> },
              { key: "created", header: "Created", mono: true, align: "right", render: (t) => new Date(t.created_at).toLocaleString() },
            ]}
          />
        )}
      </Card>
      <Drawer open={Boolean(selected)} onClose={() => setSelected(null)} title={selected ? taskTitle(selected) : ""} description={selected ? `${selected.kind.replace(/_/g, " ")} · ${selected.subject_type ?? ""} ${selected.subject_id ?? ""}` : undefined}>
        {selected && (
          selected.status === "open" ? (
            <ApprovalCard task={selected} requiresStepUp={taskNeedsStepUp(selected)} onDecide={decide} busy={busy} />
          ) : (
            <pre className="overflow-x-auto rounded-md bg-surface-2 p-3 text-xs">{JSON.stringify(selected, null, 2)}</pre>
          )
        )}
      </Drawer>
    </>
  );
}
