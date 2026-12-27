import { Activity, Pause, Play, ShieldAlert } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { PageHeader } from "../components/AppShell";
import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { DataTable, type Column } from "../components/DataTable";
import { Dialog } from "../components/Dialog";
import { DocsLink } from "../components/DocsLink";
import { EmptyState } from "../components/EmptyState";
import { Input, Select, Textarea } from "../components/Field";
import { useToast } from "../components/Toast";
import { api, fmtDateTime, type ControlRow, type ModelConfig } from "../lib/api";
import { useAuth } from "../lib/auth";
import { cn } from "../lib/cn";

const TARGET_TYPES = [
  { value: "connector", label: "Connector (one external system)" },
  { value: "pack", label: "Pack (one service line)" },
  { value: "workflow", label: "Workflow" },
  { value: "agent", label: "Agent" },
  { value: "skill", label: "Skill" },
  { value: "channel", label: "Channel (Slack, Teams, web)" },
];

interface Pending { paused: boolean; target_type: string; target_id: string }

function targetLabel(t: { target_type: string; target_id: string }): string {
  return t.target_type === "all" ? "every agent" : `${t.target_type} ${t.target_id}`;
}

/** Status is never colour alone: icon and word travel together. */
function ControlState({ paused }: { paused: boolean }) {
  return paused ? (
    <Badge tone="danger"><span className="inline-flex items-center gap-1"><Pause size={12} /> paused</span></Badge>
  ) : (
    <Badge tone="ok"><span className="inline-flex items-center gap-1"><Activity size={12} /> running</span></Badge>
  );
}

export function ControlsPage() {
  const { me } = useAuth();
  const toast = useToast();
  const roles = new Set(me?.roles ?? []);
  const canAll = roles.has("hr_head");
  const canTarget = canAll || roles.has("it_owner") || roles.has("admin_owner") || roles.has("finance_owner");
  const canRules = roles.has("hr_head") || roles.has("it_head"); // the Head of IT, not every IT owner

  const [rows, setRows] = useState<ControlRow[] | null>(null);
  const [cfg, setCfg] = useState<ModelConfig | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState<Pending | null>(null);
  const [rulesTarget, setRulesTarget] = useState<boolean | null>(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [targetType, setTargetType] = useState("connector");
  const [targetId, setTargetId] = useState("");

  const load = useCallback(async () => {
    try {
      const [c, m] = await Promise.all([
        api<ControlRow[]>("/api/controls"),
        api<ModelConfig>("/api/models/config").catch(() => null),
      ]);
      setRows(c);
      setCfg(m);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);
  useEffect(() => { void load(); }, [load]);

  const platform = rows?.find((r) => r.target_type === "all" && r.paused) ?? null;
  const paused = platform !== null;
  const reasonOk = reason.trim().length >= 5;

  async function submitControl() {
    if (!pending) return;
    setBusy(true);
    try {
      await api<{ ok: boolean }>("/api/controls", { method: "POST", body: { ...pending, reason: reason.trim() } });
      toast.ok(`${pending.paused ? "Paused" : "Resumed"} ${targetLabel(pending)}. Audit row written.`);
      setPending(null);
      setReason("");
      setTargetId("");
      await load();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function submitRules() {
    if (rulesTarget === null) return;
    setBusy(true);
    try {
      await api<{ rules_only: boolean }>("/api/models/rules-only", { method: "POST", body: { on: rulesTarget, reason: reason.trim() } });
      toast.ok(rulesTarget ? "Rules-only mode is on: no model is called until it is switched off." : "Models are allowed again, within budget and behind the egress guard.");
      setRulesTarget(null);
      setReason("");
      await load();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  if (error) return <EmptyState title="Could not load the controls" body={error} />;
  if (!rows) return <div className="skeleton h-64" aria-busy />;

  const columns: Column<ControlRow>[] = [
    { key: "target_type", header: "Target", render: (r) => <span className="font-medium">{r.target_type === "all" ? "Everything" : r.target_type}</span> },
    { key: "target_id", header: "Id", mono: true, render: (r) => r.target_id },
    { key: "paused", header: "State", render: (r) => <ControlState paused={r.paused} /> },
    { key: "reason", header: "Reason", render: (r) => <span className="text-ink-2">{r.reason || "–"}</span> },
    { key: "set_by", header: "Set by", mono: true, render: (r) => r.set_by ?? "–" },
    { key: "set_at", header: "When", nowrap: true, render: (r) => fmtDateTime(r.set_at) },
    {
      key: "actions",
      header: "",
      align: "right",
      render: (r) => {
        const allowed = r.target_type === "all" ? canAll : canTarget;
        if (!allowed) return null;
        return (
          <Button variant={r.paused ? "secondary" : "ghost"} onClick={() => { setReason(""); setPending({ paused: !r.paused, target_type: r.target_type, target_id: r.target_id }); }}>
            {r.paused ? "Resume" : "Pause"}
          </Button>
        );
      },
    },
  ];

  return (
    <>
      <PageHeader
        eyebrow="Safe failure"
        title="Controls and kill switch"
        lead="Pause the whole platform, a pack, a workflow, an agent, a skill, a connector or a channel. The engine reads this table before every dispatch. While a target is paused its writes park and nothing executes; reads keep working so people can see what is happening. If the table itself cannot be read, writes fail closed."
        actions={<DocsLink file="OPERATIONS.md" anchor="safe-failure">Safe failure</DocsLink>}
      />

      <Card animate={false} className="mb-6">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div className="flex items-center gap-4">
            <div className={cn("grid h-14 w-14 place-items-center rounded-2xl", paused ? "bg-danger-500/15 text-danger-600 dark:text-danger-500" : "bg-ok-500/15 text-ok-700 dark:text-ok-500")} aria-hidden>
              {paused ? <ShieldAlert size={28} /> : <Activity size={28} />}
            </div>
            <div>
              <div className="text-xs font-semibold uppercase tracking-wider text-ink-3">Platform</div>
              <div className="font-display text-2xl font-semibold text-ink">{paused ? "Paused" : "Running"}</div>
              <div className="max-w-xl text-sm text-ink-2">
                {platform
                  ? `Every write is parked. ${platform.reason ? `Reason: ${platform.reason}. ` : ""}Set by ${platform.set_by ?? "unknown"} at ${fmtDateTime(platform.set_at)}.`
                  : "Agents plan and execute inside policy. Every write still passes the policy decision point first."}
              </div>
            </div>
          </div>
          {paused ? (
            <Button variant="primary" disabled={!canAll} onClick={() => { setReason(""); setPending({ paused: false, target_type: "all", target_id: "*" }); }}>
              <Play size={16} /> Resume all agents
            </Button>
          ) : (
            <Button variant="danger" disabled={!canAll} onClick={() => { setReason(""); setPending({ paused: true, target_type: "all", target_id: "*" }); }}>
              <Pause size={16} /> Pause all agents
            </Button>
          )}
        </div>
        {!canAll && <p className="mt-3 text-xs text-ink-3">Only the Head of HR can pause or resume everything. The owners of IT, admin and finance can pause their own connectors below.</p>}
      </Card>

      <div className="grid gap-6 lg:grid-cols-2">
        <Card eyebrow="Model use" title="Rules-only mode" animate={false}>
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="max-w-md">
              {cfg ? (
                <Badge tone={cfg.rules_only ? "warn" : "ok"} dot>{cfg.rules_only ? "Rules only: no model is called" : "Models allowed within budget"}</Badge>
              ) : (
                <Badge tone="neutral">model configuration is not visible to this role</Badge>
              )}
              <p className="mt-2 text-sm text-ink-2">Every workflow keeps running on code and policies. A step that needs a model waits for a person instead of calling one. Use it when a provider misbehaves or during an audit.</p>
            </div>
            {cfg && (
              <Button variant={cfg.rules_only ? "primary" : "secondary"} disabled={!canRules} onClick={() => { setReason(""); setRulesTarget(!cfg.rules_only); }}>
                {cfg.rules_only ? "Allow models again" : "Switch to rules-only"}
              </Button>
            )}
          </div>
          {cfg && (
            <p className="mt-3 text-xs text-ink-3">
              Hosted list cost today ₹{cfg.hosted_list_cost_today_inr.toFixed(2)} · profile {cfg.hardware_profile} · mode {cfg.mode}
            </p>
          )}
        </Card>

        <Card eyebrow="Targeted pause" title="Pause one connector, pack, workflow, agent, skill or channel" animate={false}>
          <div className="grid gap-3 sm:grid-cols-2">
            <Select label="Target type" options={TARGET_TYPES} value={targetType} onChange={(e) => setTargetType(e.target.value)} />
            <Input label="Target id" placeholder="e.g. payroll, leave, exit.v1" value={targetId} onChange={(e) => setTargetId(e.target.value)} hint="Connectors by their name in connectors.yaml; packs by folder name; workflows by id." />
          </div>
          <div className="mt-3 flex justify-end">
            <Button variant="danger" disabled={!canTarget || targetId.trim().length === 0} onClick={() => { setReason(""); setPending({ paused: true, target_type: targetType, target_id: targetId.trim() }); }}>
              Pause this target
            </Button>
          </div>
        </Card>
      </div>

      <Card eyebrow="Controls table" title="Every switch, who flipped it and why" animate={false} className="mt-6">
        <DataTable columns={columns} rows={rows} rowKey={(r) => `${r.target_type}:${r.target_id}`} empty="Nothing has ever been paused on this database." />
      </Card>

      <Card eyebrow="Safe failure" title="What a pause does" animate={false} className="mt-6">
        <ul className="grid gap-3 text-sm text-ink-2 md:grid-cols-3">
          <li><strong className="text-ink">Writes park.</strong> The engine reads this table before every dispatch. A paused target's write steps wait in the step table and resume from the same step, never from the start.</li>
          <li><strong className="text-ink">Reads continue.</strong> People still see runs, tasks and records, so the outage stays visible while it is handled.</li>
          <li><strong className="text-ink">Fails closed.</strong> If the controls table itself cannot be read, every write is treated as paused. Each flip is an audit row (controls.set) flagged as a security event.</li>
        </ul>
        <p className="mt-3 text-xs text-ink-3">Proven by tests/test_engine.py::test_kill_switch_pauses_writes_and_fails_closed and tests/test_pdp.py::test_kill_switch_blocks_all_writes_but_not_reads.</p>
      </Card>

      <Dialog
        open={pending !== null}
        onClose={() => setPending(null)}
        title={pending ? `${pending.paused ? "Pause" : "Resume"} ${targetLabel(pending)}` : ""}
        description={pending?.paused ? "Write steps for this target park immediately. Reads keep working. Your name and reason go to the audit log." : "Parked steps continue from where they stopped."}
        footer={
          <>
            <Button variant="ghost" onClick={() => setPending(null)}>Cancel</Button>
            <Button variant={pending?.paused ? "danger" : "primary"} loading={busy} disabled={!reasonOk} onClick={() => void submitControl()}>
              {pending?.target_type === "all" ? (pending.paused ? "Pause everything" : "Resume everything") : pending?.paused ? "Pause target" : "Resume target"}
            </Button>
          </>
        }
      >
        <Textarea label="Reason" value={reason} onChange={(e) => setReason(e.target.value)} rows={3} placeholder="At least five characters. The audit log and the dashboard show this text." />
      </Dialog>

      <Dialog
        open={rulesTarget !== null}
        onClose={() => setRulesTarget(null)}
        title={rulesTarget ? "Switch to rules-only" : "Allow models again"}
        description={rulesTarget ? "No model is called anywhere on the platform until this is switched off. Steps that need one wait for a person." : "Models are called again within the configured budgets and behind the egress guard."}
        footer={
          <>
            <Button variant="ghost" onClick={() => setRulesTarget(null)}>Cancel</Button>
            <Button variant="primary" loading={busy} disabled={!reasonOk} onClick={() => void submitRules()}>{rulesTarget ? "Switch to rules-only" : "Allow models"}</Button>
          </>
        }
      >
        <Textarea label="Reason" value={reason} onChange={(e) => setReason(e.target.value)} rows={3} placeholder="At least five characters." />
      </Dialog>
    </>
  );
}
