import { motion } from "motion/react";
import { useEffect, useState } from "react";
import { PageHeader } from "../components/AppShell";
import { Badge } from "../components/Badge";
import { Card } from "../components/Card";
import { DocsLink } from "../components/DocsLink";
import { EmptyState } from "../components/EmptyState";
import { api, STATUS_TONE, type Governance, type LifecycleState } from "../lib/api";
import { cn } from "../lib/cn";
import { fadeUp, stagger } from "../lib/motion";

const CLASSES = ["P0", "P1", "P2", "P3"] as const;

export function AccessPage() {
  const [g, setG] = useState<Governance | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [state, setState] = useState("active");
  useEffect(() => { void api<Governance>("/api/governance").then(setG).catch((e) => setError(e instanceof Error ? e.message : String(e))); }, []);
  if (error) return <EmptyState title="Could not load the matrix" body={error} />;
  if (!g) return <div className="skeleton h-64" aria-busy />;
  const current = g.lifecycle.find((s) => s.state === state) ?? g.lifecycle[0];
  return (
    <>
      <PageHeader eyebrow="Governance" title="Access and visibility" lead="Seven lifecycle states, eleven roles, four data classes. This page renders config/governance.yaml, the file row-level security and the masking layer enforce. Nothing here is a screenshot of intent: the tests in tests/test_pdp.py and tests/test_api_people.py hold every cell." actions={<DocsLink file="SECURITY_AND_PRIVACY.md" anchor="access-matrix">Access matrix</DocsLink>} />

      <Card eyebrow="Lifecycle" title="Candidate to archived: what happens and who sees what" animate={false} className="mb-6">
        <motion.ol variants={stagger(0.03)} initial="hidden" animate="show" className="grid gap-2 sm:grid-cols-4 xl:grid-cols-7">
          {g.lifecycle.map((s, i) => (
            <motion.li key={s.state} variants={fadeUp}>
              <button onClick={() => setState(s.state)} className={cn("w-full rounded-md border px-3 py-2 text-left transition-colors", s.state === state ? "border-primary bg-primary-soft" : "border-line hover:bg-surface-2")} aria-pressed={s.state === state}>
                <div className="flex items-center justify-between gap-2"><span className="text-xs text-ink-3">{i + 1}</span><Badge tone={STATUS_TONE[s.state] ?? "neutral"} dot>{s.title}</Badge></div>
                <div className="num mt-1 text-lg">{s.count === null ? "–" : s.count}</div>
                <div className="text-[11px] text-ink-3">{s.count === null ? "count visible to HR" : "people now"}</div>
              </button>
            </motion.li>
          ))}
        </motion.ol>
        <StateDetail s={current} />
      </Card>

      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_360px]">
        <Card padded={false} eyebrow="Roles × data classes" title="Who may do what with which data" actions={<DocsLink file="SECURITY_AND_PRIVACY.md" anchor="roles">Roles</DocsLink>} animate={false}>
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-sm">
              <thead><tr className="border-b border-line text-left text-xs uppercase tracking-wide text-ink-3"><th className="px-3 py-2">Role</th><th className="px-3 py-2">Scope</th>{CLASSES.map((c) => <th key={c} className="px-3 py-2">{c} · {g.data_classes[c]?.name}</th>)}<th className="px-3 py-2">Actions</th></tr></thead>
              <tbody>
                {Object.entries(g.roles).map(([name, r]) => (
                  <tr key={name} className={cn("border-b border-line align-top", g.you.roles.includes(name) && "bg-primary-soft/40")}>
                    <td className="px-3 py-2"><div className="font-semibold text-ink">{name}{g.you.roles.includes(name) && <span className="ml-1 text-[10px] uppercase text-primary">you</span>}</div><div className="text-xs text-ink-3">{r.description}</div>{r.inherits.length > 0 && <div className="text-[11px] text-ink-3">inherits {r.inherits.join(", ")}</div>}</td>
                    <td className="px-3 py-2 text-xs">{Object.keys(r.scopes).join(", ") || "–"}</td>
                    {CLASSES.map((c) => <td key={c} className="px-3 py-2 text-xs">{(r.data[c] ?? []).join(", ") || <span className="text-ink-3">–</span>}</td>)}
                    <td className="px-3 py-2 text-xs">
                      <div>{r.actions.join(", ") || "–"}</div>
                      {r.never.length > 0 && <div className="mt-1 text-danger-700">never: {r.never.join(", ")}</div>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
        <div className="space-y-6">
          <Card eyebrow="You" title={g.you.roles.join(" + ")} animate={false}>
            <p className="text-xs text-ink-3">Scopes: {Object.keys(g.you.scopes).join(", ") || "own record only"}</p>
            <p className="mt-2 text-xs text-ink-2"><strong>May:</strong> {g.you.actions.join(", ")}</p>
            {g.you.never.length > 0 && <p className="mt-2 text-xs text-danger-700"><strong>Never:</strong> {g.you.never.join(", ")}</p>}
            <p className="mt-3 text-xs text-ink-3">Bulk reads: {g.bulk_read.default_row_limit} rows a page; {g.bulk_read.alert_threshold_rows_per_minute} rows a minute raises an alert.</p>
          </Card>
          <Card eyebrow="Data classes" title="What may reach a model" animate={false}>
            <ul className="space-y-2 text-sm">{CLASSES.map((c) => <li key={c}><Badge tone={c === "P3" ? "danger" : c === "P2" ? "warn" : "ok"}>{c}</Badge> <strong>{g.data_classes[c]?.name}</strong> · {g.data_classes[c]?.to_model.replace("_", " ")}<div className="text-xs text-ink-3">{g.data_classes[c]?.examples.join(", ")}</div></li>)}</ul>
          </Card>
        </div>
      </div>

      <div className="mt-6 grid gap-6 lg:grid-cols-2">
        <Card padded={false} eyebrow="Fields" title="Classification, encryption, last four" animate={false}>
          <div className="overflow-x-auto">
          <table className="w-full border-collapse text-sm">
            <thead><tr className="border-b border-line text-left text-xs uppercase tracking-wide text-ink-3"><th className="px-3 py-2">Field</th><th className="px-3 py-2">Class</th><th className="px-3 py-2">Stored</th><th className="px-3 py-2">Notes</th></tr></thead>
            <tbody>{Object.entries(g.fields).map(([f, spec]) => (
              <tr key={f} className="border-b border-line"><td className="num px-3 py-1.5">{f}</td><td className="px-3 py-1.5"><Badge tone={spec.class === "P3" ? "danger" : spec.class === "P2" ? "warn" : "ok"}>{spec.class}</Badge></td><td className="px-3 py-1.5 text-xs">{spec.encrypted ? "AES-256-GCM" : "clear"}{spec.last4 ? " · last 4" : ""}</td><td className="px-3 py-1.5 text-xs text-ink-3">{[spec.model_blind && "model-blind", spec.untrusted && "untrusted input", spec.purpose && `purpose: ${spec.purpose}`].filter(Boolean).join(" · ")}</td></tr>
            ))}</tbody>
          </table>
          </div>
        </Card>
        <div className="space-y-6">
          <Card padded={false} eyebrow="Reveal rules" title="Who may see a P3 field in clear, and when" animate={false}>
            <div className="overflow-x-auto">
            <table className="w-full border-collapse text-sm">
              <thead><tr className="border-b border-line text-left text-xs uppercase tracking-wide text-ink-3"><th className="px-3 py-2">Field</th><th className="px-3 py-2">Roles</th><th className="px-3 py-2">At steps</th></tr></thead>
              <tbody>{Object.entries(g.reveal_rules).map(([f, r]) => <tr key={f} className="border-b border-line"><td className="num px-3 py-1.5">{f}</td><td className="px-3 py-1.5 text-xs">{r.roles.join(", ")}</td><td className="px-3 py-1.5 text-xs">{r.at_steps.join(", ")}</td></tr>)}</tbody>
            </table>
            </div>
            <p className="px-3 py-2 text-xs text-ink-3">Every reveal is logged with a purpose. Employees see their own P3 masked; the clear copy comes with a DSAR export.</p>
          </Card>
          <Card padded={false} eyebrow={`Reserved registry · v${g.reserved.version}`} title="Decisions only a named human makes" actions={<DocsLink file="SECURITY_AND_PRIVACY.md" anchor="reserved-decisions">Reserved</DocsLink>} animate={false}>
            <ul className="divide-y divide-line">
              {g.reserved.entries.map((e) => (
                <li key={e.id} className="px-3 py-2 text-sm">
                  <div className="flex flex-wrap items-center gap-2"><span className="font-semibold text-ink">{e.title}</span>{e.floor && <Badge tone="danger">floor · cannot be removed</Badge>}{e.model_blind && <Badge tone="warn">model-blind</Badge>}{e.step_up_auth && <Badge tone="info">step-up</Badge>}</div>
                  <div className="num mt-0.5 text-xs text-ink-3">{e.id} · {e.actions.join(", ")}</div>
                  <div className="text-xs text-ink-2">{e.by_policy_owner ? "policy owner" : e.chain.join(e.mode === "parallel" ? " + " : " → ")} · {e.mode}{e.evidence_required.length ? ` · evidence: ${e.evidence_required.join(", ")}` : ""}</div>
                </li>
              ))}
            </ul>
          </Card>
        </div>
      </div>
    </>
  );
}

function StateDetail({ s }: { s: LifecycleState }) {
  return (
    <div className="mt-4 grid gap-4 rounded-md border border-line bg-surface-2/60 p-4 md:grid-cols-3">
      <div><div className="eyebrow mb-1">What happens</div><p className="text-sm text-ink-2">{s.what_happens}</p>{s.packs.length > 0 && <p className="mt-1 text-xs text-ink-3">packs: {s.packs.join(", ")}</p>}</div>
      <div><div className="eyebrow mb-1">Agents do</div><p className="text-sm text-ink-2">{s.agents_do}</p><div className="eyebrow mb-1 mt-3">Humans decide</div><p className="text-sm text-ink-2">{s.humans_decide}</p></div>
      <div><div className="eyebrow mb-1">Who can see the record</div><div className="flex flex-wrap gap-1.5">{s.visible_to.map((v) => <Badge key={v}>{v}</Badge>)}</div>{s.fields_hidden.length > 0 && <p className="mt-2 text-xs text-ink-3">hidden: {s.fields_hidden.join(", ")}</p>}{s.note && <p className="mt-2 text-xs text-ink-3">{s.note}</p>}</div>
    </div>
  );
}
