import { Cpu, Download, KeyRound, RefreshCw, Server } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { PageHeader } from "../components/AppShell";
import { Badge, type Tone } from "../components/Badge";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { Dialog } from "../components/Dialog";
import { DocsLink } from "../components/DocsLink";
import { EmptyState } from "../components/EmptyState";
import { Input, Select } from "../components/Field";
import { StatTile } from "../components/StatTile";
import { useToast } from "../components/Toast";
import {
  api,
  ApiError,
  fmtDateTime,
  MODELS_ADMIN_ROLES,
  type HostedModelRow,
  type LocalModelRow,
  type ModelsAdmin,
  type PlanItem,
  type PullState,
} from "../lib/api";
import { useAuth } from "../lib/auth";
import { cn } from "../lib/cn";
import { inr } from "./Dashboard";

const PREFERENCES = [
  { value: "lowest_cost", label: "Lowest cost: the cheapest model that clears a low capability floor" },
  { value: "balanced", label: "Balanced: cheapest model above a moderate floor (default)" },
  { value: "best_quality", label: "Best quality: the most capable model in the pool" },
];
const STATUS_TONE: Record<string, Tone> = { installed: "ok", downloadable: "info", cannot_run: "neutral" };
const STATUS_WORD: Record<string, string> = { installed: "installed", downloadable: "downloadable", cannot_run: "cannot run here" };
const KIND_TONE: Record<string, Tone> = { pull: "info", key: "warn", enable: "ok", disable: "neutral", preference: "primary", custom_model: "accent" };
const TH = "py-2 pr-3 text-left text-xs font-semibold uppercase tracking-wider text-ink-3";
const TD = "py-2 pr-3 align-top";

function gb(v: number | null | undefined, digits = 1): string {
  return v === null || v === undefined ? "–" : `${v.toFixed(digits)} GB`;
}

function usd(v: number): string {
  return v === 0 ? "free" : `$${v.toFixed(v < 1 ? 3 : 2)}`;
}

/** A switch that says what it is: status is a word next to it, never colour alone. */
function Toggle({ on, onChange, disabled, label, testId }: { on: boolean; onChange: (next: boolean) => void; disabled?: boolean; label: string; testId: string }) {
  return (
    <span className="inline-flex items-center gap-2">
      <button
        type="button"
        role="switch"
        aria-checked={on}
        aria-label={label}
        data-testid={testId}
        disabled={disabled}
        onClick={() => onChange(!on)}
        className={cn(
          "relative inline-flex h-6 w-11 shrink-0 items-center rounded-full border transition-colors",
          on ? "border-transparent bg-primary" : "border-line bg-surface-2",
          disabled && "cursor-not-allowed opacity-50",
        )}
      >
        <span className={cn("inline-block h-5 w-5 rounded-full bg-white shadow transition-transform", on ? "translate-x-5" : "translate-x-0.5")} />
      </button>
      <span className="text-xs text-ink-2">{on ? "enabled" : "disabled"}</span>
    </span>
  );
}

function Capability({ value, source }: { value: number; source: string }) {
  return (
    <span className="num" title={source === "measured" ? "measured by peopleos models eval" : "assumed from the model's size until an eval measures it"}>
      {value.toFixed(2)} <span className={cn("text-xs", source === "measured" ? "text-ok" : "text-ink-3")}>{source}</span>
    </span>
  );
}

function Speed({ m }: { m: LocalModelRow }) {
  if (m.tokens_per_s === null) return <span className="text-ink-3">–</span>;
  return (
    <span className="num">
      {m.tokens_per_s.toFixed(m.tokens_per_s < 10 ? 1 : 0)} tok/s <span className={cn("text-xs", m.speed_source === "measured" ? "text-ok" : "text-ink-3")}>{m.speed_source}</span>
      {m.speed_source === "measured" && m.first_token_s !== null && <span className="block text-xs text-ink-3">first token {m.first_token_s.toFixed(1)} s incl. load{m.peak_ram_gb !== null ? ` · peak RAM ${m.peak_ram_gb.toFixed(1)} GB` : ""}</span>}
    </span>
  );
}

function Progress({ pull }: { pull: PullState }) {
  return (
    <div className="mt-1 w-40" aria-label={`download ${pull.percent}%`}>
      <div className="h-1.5 w-full overflow-hidden rounded-full bg-surface-2">
        <div className={cn("h-full rounded-full", pull.error ? "bg-danger-500" : "bg-primary")} style={{ width: `${pull.percent}%` }} />
      </div>
      <div className="mt-0.5 text-xs text-ink-3">{pull.error ? `failed: ${pull.error}` : pull.done ? "downloaded" : `${pull.status} ${pull.percent}%`}</div>
    </div>
  );
}

function PlanList({ items, title }: { items: PlanItem[]; title?: ReactNode }) {
  if (!items.length) return null;
  return (
    <div>
      {title && <h3 className="mb-1.5 text-xs font-semibold uppercase tracking-wider text-ink-3">{title}</h3>}
      <ul className="space-y-1.5">
        {items.map((i, idx) => (
          <li key={`${i.kind}-${i.subject}-${idx}`} data-testid="plan-item" className="flex flex-wrap items-start gap-2 text-sm">
            <Badge tone={KIND_TONE[i.kind] ?? "neutral"}>{i.kind.replace("_", " ")}</Badge>
            <span className="font-medium">{i.subject}</span>
            <span className="text-ink-2">{i.detail}</span>
            {i.size_gb ? <span className="num text-ink-3">{i.size_gb} GB</span> : null}
            {i.blocked && <span className="text-xs text-warn-700 dark:text-warn-500">blocked: {i.blocked}</span>}
            {i.done && <span className="text-xs text-ink-3">→ {i.done}</span>}
          </li>
        ))}
      </ul>
    </div>
  );
}

export function ModelsPage() {
  const { me } = useAuth();
  const toast = useToast();
  const allowed = (me?.roles ?? []).some((r) => MODELS_ADMIN_ROLES.includes(r));
  const [data, setData] = useState<ModelsAdmin | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [keyFor, setKeyFor] = useState<HostedModelRow | null>(null);
  const [customOpen, setCustomOpen] = useState(false);
  const pollRef = useRef<number | null>(null);

  const load = useCallback(async () => {
    try {
      setData(await api<ModelsAdmin>("/api/models/admin"));
      setError(null);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    }
  }, []);

  useEffect(() => {
    if (allowed) void load();
  }, [allowed, load]);

  // while a download runs, follow it; when it ends, reload the page data so the pool reflects it
  useEffect(() => {
    const active = (data?.pulls ?? []).some((p) => !p.done);
    if (!active) {
      if (pollRef.current) window.clearInterval(pollRef.current);
      pollRef.current = null;
      return;
    }
    if (pollRef.current) return;
    pollRef.current = window.setInterval(async () => {
      try {
        const r = await api<{ pulls: PullState[] }>("/api/models/admin/pulls");
        setData((d) => (d ? { ...d, pulls: r.pulls } : d));
        if (!r.pulls.some((p) => !p.done)) void load();
      } catch {
        /* the next tick retries */
      }
    }, 2000);
    return () => {
      if (pollRef.current) window.clearInterval(pollRef.current);
      pollRef.current = null;
    };
  }, [data?.pulls, load]);

  async function act<T extends ModelsAdmin>(label: string, fn: () => Promise<T>, okText?: string) {
    setBusy(label);
    try {
      const next = await fn();
      setData(next);
      if (okText) toast.ok(okText);
    } catch (e) {
      toast.error("Not applied", e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  }

  const setEnabled = (key: string, enabled: boolean) =>
    act(`toggle-${key}`, () => api<ModelsAdmin>("/api/models/admin/settings", { method: "PUT", body: { models: { [key]: enabled } } }), `${key} ${enabled ? "enabled" : "disabled"} in config/models.local.yaml`);
  const setPreference = (preference: string) =>
    act("preference", () => api<ModelsAdmin>("/api/models/admin/settings", { method: "PUT", body: { preference } }), `Routing preference: ${preference.replace("_", " ")}`);
  const recheck = () => act("recheck", () => api<ModelsAdmin>("/api/models/admin/recheck", { method: "POST" }), "This machine re-measured; the pool follows it");
  const apply = () => act("apply", () => api<ModelsAdmin>("/api/models/admin/apply", { method: "POST" }), "Applied: the pool is reloaded here; API and worker follow within 30 s");
  const pull = (key: string) =>
    act(`pull-${key}`, async () => {
      await api(`/api/models/admin/pull/${key}`, { method: "POST" });
      return api<ModelsAdmin>("/api/models/admin");
    }, `Downloading ${key}`);
  const removeCustom = (key: string) => act(`remove-${key}`, () => api<ModelsAdmin>(`/api/models/admin/custom/${key}`, { method: "DELETE" }), `${key} removed`);

  if (!allowed) {
    return (
      <div data-testid="models-page">
        <PageHeader eyebrow="Administration" title="Models" />
        <EmptyState icon={<Cpu size={28} />} title="This page is for the Head of HR, the Head of IT and Compliance" body="Which models run, which keys exist and what the router may spend are decisions for those roles. Everyone else can read the catalogue on the Model inputs page." />
      </div>
    );
  }
  if (error) {
    return (
      <div data-testid="models-page">
        <PageHeader eyebrow="Administration" title="Models" />
        <EmptyState title="Could not load the model catalogue" body={error} action={<Button onClick={() => void load()}>Try again</Button>} />
      </div>
    );
  }
  if (!data) {
    return (
      <div data-testid="models-page" aria-busy>
        <PageHeader eyebrow="Administration" title="Models" />
        <div className="space-y-4">{[0, 1, 2].map((i) => <div key={i} className="skeleton h-32 w-full" />)}</div>
      </div>
    );
  }

  const s = data.machine.specs;
  const actionable = data.plan.filter((i) => !i.blocked && (i.kind === "pull" || i.kind === "enable" || i.kind === "custom_model"));
  const providers = Array.from(new Map(data.hosted.map((h) => [h.provider, h])).values());

  return (
    <div data-testid="models-page">
      <PageHeader
        eyebrow="Administration"
        title="Models"
        lead="What this machine can run, which hosted models have a key, and what each call costs. Changes go to config/models.local.yaml on this machine, never to the catalogue; keys go to .env and are never shown again. Every change is audited."
        actions={<DocsLink file="MODELS.md" anchor="changing-providers">Docs: Changing providers</DocsLink>}
      />

      {/* ---- This machine ---- */}
      <Card eyebrow="This machine" title={s.host_os || "Machine"} className="mb-6" actions={<Button size="sm" variant="secondary" icon={<RefreshCw size={14} />} loading={busy === "recheck"} onClick={() => void recheck()} data-testid="recheck-button">Re-check</Button>}>
        <div data-testid="machine-section" className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <StatTile label="RAM" value={gb(s.ram_total_gb)} hint={`${gb(s.ram_available_gb)} free now · ${s.reserve_gb} GB kept for the OS and the stack`} measured={s.source === "measured"} />
          <StatTile label="GPU" value={s.vram_total_gb ? `${gb(s.vram_total_gb)} VRAM` : "none"} hint={s.gpu_name || "no NVIDIA GPU found (nvidia-smi); CPU inference"} measured={s.source === "measured"} />
          <StatTile label="CPU" value={s.cpus ?? "–"} unit="threads" hint={s.cpu_name || "unknown"} measured={s.source === "measured"} />
          <StatTile label="Disk free" value={gb(s.disk_free_gb, 0)} hint={`of ${gb(s.disk_total_gb, 0)} where Ollama keeps its weights`} measured={s.source === "measured"} />
        </div>
        <p className="mt-3 text-sm text-ink-2">
          Ollama {data.machine.ollama.ok ? <Badge tone="ok" dot>up{data.machine.ollama.version ? ` · ${data.machine.ollama.version}` : ""}</Badge> : <Badge tone="warn">{data.machine.ollama.detail || "not reachable"}</Badge>}
          {" · "}installed locally: {data.machine.installed.length ? data.machine.installed.join(", ") : "nothing"}
          {" · "}last measured {data.machine.measured_at ? fmtDateTime(data.machine.measured_at) : "never (Re-check stores one)"}
          {data.machine.measured_models.length ? ` · timed: ${data.machine.measured_models.join(", ")}` : ""}
          {" · "}hardware profile {data.hardware_profile}
        </p>
      </Card>

      {/* ---- Local models ---- */}
      <Card eyebrow="Local models" title="Open-weight models through Ollama" className="mb-6">
        <div data-testid="local-models" className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr>
                <th className={TH}>Model</th>
                <th className={TH}>Status</th>
                <th className={TH}>Speed</th>
                <th className={TH}>Needs</th>
                <th className={TH}>Licence</th>
                <th className={TH}>Capability</th>
                <th className={TH}>Enable</th>
                <th className={TH}>Download</th>
              </tr>
            </thead>
            <tbody>
              {data.local.map((m) => (
                <tr key={m.key} data-testid={`local-${m.key}`} className={cn("border-t border-line", m.status === "cannot_run" && "opacity-60")}>
                  <td className={TD}>
                    <span className="font-medium">{m.key}</span>
                    <span className="block text-xs text-ink-3">{m.name}{m.params_b ? ` · ${m.params_b}B` : ""}</span>
                  </td>
                  <td className={TD}>
                    <Badge tone={STATUS_TONE[m.status]} dot={m.status === "installed"}>{STATUS_WORD[m.status]}</Badge>
                    {m.borderline && <Badge tone="warn" className="ml-1">borderline</Badge>}
                    <span className="block max-w-xs text-xs text-ink-2">{m.reason}</span>
                  </td>
                  <td className={TD}><Speed m={m} /></td>
                  <td className={cn(TD, "num")}>{gb(m.ram_needed_gb)}{m.download_gb ? <span className="block text-xs text-ink-3">{m.download_gb} GB download</span> : null}</td>
                  <td className={TD}><span className="text-xs">{m.licence || "?"}</span>{m.licence_vetted ? <Badge tone="ok" className="ml-1">vetted</Badge> : <Badge tone="warn" className="ml-1">needs a look</Badge>}</td>
                  <td className={TD}><Capability value={m.capability} source={m.capability_source} /></td>
                  <td className={TD}>
                    <Toggle on={m.enabled} disabled={m.status === "cannot_run" || busy !== null} label={`enable ${m.key}`} testId={`toggle-${m.key}`} onChange={(v) => void setEnabled(m.key, v)} />
                  </td>
                  <td className={TD}>
                    {m.status === "downloadable" && m.licence_vetted && !(m.pull && !m.pull.done) && (
                      <Button size="sm" variant="secondary" icon={<Download size={14} />} loading={busy === `pull-${m.key}`} onClick={() => void pull(m.key)} data-testid={`pull-${m.key}`}>Download</Button>
                    )}
                    {m.status === "downloadable" && !m.licence_vetted && <span className="text-xs text-ink-3">pull by hand: licence not vetted</span>}
                    {m.pull && <Progress pull={m.pull} />}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>

      {/* ---- Hosted models ---- */}
      <Card
        eyebrow="Hosted models"
        title="Providers and keys"
        className="mb-6"
        actions={
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="secondary" icon={<KeyRound size={14} />} onClick={() => setKeyFor(providers.find((h) => h.needs_key) ?? data.hosted[0] ?? null)} data-testid="add-key-button">Add API key</Button>
            <Button size="sm" variant="secondary" icon={<Server size={14} />} onClick={() => setCustomOpen(true)} data-testid="add-custom-button">Add custom model</Button>
          </div>
        }
      >
        <div data-testid="hosted-models" className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr>
                <th className={TH}>Model</th>
                <th className={TH}>Provider · region</th>
                <th className={cn(TH, "text-right")}>List price / Mtok</th>
                <th className={TH}>Key</th>
                <th className={TH}>Capability</th>
                <th className={TH}>Enable</th>
                <th className={TH}></th>
              </tr>
            </thead>
            <tbody>
              {data.hosted.map((m) => (
                <tr key={m.key} data-testid={`hosted-${m.key}`} className="border-t border-line">
                  <td className={TD}>
                    <span className="font-medium">{m.key}</span>{m.custom && <Badge tone="accent" className="ml-1">custom</Badge>}
                    <span className="block text-xs text-ink-3">{m.name}{m.licence ? ` · ${m.licence}` : ""}</span>
                  </td>
                  <td className={TD}>
                    {m.provider} · {m.region}{m.free_tier && <Badge tone="info" className="ml-1">free tier</Badge>}
                    <span className="block max-w-xs text-xs text-ink-3">{m.location}{m.production_ok ? "" : " · demo only, not for production data"}</span>
                  </td>
                  <td className={cn(TD, "num text-right")}>{usd(m.price_usd_per_mtok.in)} in · {usd(m.price_usd_per_mtok.out)} out<span className="block text-xs text-ink-3">{m.price_confidence}</span></td>
                  <td className={TD}>
                    {!m.needs_key ? <Badge tone="neutral">no key needed</Badge> : m.key_present ? <Badge tone="ok" dot>present</Badge> : <Badge tone="warn">missing</Badge>}
                    <span className="block text-xs text-ink-3">{m.key_env.join(" or ")}{m.base_url_present === false ? " · base URL missing" : ""}</span>
                  </td>
                  <td className={TD}><Capability value={m.capability} source={m.capability_source} /></td>
                  <td className={TD}><Toggle on={m.enabled} disabled={busy !== null} label={`enable ${m.key}`} testId={`toggle-${m.key}`} onChange={(v) => void setEnabled(m.key, v)} /></td>
                  <td className={TD}>
                    <div className="flex gap-1">
                      {m.needs_key && <Button size="sm" variant="ghost" onClick={() => setKeyFor(m)} aria-label={`set key for ${m.provider}`}>{m.key_present ? "Replace key" : "Add key"}</Button>}
                      {m.custom && <Button size="sm" variant="ghost" onClick={() => void removeCustom(m.key)}>Remove</Button>}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="mt-3 text-xs text-ink-3">A key is tested with a one-token call, then written to .env on this machine. It is never returned by any endpoint, never logged and never part of an audit row; the audit row names the variable only. Enabling a hosted model does not bypass the egress guard: regions and data classes still apply on every call.</p>
      </Card>

      {/* ---- Cost and performance ---- */}
      <Card eyebrow="Cost and performance" title="Per model, and who would answer now" className="mb-6">
        <div data-testid="cost-section" className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr>
                <th className={TH}>Model</th>
                <th className={cn(TH, "text-right")}>Price / Mtok</th>
                <th className={cn(TH, "text-right")}>Est. ₹ / call</th>
                <th className={cn(TH, "text-right")}>Latency</th>
                <th className={TH}>Capability</th>
                <th className={cn(TH, "text-right")}>Spend, 7 days</th>
                <th className={cn(TH, "text-right")}>Escalations</th>
                <th className={TH}>Pool</th>
              </tr>
            </thead>
            <tbody>
              {[...data.local, ...data.hosted].map((m) => {
                const sp = data.spend.by_model[m.key];
                const local = "status" in m ? (m as LocalModelRow) : null;
                return (
                  <tr key={m.key} className="border-t border-line">
                    <td className={TD}><span className="font-medium">{m.key}</span><span className="block text-xs text-ink-3">{m.provider}</span></td>
                    <td className={cn(TD, "num text-right")}>{m.price_usd_per_mtok.in === 0 && m.price_usd_per_mtok.out === 0 ? "free (compute metered)" : `${usd(m.price_usd_per_mtok.in)} / ${usd(m.price_usd_per_mtok.out)}`}</td>
                    <td className={cn(TD, "num text-right")}>{m.est_cost_inr === null ? "–" : inr(m.est_cost_inr)}</td>
                    <td className={cn(TD, "num text-right")}>
                      {m.measured_latency_ms !== null ? `${Math.round(m.measured_latency_ms)} ms` : m.est_seconds !== null ? `~${m.est_seconds.toFixed(1)} s est.` : "–"}
                      {local && local.tokens_per_s !== null && <span className="block text-xs text-ink-3">{local.tokens_per_s.toFixed(0)} tok/s {local.speed_source}</span>}
                    </td>
                    <td className={TD}><Capability value={m.capability} source={m.capability_source} /></td>
                    <td className={cn(TD, "num text-right")}>{sp ? `${inr(sp.cost_inr)} · ${sp.calls} calls` : "no calls"}</td>
                    <td className={cn(TD, "num text-right")}>{sp && sp.escalation_rate !== null ? `${Math.round(sp.escalation_rate * 100)}% · ${sp.escalations}` : "–"}</td>
                    <td className={TD}>{m.in_pool ? <Badge tone="ok" dot>in pool</Badge> : <span className="text-xs text-ink-3">{m.left_out || "out"}</span>}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        <div className="mt-5 grid gap-4 lg:grid-cols-[1fr_320px]">
          <div data-testid="choices-section">
            <h3 className="mb-1.5 text-xs font-semibold uppercase tracking-wider text-ink-3">Who would be chosen now</h3>
            <table className="w-full text-sm">
              <thead>
                <tr><th className={TH}>Task class</th><th className={TH}>Tier</th><th className={TH}>First choice</th><th className={cn(TH, "text-right")}>₹ per 1,000 calls</th><th className={TH}>Why</th></tr>
              </thead>
              <tbody>
                {data.choices.map((c) => (
                  <tr key={c.task_class} className="border-t border-line">
                    <td className={TD}>{c.task_class}</td>
                    <td className={TD}>{c.tier}</td>
                    <td className={TD}>{c.chosen ? <span className="font-medium">{c.chosen}</span> : <Badge tone="warn">a named human</Badge>}</td>
                    <td className={cn(TD, "num text-right")}>{c.est_cost_inr_per_1000 === null ? "–" : inr(c.est_cost_inr_per_1000)}</td>
                    <td className={cn(TD, "text-xs text-ink-2")}>{c.reason}{c.order.length > 1 ? ` · then ${c.order.slice(1, 3).join(", ")}` : ""}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div>
            <Select
              id="preference"
              label="Routing preference"
              data-testid="preference-select"
              value={data.routing.preference}
              options={PREFERENCES.map((p) => ({ value: p.value, label: p.value.replace("_", " ") }))}
              onChange={(e) => void setPreference(e.target.value)}
              disabled={busy !== null}
              hint={PREFERENCES.find((p) => p.value === data.routing.preference)?.label}
            />
            <p className="mt-2 text-xs text-ink-3">Capability floors ({data.routing.preference}): simple {data.routing.capability_floor[data.routing.preference]?.simple.toFixed(2)}, moderate {data.routing.capability_floor[data.routing.preference]?.moderate.toFixed(2)}, complex {data.routing.capability_floor[data.routing.preference]?.complex.toFixed(2)}. At most {data.routing.max_escalations} escalations per call. Prices from table {data.price_table_version} at ₹{data.fx_inr_per_usd}/$.</p>
          </div>
        </div>
      </Card>

      {/* ---- Plan and apply ---- */}
      <Card eyebrow="Apply" title={data.plan.length ? "What differs from the catalogue, and what Apply would do" : "Nothing to apply"} className="mb-6" actions={<Button icon={<Cpu size={14} />} loading={busy === "apply"} disabled={!actionable.length && !data.plan.length} onClick={() => void apply()} data-testid="apply-button">Apply</Button>}>
        <div data-testid="plan-section" className="space-y-4">
          <p className="text-xs text-ink-3">
            {data.local_file.present ? `Local file ${data.local_file.path} is present.` : "No local override yet: the catalogue is in force."} Apply downloads enabled local models that fit (vetted licences only, disk checked first), tests the keys of enabled hosted models with one token and reloads the pool without a restart. It is safe to run twice.
          </p>
          {data.plan.length ? <PlanList items={data.plan} /> : <p className="text-sm text-ink-2">The running set matches config/models.yaml plus the local file.</p>}
          {data.applied && <PlanList items={data.applied} title="Last apply" />}
          {data.pulls.filter((p) => !p.done).length > 0 && (
            <div className="space-y-2">
              {data.pulls.filter((p) => !p.done).map((p) => (
                <div key={p.key} className="text-sm"><span className="font-medium">{p.key}</span><Progress pull={p} /></div>
              ))}
            </div>
          )}
        </div>
      </Card>

      <KeyDialog target={keyFor} providers={providers} onClose={() => setKeyFor(null)} onDone={() => { setKeyFor(null); void load(); }} />
      <CustomModelDialog open={customOpen} onClose={() => setCustomOpen(false)} onDone={(next) => { setCustomOpen(false); setData(next); }} />
    </div>
  );
}

function KeyDialog({ target, providers, onClose, onDone }: { target: HostedModelRow | null; providers: HostedModelRow[]; onClose: () => void; onDone: () => void }) {
  const toast = useToast();
  const [provider, setProvider] = useState<string>("");
  const [envName, setEnvName] = useState<string>("");
  const [value, setValue] = useState("");
  const [password, setPassword] = useState("");
  const [pending, setPending] = useState(false);
  useEffect(() => {
    if (target) {
      setProvider(target.provider);
      setEnvName(target.key_env[0] ?? "");
      setValue("");
      setPassword("");
    }
  }, [target]);
  const keyed = providers.filter((p) => p.needs_key);
  const current = keyed.find((p) => p.provider === provider);
  async function submit() {
    setPending(true);
    try {
      const t = await api<{ step_up_token: string }>("/api/models/admin/step-up", { method: "POST", body: { password } });
      const r = await api<{ env: string; validated: boolean | null; detail: string }>(`/api/models/admin/keys/${envName}`, { method: "PUT", body: { value, step_up_token: t.step_up_token } });
      toast.ok(`${r.env} stored`, r.validated ? `Test call ok: ${r.detail}` : r.detail || "stored");
      setValue("");
      setPassword("");
      onDone();
    } catch (e) {
      toast.error("Key not stored", e instanceof ApiError ? e.message : String(e));
    } finally {
      setPending(false);
    }
  }
  return (
    <Dialog
      open={target !== null}
      onClose={onClose}
      title="Add an API key"
      description="The key is tested with a one-token call, then written to .env on this machine. It is never shown again, never logged and never part of the audit log. A fresh sign-in is required."
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button onClick={() => void submit()} loading={pending} disabled={!value || !password || !envName} data-testid="key-submit">Re-authenticate and store</Button></>}
    >
      <div className="space-y-3">
        <Select id="key-provider" label="Provider" value={provider} options={keyed.map((p) => ({ value: p.provider, label: `${p.provider} (${p.region})` }))} onChange={(e) => { setProvider(e.target.value); setEnvName(keyed.find((p) => p.provider === e.target.value)?.key_env[0] ?? ""); }} />
        {current && current.key_env.length > 1 && <Select id="key-env" label="Variable" value={envName} options={current.key_env.map((n) => ({ value: n, label: n }))} onChange={(e) => setEnvName(e.target.value)} />}
        <Input id="key-value" label={`API key (${envName || "variable"})`} type="password" autoComplete="off" value={value} onChange={(e) => setValue(e.target.value)} data-testid="key-input" hint="Masked as you type; stored server-side in .env only." />
        <Input id="key-password" label="Your password" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
      </div>
    </Dialog>
  );
}

function CustomModelDialog({ open, onClose, onDone }: { open: boolean; onClose: () => void; onDone: (next: ModelsAdmin) => void }) {
  const toast = useToast();
  const [form, setForm] = useState({ key: "", name: "", base_url: "", region: "IN", location: "", price_in_usd_per_mtok: "0", price_out_usd_per_mtok: "0", api_key_env: "", params_b: "", quality_prior: "", licence: "" });
  const [pending, setPending] = useState(false);
  const set = (k: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement>) => setForm((f) => ({ ...f, [k]: e.target.value }));
  async function submit() {
    setPending(true);
    try {
      const next = await api<ModelsAdmin>("/api/models/admin/custom", {
        method: "POST",
        body: {
          key: form.key.trim(),
          name: form.name.trim(),
          base_url: form.base_url.trim(),
          region: form.region.trim() || "UNKNOWN",
          location: form.location.trim(),
          price_in_usd_per_mtok: Number(form.price_in_usd_per_mtok) || 0,
          price_out_usd_per_mtok: Number(form.price_out_usd_per_mtok) || 0,
          api_key_env: form.api_key_env.trim(),
          params_b: form.params_b ? Number(form.params_b) : null,
          quality_prior: form.quality_prior ? Number(form.quality_prior) : null,
          licence: form.licence.trim(),
        },
      });
      toast.ok(`${form.key} added`, "Add its API key next; it stays out of the pool until one is present.");
      onDone(next);
    } catch (e) {
      toast.error("Not added", e instanceof ApiError ? e.message : String(e));
    } finally {
      setPending(false);
    }
  }
  return (
    <Dialog open={open} onClose={onClose} title="Add a custom model" description="Any OpenAI-compatible endpoint. The router treats it as hosted in the region you enter (not verified), demo-only until vetted, P0/P1 data only, and prices as unverified." footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button onClick={() => void submit()} loading={pending} disabled={!form.key || !form.name || !form.base_url} data-testid="custom-submit">Add model</Button></>}>
      <div className="grid gap-3 sm:grid-cols-2">
        <Input id="cm-key" label="Key" placeholder="my-llm" value={form.key} onChange={set("key")} hint="lower-case, used in logs and the routing table" />
        <Input id="cm-name" label="Model name at the endpoint" placeholder="llama-3.3-70b" value={form.name} onChange={set("name")} />
        <Input id="cm-url" label="Base URL" placeholder="https://host/v1" value={form.base_url} onChange={set("base_url")} className="sm:col-span-2" />
        <Input id="cm-region" label="Region" placeholder="IN" value={form.region} onChange={set("region")} />
        <Input id="cm-location" label="Location (shown to people)" placeholder="Mumbai data centre" value={form.location} onChange={set("location")} />
        <Input id="cm-pin" label="Price in, $ per Mtok" type="number" step="0.01" value={form.price_in_usd_per_mtok} onChange={set("price_in_usd_per_mtok")} />
        <Input id="cm-pout" label="Price out, $ per Mtok" type="number" step="0.01" value={form.price_out_usd_per_mtok} onChange={set("price_out_usd_per_mtok")} />
        <Input id="cm-env" label="API key variable (optional)" placeholder="CUSTOM_MY_LLM_API_KEY" value={form.api_key_env} onChange={set("api_key_env")} />
        <Input id="cm-params" label="Parameters, billions (optional)" type="number" value={form.params_b} onChange={set("params_b")} hint="sets the assumed capability until an eval measures it" />
        <Input id="cm-quality" label="Quality prior 0–1 (optional)" type="number" step="0.01" value={form.quality_prior} onChange={set("quality_prior")} />
        <Input id="cm-licence" label="Licence" value={form.licence} onChange={set("licence")} />
      </div>
    </Dialog>
  );
}
