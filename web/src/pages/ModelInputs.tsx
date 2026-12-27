import { ShieldCheck } from "lucide-react";
import { useCallback, useEffect, useState, type ReactNode } from "react";
import { Link } from "react-router";
import { PageHeader } from "../components/AppShell";
import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { DataTable, type Column } from "../components/DataTable";
import { Drawer } from "../components/Dialog";
import { DocsLink } from "../components/DocsLink";
import { EmptyState } from "../components/EmptyState";
import { Input, Select } from "../components/Field";
import { StatTile } from "../components/StatTile";
import { api, fmtDateTime, type CostSummary, type ModelConfig, type PayloadDetail, type PayloadRow } from "../lib/api";

const LIMITS = [
  { value: "50", label: "Last 50 calls" },
  { value: "200", label: "Last 200 calls" },
  { value: "500", label: "Last 500 calls" },
];

function inr(v: number): string {
  return `₹${v.toFixed(v !== 0 && Math.abs(v) < 1 ? 4 : 2)}`;
}

function pretty(v: unknown): string {
  if (v === null || v === undefined) return "–";
  if (typeof v === "string") {
    try {
      return JSON.stringify(JSON.parse(v), null, 2);
    } catch {
      return v;
    }
  }
  return JSON.stringify(v, null, 2);
}

function Fact({ k, v, mono }: { k: string; v: ReactNode; mono?: boolean }) {
  return (
    <div>
      <dt className="text-xs text-ink-3">{k}</dt>
      <dd className={mono ? "font-mono text-xs" : ""}>{v}</dd>
    </div>
  );
}

const SECTION = "mb-1.5 text-xs font-semibold uppercase tracking-wider text-ink-3";
const PRE = "max-h-96 overflow-auto rounded-md border border-line bg-surface-2 p-3 font-mono text-xs leading-relaxed";

export function ModelInputsPage() {
  const [rows, setRows] = useState<PayloadRow[] | null>(null);
  const [cfg, setCfg] = useState<ModelConfig | null>(null);
  const [costs, setCosts] = useState<CostSummary | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [runFilter, setRunFilter] = useState("");
  const [applied, setApplied] = useState("");
  const [limit, setLimit] = useState("50");
  const [detail, setDetail] = useState<PayloadDetail | null>(null);

  const load = useCallback(async () => {
    try {
      const query: Record<string, string> = { limit };
      if (applied) query.run_id = applied;
      const [p, m, c] = await Promise.all([
        api<PayloadRow[]>("/api/models/payloads", { query }),
        api<ModelConfig>("/api/models/config"),
        api<CostSummary>("/api/models/costs", { query: { since_days: "7" } }),
      ]);
      setRows(p);
      setCfg(m);
      setCosts(c);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, [limit, applied]);
  useEffect(() => { void load(); }, [load]);

  async function open(id: number) {
    try {
      setDetail(await api<PayloadDetail>(`/api/models/payloads/${id}`));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  if (error) return <EmptyState title="Could not load the model inputs" body={error} />;
  if (!rows || !cfg) return <div className="skeleton h-64" aria-busy />;

  const columns: Column<PayloadRow>[] = [
    { key: "ts", header: "When", nowrap: true, render: (r) => fmtDateTime(r.ts) },
    {
      key: "model",
      header: "Model",
      render: (r) => (
        <span>
          <span className="font-medium">{r.model}</span>
          <span className="block text-xs text-ink-3">{r.provider} · {r.tier}{r.hosting_region ? ` · ${r.hosting_region}` : ""}</span>
        </span>
      ),
    },
    { key: "purpose", header: "Purpose", render: (r) => <span className="text-ink-2">{r.purpose ?? "–"}</span> },
    { key: "agent_id", header: "Agent", mono: true, render: (r) => r.agent_id ?? "–" },
    { key: "run_id", header: "Run", mono: true, render: (r) => r.run_id ?? "–" },
    { key: "tokens", header: "Tokens in / out", align: "right", render: (r) => <span className="num">{r.tokens_in} / {r.tokens_out}</span> },
    { key: "cost_inr", header: "Cost", align: "right", render: (r) => <span className="num">{inr(r.cost_inr)}</span> },
    { key: "fields", header: "Fields sent / dropped", align: "right", render: (r) => <span className="num">{r.fields_sent} / {r.fields_dropped}</span> },
  ];

  return (
    <>
      <PageHeader
        eyebrow="Compliance"
        title="Model inputs"
        lead="Every model call is logged with exactly what left: the masked payload, the fields sent, and the fields the egress guard dropped with the reason. Aadhaar, PAN, bank details, phone, address, exact salary, health data and complaint text never appear here because they never leave. Names are replaced by per-run tokens before the call."
        actions={<DocsLink file="SECURITY_AND_PRIVACY.md" anchor="model-egress">Model egress</DocsLink>}
      />

      {costs && (
        <div className="mb-6 grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
          <StatTile label="Model calls" value={<span className="num">{costs.totals.calls}</span>} hint={`last ${costs.since_days} days · ${costs.totals.errors} errors · ${costs.totals.retries} retries`} />
          <StatTile label="Tokens in / out" value={<span className="num">{costs.totals.tokens_in} / {costs.totals.tokens_out}</span>} hint="counted from provider responses" />
          <StatTile label="Spent" value={<span className="num">{inr(costs.totals.cost_inr)}</span>} hint={`at list price ${inr(costs.totals.list_cost_inr)} · price table ${costs.price_table_version}`} />
          <StatTile label="Hosted today" value={<span className="num">{inr(costs.hosted_list_cost_today_inr)}</span>} hint={`daily hosted budget ${inr(costs.daily_hosted_budget_inr)}`} />
        </div>
      )}

      <Card eyebrow="Payload log" title="What left, call by call" animate={false} actions={<span className="text-xs text-ink-3">{rows.length} shown · click a row</span>}>
        <div className="mb-4 flex flex-wrap items-end gap-3">
          <Input label="Run id" placeholder="run_… (empty shows every run)" value={runFilter} onChange={(e) => setRunFilter(e.target.value)} className="min-w-64" />
          <Select label="Show" options={LIMITS} value={limit} onChange={(e) => setLimit(e.target.value)} />
          <Button variant="secondary" onClick={() => setApplied(runFilter.trim())}>Filter</Button>
        </div>
        <DataTable columns={columns} rows={rows} rowKey={(r) => String(r.id)} onRowClick={(r) => void open(r.id)} empty="No model has been called yet on this database. Run a workflow that needs one, or the benchmark." />
      </Card>

      <Card eyebrow="Model routing" title={`Models on the ${cfg.hardware_profile} profile`} animate={false} className="mt-6">
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-xs uppercase tracking-wider text-ink-3">
                <th className="py-2 pr-3">Tier</th>
                <th className="py-2 pr-3">Model</th>
                <th className="py-2 pr-3">Hosting</th>
                <th className="py-2 pr-3 text-right">USD per Mtok in / out</th>
                <th className="py-2 pr-3">Price confidence</th>
                <th className="py-2 pr-3">Licence</th>
                <th className="py-2">Status</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(cfg.tiers).map(([tier, models]) =>
                models.map((m, i) => (
                  <tr key={m.key} className="border-t border-line">
                    <td className="py-2 pr-3 font-medium">{i === 0 ? tier : ""}</td>
                    <td className="py-2 pr-3">
                      {m.name}
                      <span className="block text-xs text-ink-3">{m.provider}{m.free_tier ? " · free tier (demo only)" : ""}</span>
                    </td>
                    <td className="py-2 pr-3 text-ink-2">{m.region}{m.location ? ` · ${m.location}` : ""}</td>
                    <td className="num py-2 pr-3 text-right">{m.price_usd_per_mtok.in} / {m.price_usd_per_mtok.out}</td>
                    <td className="py-2 pr-3 text-ink-2">{m.price_confidence}</td>
                    <td className="py-2 pr-3 text-ink-2">{m.licence}</td>
                    <td className="py-2">{m.skipped_because ? <Badge tone="warn">{m.skipped_because}</Badge> : m.enabled ? <Badge tone="ok" dot>in use</Badge> : <Badge tone="neutral">disabled</Badge>}</td>
                  </tr>
                )),
              )}
            </tbody>
          </table>
        </div>
        <div className="mt-4 grid gap-4 md:grid-cols-2">
          <div>
            <div className={SECTION}>Never sent to any model</div>
            <div className="flex flex-wrap gap-1.5">{cfg.egress.never_send.map((k) => <Badge key={k} tone="danger">{k}</Badge>)}</div>
          </div>
          <div>
            <div className={SECTION}>Replaced by per-run tokens</div>
            <div className="flex flex-wrap gap-1.5">{cfg.egress.tokenise_keys.map((k) => <Badge key={k} tone="neutral">{k}</Badge>)}</div>
          </div>
        </div>
        <p className="mt-3 text-xs text-ink-3">
          Rules-only mode {cfg.rules_only ? "on: no model is called" : "off"} · ₹{cfg.fx_inr_per_usd} per USD · price table {cfg.price_table_version}. Document images are never sent to a hosted model.
        </p>
      </Card>

      <Drawer
        open={detail !== null}
        onClose={() => setDetail(null)}
        title="What the model saw"
        wide
        description={detail ? `${detail.model} (${detail.provider}${detail.hosting_region ? `, ${detail.hosting_region}` : ""}) · ${fmtDateTime(detail.ts)}` : undefined}
      >
        {detail && (
          <div className="space-y-5">
            <dl className="grid grid-cols-2 gap-x-6 gap-y-2 text-sm sm:grid-cols-3">
              <Fact k="Tier" v={detail.tier} />
              <Fact k="Purpose" v={detail.purpose ?? "–"} />
              <Fact k="Agent" v={detail.agent_id ?? "–"} mono />
              <Fact k="Run" v={detail.run_id ? <Link to={`/runs/${detail.run_id}`} className="text-primary hover:underline">{detail.run_id}</Link> : "–"} mono />
              <Fact k="Tokens in / out" v={`${detail.tokens_in} / ${detail.tokens_out}`} />
              <Fact k="Cost" v={inr(detail.cost_inr)} />
              <Fact k="Hosting" v={`${detail.hosting_region ?? "–"}${detail.hosting_location ? ` · ${detail.hosting_location}` : ""}`} />
            </dl>
            <section>
              <h3 className={SECTION}>Fields sent ({detail.fields_sent.length})</h3>
              <div className="flex flex-wrap gap-1.5">
                {detail.fields_sent.length ? detail.fields_sent.map((f) => <Badge key={f} tone="neutral">{f}</Badge>) : <span className="text-sm text-ink-3">free text only</span>}
              </div>
            </section>
            <section>
              <h3 className={SECTION}>Fields dropped ({detail.fields_dropped.length})</h3>
              {detail.fields_dropped.length ? (
                <ul className="divide-y divide-line rounded-md border border-line text-sm">
                  {detail.fields_dropped.map((d, i) => (
                    <li key={`${d.field}-${i}`} className="flex items-center justify-between gap-3 px-3 py-1.5">
                      <span className="font-mono text-xs">{d.field}</span>
                      <Badge tone="warn"><span className="inline-flex items-center gap-1"><ShieldCheck size={12} /> {d.reason}</span></Badge>
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="text-sm text-ink-3">Nothing needed dropping: the step asked only for fields this model may see.</p>
              )}
            </section>
            {detail.masked_entities.length > 0 && (
              <section>
                <h3 className={SECTION}>Masked inside free text</h3>
                <div className="flex flex-wrap gap-1.5">
                  {detail.masked_entities.map((e, i) => (
                    <Badge key={i} tone="info">{Object.entries(e).map(([k, v]) => `${k}: ${String(v)}`).join(" · ")}</Badge>
                  ))}
                </div>
              </section>
            )}
            <section>
              <h3 className={SECTION}>Payload as sent</h3>
              <pre className={PRE}>{pretty(detail.masked_payload)}</pre>
            </section>
            <section>
              <h3 className={SECTION}>Response summary</h3>
              <pre className={PRE}>{pretty(detail.response_summary)}</pre>
            </section>
          </div>
        )}
      </Drawer>
    </>
  );
}
