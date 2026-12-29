import { AlertTriangle, CheckCircle2, ShieldAlert } from "lucide-react";
import { motion } from "motion/react";
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { PageHeader } from "../components/AppShell";
import { Badge } from "../components/Badge";
import { Card } from "../components/Card";
import { BarList, ChartFrame, Columns, Dumbbell, MeterList, RangeBars, type Cell } from "../components/charts";
import { DocsLink } from "../components/DocsLink";
import { EmptyState } from "../components/EmptyState";
import { StatTile } from "../components/StatTile";
import { api, FAMILY_LABEL, type BenchmarkRow, type DashboardSummary, type FamilyMetrics, type Modelled, type Projection } from "../lib/api";
import { cn } from "../lib/cn";
import { fadeUp, stagger } from "../lib/motion";

const FAMILIES = ["onboarding", "exit", "leave", "helpdesk"] as const;
const WINDOWS = [7, 30, 90, 365] as const;
const inr2 = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const inr0 = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });
const int = new Intl.NumberFormat("en-IN");

export function inr(v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "–";
  return `₹${Math.abs(v) >= 100 ? inr0.format(v) : inr2.format(v)}`;
}
function pct(v: number | null | undefined): string {
  return v === null || v === undefined ? "–" : `${Math.round(v * 100)}%`;
}
function dur(s: number | null | undefined): string {
  if (s === null || s === undefined) return "–";
  if (s < 90) return `${Math.round(s)} s`;
  if (s < 5400) return `${Math.round(s / 60)} min`;
  if (s < 2 * 86400) return `${(s / 3600).toFixed(1)} h`;
  return `${(s / 86400).toFixed(1)} d`;
}
function when(iso: string | null | undefined): string {
  if (!iso) return "–";
  return new Date(iso).toLocaleString("en-IN", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
}

interface Aggregate { runs: number; completed: number; meanCost: number | null; noBackOffice: number | null; noHuman: number | null; escalationRate: number | null; reserved: number; reservedRate: number | null }

function aggregate(fams: Record<string, FamilyMetrics>): Aggregate {
  let runs = 0, completed = 0, costTotal = 0, costN = 0, noBO = 0, noH = 0, escalated = 0, reserved = 0;
  for (const f of Object.values(fams)) {
    const c = f.automation?.completed ?? f.completed ?? 0;
    runs += f.runs ?? 0;
    completed += c;
    costTotal += f.cost_inr?.total ?? 0;
    costN += f.cost_inr?.n ?? 0;
    noBO += (f.automation?.no_back_office_touch ?? 0) * c;
    noH += (f.automation?.no_human_touch ?? 0) * c;
    escalated += f.escalation?.runs_with_exception_or_outage ?? 0;
    reserved += f.escalation?.runs_with_reserved_decision ?? 0;
  }
  return {
    runs, completed, reserved,
    meanCost: costN ? costTotal / costN : null,
    noBackOffice: completed ? noBO / completed : null,
    noHuman: completed ? noH / completed : null,
    escalationRate: runs ? escalated / runs : null,
    reservedRate: runs ? reserved / runs : null,
  };
}

// A benchmark family reports cost_by_tier as { tier: { calls, cost_inr, list_cost_inr } } and
// cost_by_hardware_profile as { profile: cost_inr }; both shapes are summed here.
function sumBy(fams: Record<string, FamilyMetrics>, key: "cost_by_tier" | "cost_by_hardware_profile"): Array<{ label: string; value: number; hint?: string }> {
  const acc: Record<string, { value: number; calls: number }> = {};
  for (const f of Object.values(fams)) {
    for (const [k, v] of Object.entries(f[key] ?? {})) {
      const cost = typeof v === "number" ? v : Number(v?.cost_inr ?? 0);
      const calls = typeof v === "number" ? 0 : Number(v?.calls ?? 0);
      const cur = acc[k] ?? { value: 0, calls: 0 };
      acc[k] = { value: cur.value + (Number.isFinite(cost) ? cost : 0), calls: cur.calls + (Number.isFinite(calls) ? calls : 0) };
    }
  }
  return Object.entries(acc)
    .map(([label, { value, calls }]) => ({ label, value, hint: calls ? `${int.format(calls)} model calls` : undefined }))
    .sort((a, b) => b.value - a.value);
}

type Source = "live" | "benchmark";

export function DashboardPage() {
  const [days, setDays] = useState<number>(30);
  const [source, setSource] = useState<Source>("live");
  const [s, setS] = useState<DashboardSummary | null>(null);
  const [benches, setBenches] = useState<BenchmarkRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    api<DashboardSummary>("/api/dashboard/summary", { query: { days } })
      .then((d) => { if (alive) { setS(d); setLoading(false); } })
      .catch((e) => { if (alive) { setError(e instanceof Error ? e.message : String(e)); setLoading(false); } });
    return () => { alive = false; };
  }, [days]);
  useEffect(() => { void api<BenchmarkRow[]>("/api/dashboard/benchmarks").then(setBenches).catch(() => setBenches([])); }, []);

  const bench = s?.benchmark_latest ?? null;
  const fams = useMemo(() => (source === "benchmark" && bench ? bench.families : s?.families) ?? {}, [source, bench, s]);
  const proj: Projection | null = (source === "benchmark" ? bench?.projection : s?.projection) ?? null;
  const modelled: Modelled | null = (source === "benchmark" ? bench?.modelled ?? s?.modelled : s?.modelled) ?? null;
  const agg = useMemo(() => aggregate(fams), [fams]);
  const famRows = FAMILIES.map((k) => ({ key: k, label: FAMILY_LABEL[k], m: fams[k] ?? { runs: 0 } }));
  const sourceLabel = source === "benchmark" && bench ? `benchmark ${bench.tag}` : `live runs, last ${days} days`;
  const cycleKey: "simulated_seconds" | "machine_seconds" = source === "benchmark" ? "simulated_seconds" : "machine_seconds";

  if (error) return <EmptyState title="The dashboard could not load" body={error} />;
  if (!s) return <div className="skeleton h-64" aria-busy />;

  const costRows = famRows.map((r) => ({ label: r.label, median: r.m.cost_inr?.median ?? 0, mean: r.m.cost_inr?.mean ?? 0, p95: r.m.cost_inr?.p95 ?? 0, n: r.m.cost_inr?.n ?? 0 }));
  const dumbbellRows = famRows.map((r) => ({ label: r.label, measured: r.m.cost_inr?.median ?? 0, modelled: modelled?.per_run_inr?.[r.key] ?? 0, n: r.m.cost_inr?.n ?? 0 }));
  const tierRows = source === "benchmark" ? sumBy(fams, "cost_by_tier") : s.cost.by_tier.map((t) => ({ label: t.tier, value: t.cost_inr, hint: `${int.format(t.calls)} model calls` }));
  const profileRows = source === "benchmark" ? sumBy(fams, "cost_by_hardware_profile") : s.cost.by_hardware_profile.map((t) => ({ label: t.hardware_profile, value: t.cost_inr, hint: `${int.format(t.calls)} model calls` }));
  const daily = s.cost.daily.map((d) => ({ x: d.day, total: d.runs, completed: d.completed }));
  const famTable: Cell[][] = famRows.map((r) => [r.label, r.m.runs ?? 0, r.m.automation?.completed ?? r.m.completed ?? 0, inr(r.m.cost_inr?.median), inr(r.m.cost_inr?.p95), pct(r.m.automation?.no_back_office_touch), pct(r.m.automation?.no_human_touch), pct(r.m.escalation?.rate), pct(r.m.escalation?.reserved_rate), dur(r.m.cycle_time?.[cycleKey]?.median), r.m.model_calls ?? 0, r.m.model_calls ? `${pct(r.m.model_escalation_rate)} · ${inr(r.m.model_escalation_cost_inr ?? 0)}` : "–", r.m.semantic_cache_hits ?? 0]);
  const esc = s.cost.escalations;
  const faded = loading;

  return (
    <>
      <PageHeader
        eyebrow="Measurement"
        title="Impact dashboard"
        lead="Cost per completed workflow, both automation rates, cycle time and escalations, from the rows the runs wrote: cost ledger, step runs, human tasks and the audit log. Volumes and fixed costs are inputs and are marked as such. Nothing here is estimated unless it says modelled."
        actions={<DocsLink file="MEASUREMENT.md" anchor="dashboard">How the numbers are made</DocsLink>}
      />

      <div className="mb-5 flex flex-wrap items-center gap-3" role="group" aria-label="Scope">
        <div className="flex max-w-full overflow-x-auto rounded-md border border-line text-sm">
          {WINDOWS.map((w) => (
            <button key={w} type="button" onClick={() => setDays(w)} aria-pressed={days === w} className={cn("shrink-0 whitespace-nowrap px-3 py-1.5 transition-colors", days === w ? "bg-primary-soft font-semibold text-ink" : "text-ink-2 hover:bg-surface-2")}>
              {w === 365 ? "Last year" : `Last ${w} days`}
            </button>
          ))}
        </div>
        <div className="flex max-w-full overflow-x-auto rounded-md border border-line text-sm">
          <button type="button" onClick={() => setSource("live")} aria-pressed={source === "live"} className={cn("shrink-0 whitespace-nowrap px-3 py-1.5 transition-colors", source === "live" ? "bg-primary-soft font-semibold text-ink" : "text-ink-2 hover:bg-surface-2")}>Live runs</button>
          <button type="button" onClick={() => setSource("benchmark")} aria-pressed={source === "benchmark"} disabled={!bench} title={bench ? `benchmark ${bench.tag}` : "no benchmark stored yet: run `peopleos benchmark run`"} className={cn("px-3 py-1.5 transition-colors disabled:cursor-not-allowed disabled:opacity-50", source === "benchmark" ? "bg-primary-soft font-semibold text-ink" : "text-ink-2 hover:bg-surface-2")}>Latest benchmark</button>
        </div>
        <Badge tone={source === "benchmark" ? "accent" : "primary"} dot>{sourceLabel}</Badge>
        <span className="text-xs text-ink-3">hardware profile {s.hardware_profile}{bench && source === "benchmark" && bench.hardware_profile && bench.hardware_profile !== s.hardware_profile ? ` (benchmark ran on ${bench.hardware_profile})` : ""}</span>
        {source === "benchmark" && bench && (
          <span className="text-xs text-ink-3">
            {bench.scripted ? "scripted provider" : "real providers"} · {Math.round((bench.fault_rate ?? 0) * 100)}% faults injected · sizes {bench.sizes ? FAMILIES.map((f) => `${f} ${bench.sizes?.[f] ?? 0}`).join(", ") : "–"}
          </span>
        )}
      </div>

      <motion.div variants={stagger(0.04)} initial="hidden" animate="show" className={cn("mb-6 grid gap-3 lg:grid-cols-[minmax(0,1.4fr)_repeat(3,minmax(0,1fr))] xl:grid-cols-[minmax(0,1.6fr)_repeat(4,minmax(0,1fr))] transition-opacity", faded && "opacity-60")}>
        <motion.div variants={fadeUp} className="surface flex flex-col justify-between gap-2 p-5">
          <div className="flex items-center justify-between gap-2">
            <span className="eyebrow">Per completed workflow</span>
            <span className="rounded-full bg-ok-500/15 px-1.5 text-[10px] font-bold uppercase tracking-wider text-ok-700 dark:text-ok-500">measured</span>
          </div>
          <div className="font-semibold leading-none text-ink" style={{ fontSize: "3rem" }}>{inr(agg.meanCost)}</div>
          <div className="text-xs text-ink-3">mean model and compute cost · {int.format(agg.completed)} completed of {int.format(agg.runs)} started · {sourceLabel}</div>
        </motion.div>
        <StatTile label="No back-office touch" value={pct(agg.noBackOffice)} hint="completed runs no HR, IT or finance person had to touch" />
        <StatTile label="No human touch" value={pct(agg.noHuman)} hint="not even the subject or their manager" />
        <StatTile label="Escalated to a person" value={pct(agg.escalationRate)} hint="exception, conflict or outage tasks, reserved decisions counted separately" />
        <StatTile label="Reserved decisions" value={int.format(agg.reserved)} hint={`${pct(agg.reservedRate)} of runs reached a named human`} />
        <StatTile label="Monthly projection" value={inr(proj?.total_measured_inr_per_month)} measured={false} hint={`${int.format(proj?.members ?? 0)} members, volumes and fixed costs are inputs`} className="lg:col-span-2 xl:col-span-1" />
      </motion.div>

      <div className="mb-6 grid gap-4 xl:grid-cols-2">
        <ChartFrame faded={faded} title="Cost per completed workflow" subtitle={`INR per run by family, from the cost ledger · ${sourceLabel}`} legend={[{ label: "median", swatch: "dot" }, { label: "mean", swatch: "tick" }, { label: "p95", swatch: "soft" }]} table={{ columns: ["Family", "Median", "Mean", "p95", "Completed"], rows: costRows.map((r) => [r.label, inr(r.median), inr(r.mean), inr(r.p95), r.n]) }} note="Leave costs nothing: rules in code decide it, no model is called. Onboarding carries three model steps, exit two, helpdesk one unless the answer cache already holds it.">
          <RangeBars rows={costRows} format={inr} />
        </ChartFrame>
        <ChartFrame faded={faded} title="Modelled against measured" subtitle="INR per run: the pencil estimate in config/benchmark.yaml beside the measured median" legend={[{ label: "measured median", swatch: "dot" }, { label: "modelled", swatch: "ring" }]} table={{ columns: ["Family", "Measured median", "Modelled", "Gap"], rows: dumbbellRows.map((r) => [r.label, r.n ? inr(r.measured) : "no runs", inr(r.modelled), r.n ? inr(r.measured - r.modelled) : "–"]) }} note={modelled?.reference_model ? `Modelled at ${modelled.reference_model}: ${inr(modelled.inr_per_model_call)} per call of ${modelled.assumptions?.tokens_per_model_call.in ?? "?"} in / ${modelled.assumptions?.tokens_per_model_call.out ?? "?"} out tokens, ${Object.entries(modelled.assumptions?.model_calls_per_run ?? {}).map(([k, v]) => `${v} ${k}`).join(", ")} calls per run.` : modelled?.note ?? "No modelled estimate configured."}>
          <Dumbbell rows={dumbbellRows} format={inr} />
        </ChartFrame>
      </div>

      <div className="mb-6 grid gap-4 lg:grid-cols-3">
        <ChartFrame faded={faded} title="No back-office touch" subtitle="share of completed runs no HR, IT or finance person touched" table={{ columns: ["Family", "Rate", "Completed"], rows: famRows.map((r) => [r.label, pct(r.m.automation?.no_back_office_touch), r.m.automation?.completed ?? 0]) }}>
          <MeterList rows={famRows.filter((r) => r.m.automation).map((r) => ({ label: r.label, value: r.m.automation?.no_back_office_touch ?? 0, hint: `${r.m.automation?.completed ?? 0} completed runs` }))} />
        </ChartFrame>
        <ChartFrame faded={faded} title="No human touch" subtitle="share of completed runs with no human step at all" table={{ columns: ["Family", "Rate", "Completed"], rows: famRows.map((r) => [r.label, pct(r.m.automation?.no_human_touch), r.m.automation?.completed ?? 0]) }} note="Onboarding and exit always involve the person and a manager, so this rate is honest: it stays near zero there and only the helpdesk and rule-decided leave reach it.">
          <MeterList rows={famRows.filter((r) => r.m.automation).map((r) => ({ label: r.label, value: r.m.automation?.no_human_touch ?? 0, hint: `${r.m.automation?.completed ?? 0} completed runs` }))} />
        </ChartFrame>
        <ChartFrame faded={faded} title="Model spend by tier and hardware profile" subtitle={`INR in the cost ledger · ${sourceLabel}`} table={{ columns: ["Group", "INR"], rows: [...tierRows.map((r) => [`tier ${r.label}`, inr(r.value)] as Cell[]), ...profileRows.map((r) => [`profile ${r.label}`, inr(r.value)] as Cell[])] }}>
          <div className="flex flex-col gap-3">
            <div><div className="eyebrow mb-1">By tier</div><BarList rows={tierRows} format={inr} /></div>
            <div><div className="eyebrow mb-1">By hardware profile</div><BarList rows={profileRows} format={inr} /></div>
          </div>
        </ChartFrame>
      </div>

      <div className="mb-6 grid gap-4 xl:grid-cols-[minmax(0,1fr)_minmax(0,1.3fr)]">
        <ChartFrame faded={faded} title="Runs per day" subtitle={`workflow runs started, last ${days} days, live`} legend={[{ label: "completed", swatch: "bar" }, { label: "still open or failed", swatch: "muted" }]} table={{ columns: ["Day", "Started", "Completed", "INR"], rows: s.cost.daily.map((d) => [d.day, d.runs, d.completed, inr(d.cost_inr)]) }} note={source === "benchmark" ? "The daily view always shows the live window; a benchmark's runs all start on the day it ran." : undefined}>
          <Columns points={daily} />
        </ChartFrame>
        <Card eyebrow="By family" title={`Everything above as a table · ${sourceLabel}`} animate={false} className={cn("transition-opacity", faded && "opacity-60")}>
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-sm">
              <thead>
                <tr className="text-left text-xs uppercase tracking-wider text-ink-3">
                  {["Family", "Started", "Completed", "Median ₹", "p95 ₹", "No back office", "No human", "Escalated", "Reserved", "Cycle time", "Model calls", "Model escalations", "Cache hits"].map((h, i) => (
                    <th key={h} scope="col" className={cn("border-b border-line px-2 py-1.5 font-semibold whitespace-nowrap", i > 0 && "text-right")}>{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {famTable.map((r, i) => (
                  <tr key={i} className="border-b border-line last:border-b-0">
                    {r.map((v, j) => <td key={j} className={cn("px-2 py-1.5 whitespace-nowrap", j > 0 && "num text-right")}>{v}</td>)}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="mt-2 text-[11px] text-ink-3">Cycle time is the median from start to completion on the {source === "benchmark" ? "benchmark's simulated clock, which plays candidates, managers and approvers with realistic delays" : "wall clock"}. Model escalations are calls the router made to a more capable model after a cheaper one answered below the confidence gate, with what those calls cost. Cache hits are helpdesk answers served from the semantic cache without a model call.</p>
        </Card>
      </div>

      {proj && (
        <Card eyebrow="Projection" title={`Monthly cost at ${int.format(proj.members)} members`} animate={false} className={cn("mb-6 transition-opacity", faded && "opacity-60")} actions={<Badge tone="warn">volumes and fixed costs are inputs</Badge>}>
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-sm">
              <thead>
                <tr className="text-left text-xs uppercase tracking-wider text-ink-3">
                  <th className="border-b border-line px-2 py-1.5 font-semibold">Line</th>
                  <th className="border-b border-line px-2 py-1.5 text-right font-semibold">Volume / month <span className="normal-case tracking-normal text-warn-700">(input)</span></th>
                  <th className="border-b border-line px-2 py-1.5 text-right font-semibold">Measured mean ₹ / run</th>
                  <th className="border-b border-line px-2 py-1.5 text-right font-semibold">Runs measured</th>
                  <th className="border-b border-line px-2 py-1.5 text-right font-semibold">₹ / month, measured</th>
                  <th className="border-b border-line px-2 py-1.5 text-right font-semibold">₹ / month, list price</th>
                </tr>
              </thead>
              <tbody>
                {proj.lines.map((l) => (
                  <tr key={l.family} className="border-b border-line">
                    <td className="px-2 py-1.5">{FAMILY_LABEL[l.family] ?? l.family}</td>
                    <td className="num px-2 py-1.5 text-right">{int.format(l.monthly_volume)}</td>
                    <td className="num px-2 py-1.5 text-right">{l.runs_measured ? inr(l.measured_mean_inr) : "no runs"}</td>
                    <td className="num px-2 py-1.5 text-right">{int.format(l.runs_measured)}</td>
                    <td className="num px-2 py-1.5 text-right">{inr(l.measured_monthly_inr)}</td>
                    <td className="num px-2 py-1.5 text-right">{inr(l.list_monthly_inr)}</td>
                  </tr>
                ))}
                {Object.entries(proj.fixed_inr_per_month).map(([k, v]) => (
                  <tr key={k} className="border-b border-line text-ink-2">
                    <td className="px-2 py-1.5">{k.replace(/_/g, " ")} <span className="text-[10px] font-bold uppercase tracking-wider text-warn-700">input</span></td>
                    <td className="px-2 py-1.5 text-right">–</td><td className="px-2 py-1.5 text-right">–</td><td className="px-2 py-1.5 text-right">–</td>
                    <td className="num px-2 py-1.5 text-right">{inr(v)}</td>
                    <td className="num px-2 py-1.5 text-right">{inr(v)}</td>
                  </tr>
                ))}
                <tr className="font-semibold">
                  <td className="px-2 py-2">Total per month</td>
                  <td className="px-2 py-2 text-right">–</td><td className="px-2 py-2 text-right">–</td><td className="px-2 py-2 text-right">–</td>
                  <td className="num px-2 py-2 text-right">{inr(proj.total_measured_inr_per_month)}</td>
                  <td className="num px-2 py-2 text-right">{inr(proj.total_list_price_inr_per_month)}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <p className="mt-2 text-[11px] text-ink-3">{proj.note}. Measured uses what the providers actually charged after free credits; list price is what the same calls would cost at the published rates. Hosting, GPU and subscription lines are zero until a real bill exists; edit them in config/benchmark.yaml.</p>
        </Card>
      )}

      <div className="mb-6 grid gap-4 lg:grid-cols-3">
        <Card eyebrow="Governance" title="Every action through the policy point" animate={false} actions={<DocsLink file="SECURITY_AND_PRIVACY.md" anchor="reserved-decisions">Reserved</DocsLink>}>
          <ul className="text-sm">
            <Row tone="ok" label="Auto-approvals" value="0" hint="none, by construction: a reserved decision needs a named person and a fresh sign-in" />
            <Row tone={!s.governance.kill_switch.read_ok ? "danger" : s.governance.kill_switch.paused.length ? "warn" : "ok"} label="Kill switch" value={!s.governance.kill_switch.read_ok ? "unreadable" : s.governance.kill_switch.paused.length ? `${s.governance.kill_switch.paused.length} paused` : "all live"} hint={!s.governance.kill_switch.read_ok ? "controls could not be read: writes fail closed" : s.governance.kill_switch.paused.map((p) => `${p.scope} ${p.target}: ${p.reason}`).join("; ") || "no scope paused"} />
            <Row label="Policy decisions audited" value={int.format(s.governance.pdp_decisions)} hint={`${int.format(s.governance.pdp_denies)} denied in the window`} />
            <Row tone={s.governance.agent_denies ? "warn" : "neutral"} label="Agent actions denied" value={int.format(s.governance.agent_denies)} hint="an agent asked for more than the person it acts for may do" />
            <Row label="Reserved decisions made" value={int.format(s.governance.reserved_decided)} hint={`${int.format(s.governance.reserved_tasks_open)} waiting on a person now`} />
            <Row label="Approvals with step-up" value={`${int.format(s.governance.approvals_with_step_up)} / ${int.format(s.governance.approvals_total)}`} hint="reserved approvals re-authenticate; the rest are ordinary approvals" />
            <Row tone={s.governance.security_events_unhandled ? "warn" : "neutral"} label="Security events" value={int.format(s.governance.security_events)} hint={`${int.format(s.governance.security_events_unhandled)} not yet handled`} />
            <Row tone={s.governance.bulk_read_alerts ? "warn" : "neutral"} label="Bulk-read alerts" value={int.format(s.governance.bulk_read_alerts)} hint="someone browsed more rows than the limit allows" />
            <Row label="Reserved registry" value={`v${s.governance.reserved_registry_version}`} hint="HR can add to the list, never remove" />
          </ul>
        </Card>
        <Card eyebrow="Compliance" title="DPDP controls in numbers" animate={false} actions={<DocsLink file="SECURITY_AND_PRIVACY.md" anchor="field-masking-and-reveal">Reveal</DocsLink>}>
          <ul className="text-sm">
            <Row label="Sensitive reveals logged" value={int.format(s.compliance.reveals_logged)} hint="each with a purpose and the person who looked" />
            <Row label="Record reads logged" value={int.format(s.compliance.reads_logged)} hint="row counts per read, feeding the bulk-read alert" />
            <Row label="Consents on record" value={int.format(s.compliance.consents)} hint="notice version and channel kept with each" />
            <Row tone={s.compliance.dsar_requests.open ? "warn" : "neutral"} label="Data subject requests" value={`${int.format(s.compliance.dsar_requests.open)} open / ${int.format(s.compliance.dsar_requests.n)}`} hint="access, correction and erasure" />
            <Row label="Complaints routed" value={int.format(s.compliance.complaints_routed)} hint="to the committee vault, no model ever sees the text" />
            <Row label="Model payloads logged" value={int.format(s.compliance.model_payloads_logged)} hint="every model input is kept, masked, for the viewer" />
            <Row label="Active data key" value={s.compliance.encryption_key.key_id ? s.compliance.encryption_key.key_id.slice(0, 12) : "–"} hint={s.compliance.encryption_key.created_at ? `since ${when(s.compliance.encryption_key.created_at)}` : "no key yet"} />
            <Row label="Last retention job" value={s.compliance.retention_last_job.ran_at ? when(s.compliance.retention_last_job.ran_at) : "not run"} hint={s.compliance.retention_last_job.entity ? `${s.compliance.retention_last_job.action} ${s.compliance.retention_last_job.entity}: ${s.compliance.retention_last_job.rows_affected ?? 0} rows` : "peopleos privacy retention"} />
          </ul>
        </Card>
        <Card eyebrow="Safe failure" title="What broke and how it stopped" animate={false} actions={<DocsLink file="OPERATIONS.md" anchor="safe-failure">Runbook</DocsLink>}>
          <ul className="text-sm">
            <Row tone={s.safe_failure.runs_failed ? "warn" : "ok"} label="Runs failed" value={int.format(s.safe_failure.runs_failed)} hint="stopped with an error, state kept for a person" />
            <Row tone={s.safe_failure.runs_paused ? "warn" : "neutral"} label="Runs paused" value={int.format(s.safe_failure.runs_paused)} hint="held by the kill switch or a budget stop" />
            <Row label="Steps retried" value={int.format(s.safe_failure.steps_retried)} hint="idempotent retries after a connector or model fault" />
            <Row tone={s.safe_failure.outage_tasks ? "warn" : "neutral"} label="Outage tasks" value={int.format(s.safe_failure.outage_tasks)} hint="a system stayed down past the retries, so a person took over" />
            <Row label="Exception and conflict tasks" value={int.format(s.safe_failure.exception_tasks)} hint="the rules could not decide alone" />
            <Row tone={s.safe_failure.budget_tasks ? "warn" : "neutral"} label="Budget stops" value={int.format(s.safe_failure.budget_tasks)} hint="a run reached its INR budget and asked" />
            <Row label="Model calls failed" value={int.format(s.safe_failure.model_calls_failed)} hint={`${int.format(s.safe_failure.model_retries)} failed over to the next candidate`} />
            <Row tone={esc.escalated_calls ? "warn" : "ok"} label="Model escalations" value={pct(esc.rate)} hint={esc.calls ? `${int.format(esc.escalated_calls)} of ${int.format(esc.calls)} model calls went to a more capable model after a weak answer · ${inr(esc.cost_inr)} spent on them` : "no model call in this window"} />
            {esc.by_workflow.filter((w) => w.escalated_calls > 0).slice(0, 4).map((w) => (
              <Row key={w.workflow_id} label={`· ${w.workflow_id}`} value={pct(w.rate)} hint={`${int.format(w.escalated_calls)} of ${int.format(w.calls)} calls · ${inr(w.cost_inr)}`} />
            ))}
            {source === "benchmark" && bench?.faults_injected && (
              <Row label="Faults injected by the benchmark" value={Object.values(bench.faults_injected).reduce((a, b) => a + b, 0).toString()} hint={Object.entries(bench.faults_injected).map(([k, v]) => `${v} ${k}`).join(", ")} />
            )}
          </ul>
        </Card>
      </div>

      <Card eyebrow="Benchmark runs" title="Stored results, newest first" animate={false} className="mb-6" actions={<DocsLink file="MEASUREMENT.md" anchor="benchmark">Harness</DocsLink>}>
        {benches.length === 0 ? (
          <p className="text-sm text-ink-3">No benchmark stored yet. Run <code className="num">peopleos benchmark run --scripted --scale 0.1</code> for a provider-free pass, or without --scripted for real providers.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-sm">
              <thead>
                <tr className="text-left text-xs uppercase tracking-wider text-ink-3">
                  {["Tag", "Started", "Providers", "Faults", "Sizes", "Profile", "₹ / month projected", "Commit"].map((h, i) => <th key={h} scope="col" className={cn("border-b border-line px-2 py-1.5 font-semibold whitespace-nowrap", i >= 6 && "text-right")}>{h}</th>)}
                </tr>
              </thead>
              <tbody>
                {benches.map((b) => (
                  <tr key={b.tag} className="border-b border-line last:border-b-0">
                    <td className="num px-2 py-1.5 whitespace-nowrap">{b.tag}</td>
                    <td className="px-2 py-1.5 whitespace-nowrap">{when(b.started_at)}</td>
                    <td className="px-2 py-1.5">{b.scripted ? <Badge tone="neutral">scripted</Badge> : <Badge tone="primary">real</Badge>}</td>
                    <td className="num px-2 py-1.5">{Math.round((b.fault_rate ?? 0) * 100)}%{b.faults_injected ? ` (${Object.values(b.faults_injected).reduce((a, c) => a + c, 0)} hit)` : ""}</td>
                    <td className="px-2 py-1.5 whitespace-nowrap">{b.sizes ? FAMILIES.map((f) => `${b.sizes?.[f] ?? 0}`).join(" / ") : "–"}</td>
                    <td className="px-2 py-1.5">{b.hardware_profile ?? "–"}</td>
                    <td className="num px-2 py-1.5 text-right">{inr(b.projection?.total_measured_inr_per_month)}</td>
                    <td className="num px-2 py-1.5 text-right">{b.git_sha?.slice(0, 7) ?? "–"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="mt-2 text-[11px] text-ink-3">Sizes are onboarding / exit / leave / helpdesk runs requested. The published configuration is 200 / 150 / 500 / 500 with 10% faults; a smaller run says so here.</p>
          </div>
        )}
      </Card>
    </>
  );
}

function Row({ label, value, hint, tone = "neutral" }: { label: string; value: ReactNode; hint?: string; tone?: "ok" | "warn" | "danger" | "neutral" }) {
  const icon = tone === "ok" ? <CheckCircle2 size={14} className="text-ok-700 dark:text-ok-500" aria-hidden /> : tone === "warn" ? <AlertTriangle size={14} className="text-warn-700 dark:text-warn-500" aria-hidden /> : tone === "danger" ? <ShieldAlert size={14} className="text-danger-700 dark:text-danger-500" aria-hidden /> : <span className="inline-block size-3.5" aria-hidden />;
  return (
    <li className="flex items-start justify-between gap-3 border-b border-line py-1.5 last:border-b-0">
      <span className="flex min-w-0 items-start gap-2">
        <span className="mt-0.5 shrink-0">{icon}</span>
        <span className="min-w-0">
          <span className="text-ink">{label}</span>
          {hint && <span className="block text-[11px] leading-snug text-ink-3">{hint}</span>}
        </span>
      </span>
      <span className={cn("num shrink-0 font-semibold", tone === "danger" && "text-danger-700", tone === "warn" && "text-warn-700")}>{value}</span>
    </li>
  );
}
