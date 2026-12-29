import { motion } from "motion/react";
import { CheckCircle2, Circle, MinusCircle, ShieldAlert } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { PageHeader } from "../components/AppShell";
import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { DataTable } from "../components/DataTable";
import { Dialog, Drawer } from "../components/Dialog";
import { DocsLink } from "../components/DocsLink";
import { EmptyState } from "../components/EmptyState";
import { Input, Textarea } from "../components/Field";
import { useToast } from "../components/Toast";
import { api, fmtDateTime, type AdverseReport, type BoardCandidate, type CandidateDetail, type HiringBoard, type Requisition } from "../lib/api";
import { cn } from "../lib/cn";
import { stagger } from "../lib/motion";

type Tone = "neutral" | "primary" | "accent" | "ok" | "warn" | "danger" | "info";
const DECISION: Record<string, { tone: Tone; label: string; icon: ReactNode }> = {
  shortlist: { tone: "ok", label: "Shortlist", icon: <CheckCircle2 size={12} /> },
  hold: { tone: "warn", label: "Hold", icon: <MinusCircle size={12} /> },
  below_bar: { tone: "neutral", label: "Below bar", icon: <Circle size={12} /> },
};
const IMPACT: Record<string, { tone: Tone; label: string }> = {
  ok: { tone: "ok", label: "ok" },
  below_four_fifths: { tone: "warn", label: "below four-fifths" },
  too_few_to_judge: { tone: "neutral", label: "too few to judge" },
};

/** One hue for magnitude: the score bar on its own track, the figure in text ink. */
function ScoreBar({ value }: { value: number }) {
  return (
    <span className="flex items-center gap-2">
      <span className="relative h-1.5 w-24 overflow-hidden rounded-full" style={{ background: "var(--viz-track)" }} aria-hidden>
        <span className="absolute inset-y-0 left-0 rounded-r-[4px]" style={{ width: `${Math.max(1, Math.min(100, value))}%`, background: "var(--viz-1)" }} />
      </span>
      <span className="num text-sm">{value.toFixed(1)}</span>
    </span>
  );
}

function DecisionBadge({ c }: { c: BoardCandidate }) {
  if (c.stage === "rejected") return <Badge tone="danger">rejected</Badge>;
  if (c.open_task?.kind === "security") return <Badge tone="danger"><ShieldAlert size={12} /> quarantined</Badge>;
  const d = c.ranking ? DECISION[c.ranking.decision] : undefined;
  if (!d) return <Badge tone="neutral">{c.stage}</Badge>;
  return <Badge tone={d.tone}>{d.icon} {d.label}</Badge>;
}

export function HiringPage() {
  const toast = useToast();
  const [reqs, setReqs] = useState<Requisition[] | null>(null);
  const [viewer, setViewer] = useState<{ recruiter: boolean; staff: boolean; can_report: boolean }>({ recruiter: false, staff: false, can_report: false });
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [board, setBoard] = useState<HiringBoard | null>(null);
  const [report, setReport] = useState<AdverseReport | null>(null);
  const [detail, setDetail] = useState<CandidateDetail | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [override, setOverride] = useState({ rank: "1", reason: "" });
  const [rejecting, setRejecting] = useState(false);
  const [rejectReason, setRejectReason] = useState("");
  const poll = useRef<number | null>(null);

  const loadReqs = useCallback(() => {
    api<{ requisitions: Requisition[]; viewer: { recruiter: boolean; staff: boolean; can_report: boolean } }>("/api/hiring/requisitions")
      .then((d) => { setReqs(d.requisitions); setViewer(d.viewer); setSelected((s) => s ?? d.requisitions[0]?.req_id ?? null); })
      .catch((e) => { setError(e instanceof Error ? e.message : String(e)); setReqs([]); });
  }, []);
  const loadBoard = useCallback((reqId: string) => {
    api<HiringBoard>(`/api/hiring/requisitions/${reqId}/candidates`).then(setBoard).catch((e) => toast.error(e instanceof Error ? e.message : String(e)));
    api<AdverseReport>(`/api/hiring/requisitions/${reqId}/adverse-impact`).then(setReport).catch(() => setReport(null));
  }, [toast]);
  const loadDetail = useCallback((candId: string) => {
    api<CandidateDetail>(`/api/hiring/candidates/${candId}`).then((d) => { setDetail(d); setOverride({ rank: String(d.ranking?.rank ?? 1), reason: "" }); }).catch((e) => toast.error(e instanceof Error ? e.message : String(e)));
  }, [toast]);

  useEffect(() => { loadReqs(); }, [loadReqs]);
  useEffect(() => { if (selected) loadBoard(selected); }, [selected, loadBoard]);
  useEffect(() => () => { if (poll.current) window.clearInterval(poll.current); }, []);

  const refresh = () => { loadReqs(); if (selected) loadBoard(selected); if (detail) loadDetail(detail.cand_id); };

  async function importApplications() {
    if (!selected) return;
    setBusy("import");
    try {
      const r = await api<{ started_runs: string[]; applications: number }>(`/api/hiring/requisitions/${selected}/applications/import`, { method: "POST", body: {} });
      toast.ok(`${r.applications} application${r.applications === 1 ? "" : "s"} sent for ranking`, "The worker scores each one in code and opens a review task for the recruiter.");
      let ticks = 0;
      if (poll.current) window.clearInterval(poll.current);
      poll.current = window.setInterval(() => { ticks += 1; refresh(); if (ticks >= 12 && poll.current) { window.clearInterval(poll.current); poll.current = null; } }, 2500);
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  }

  async function submitOverride() {
    if (!detail) return;
    setBusy("override");
    try {
      await api(`/api/hiring/candidates/${detail.cand_id}/override`, { method: "POST", body: { rank: Number(override.rank), reason: override.reason } });
      toast.ok("Rank overridden", "Your reason is in the audit chain next to the computed rank.");
      refresh();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  }

  async function requestRejection() {
    if (!detail) return;
    setBusy("reject");
    try {
      await api(`/api/hiring/candidates/${detail.cand_id}/reject`, { method: "POST", body: { reason: rejectReason } });
      toast.ok("Reserved decision opened", "The hiring manager, then the Head of HR, decide with step-up. Nothing changed yet.");
      setRejecting(false);
      setRejectReason("");
      refresh();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  }

  const req = reqs?.find((r) => r.req_id === selected) ?? null;
  const candidates = board?.candidates ?? [];
  const columns = [
    { key: "rank", header: "Rank", width: "6rem", render: (c: BoardCandidate) => c.ranking ? <span className="flex items-center gap-1.5"><span className="num font-semibold">#{c.ranking.rank}</span>{c.ranking.override && <Badge tone="accent">override</Badge>}</span> : <span className="text-ink-3">–</span> },
    { key: "token", header: "Candidate", mono: true, render: (c: BoardCandidate) => c.token },
    { key: "score", header: "Score", render: (c: BoardCandidate) => c.ranking ? <ScoreBar value={c.ranking.score} /> : <span className="text-ink-3">not ranked</span> },
    { key: "decision", header: "Decision", render: (c: BoardCandidate) => <DecisionBadge c={c} /> },
    { key: "stage", header: "Stage", render: (c: BoardCandidate) => <span className="text-ink-2">{c.stage}</span> },
    { key: "waiting", header: "Waiting on", render: (c: BoardCandidate) => c.open_task ? <span className="text-sm text-ink-2">{c.open_task.kind.replace(/_/g, " ")} · {c.open_task.assignee}{c.open_task.reserved ? " · reserved" : ""}</span> : <span className="text-ink-3">{c.run?.state ?? "–"}</span> },
  ];

  return (
    <div>
      <PageHeader
        eyebrow="Hiring pack"
        title="Hiring"
        lead="Blind ranking on the requisition's job-relevant criteria, scored in code with an evidence span per criterion. Name, photo, gender, age and address never enter the score; a recruiter reviews every rank and may override it with a logged reason; rejection is reserved for the hiring manager and the Head of HR."
        actions={<div className="flex items-center gap-3"><DocsLink file="ADD_A_SERVICE_LINE.md" anchor="the-hiring-example">Hiring pack</DocsLink><Button variant="secondary" onClick={refresh}>Refresh</Button></div>}
      />
      {error && <p role="alert" className="mb-4 text-sm text-danger-700">{error}</p>}
      <div className="grid gap-6 lg:grid-cols-[18rem_minmax(0,1fr)]">
        <nav aria-label="Requisitions" className="surface p-2">
          {reqs === null && <div className="skeleton m-2 h-24" />}
          {reqs?.length === 0 && <EmptyState title="No requisitions" body="Nothing to rank on your requisitions." />}
          <ul className="flex flex-col gap-1">
            {reqs?.map((r) => (
              <li key={r.req_id}>
                <button onClick={() => { setSelected(r.req_id); setBoard(null); }} className={cn("w-full rounded-md px-3 py-2 text-left text-sm", selected === r.req_id ? "bg-primary-soft text-ink" : "text-ink-2 hover:bg-surface-2")} aria-current={selected === r.req_id ? "true" : undefined}>
                  <span className="block font-semibold">{r.title}</span>
                  <span className="num block text-xs text-ink-3">{r.req_id} · {r.counts.applicants} applied · {r.counts.ranked} ranked · {r.counts.shortlisted} shortlisted</span>
                </button>
              </li>
            ))}
          </ul>
        </nav>
        <motion.div variants={stagger(0.05)} initial="hidden" animate="show" className="flex flex-col gap-6">
          {req && (
            <Card eyebrow={req.req_id} title={req.title} actions={viewer.staff ? <Button onClick={() => void importApplications()} loading={busy === "import"} disabled={req.counts.awaiting === 0}>Rank new applications{req.counts.awaiting ? ` (${req.counts.awaiting})` : ""}</Button> : undefined}>
              <dl className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-3">
                <div><dt className="text-ink-3">Hiring manager</dt><dd>{req.hiring_manager.name || "–"}</dd></div>
                <div><dt className="text-ink-3">Recruiter</dt><dd>{req.recruiter.name || "–"}</dd></div>
                <div><dt className="text-ink-3">Level</dt><dd className="num">{req.level_key ?? "–"}</dd></div>
              </dl>
              <div className="mt-3 flex flex-wrap gap-1.5" aria-label="Criteria and weights">
                {req.criteria.map((c) => <Badge key={c.key} tone="primary">{c.label} · {Math.round(c.weight * 100)}%</Badge>)}
                <Badge tone="neutral">excluded: name, photo, gender, age, address</Badge>
              </div>
            </Card>
          )}
          <Card title="Ranking" eyebrow="Blind: tokens, not names" padded={false}>
            <DataTable<BoardCandidate>
              columns={columns}
              rows={candidates}
              rowKey={(c) => c.cand_id}
              onRowClick={(c) => loadDetail(c.cand_id)}
              loading={board === null && selected !== null}
              empty={<EmptyState title="No applications yet" body="Import applications to rank them; every rank arrives with its reasons." />}
              caption="Every rank carries criteria, weights and an evidence span. Click a row for the explanation."
            />
          </Card>
          {viewer.can_report && report && (
            <Card title="Adverse impact (four-fifths test)" eyebrow="Counted in code · never a model input">
              <p className="mb-3 text-sm text-ink-2">{report.basis}. {report.with_demographics} of {report.candidates} applicants disclosed demographics voluntarily; groups under five people are reported but not judged.</p>
              <div className="grid gap-4 md:grid-cols-2">
                {Object.entries(report.dimensions).map(([dim, d]) => (
                  <div key={dim}>
                    <div className="mb-1 flex items-center justify-between"><span className="text-sm font-semibold capitalize">{dim.replace("_", " ")}</span><Badge tone={d.verdict === "review" ? "warn" : d.verdict === "insufficient_data" ? "neutral" : "ok"}>{d.verdict.replace(/_/g, " ")}</Badge></div>
                    <table className="w-full text-sm">
                      <thead><tr className="text-left text-xs text-ink-3"><th className="py-1 font-medium">Group</th><th className="py-1 text-right font-medium">Selected</th><th className="py-1 text-right font-medium">Rate</th><th className="py-1 text-right font-medium">Impact ratio</th><th className="py-1 font-medium">Status</th></tr></thead>
                      <tbody>
                        {d.rows.map((row) => (
                          <tr key={row.group} className="border-t border-line">
                            <td className="py-1">{row.group}</td>
                            <td className="num py-1 text-right">{row.selected}/{row.total}</td>
                            <td className="num py-1 text-right">{Math.round(row.rate * 100)}%</td>
                            <td className="num py-1 text-right">{row.impact_ratio === null ? "–" : row.impact_ratio.toFixed(2)}</td>
                            <td className="py-1"><Badge tone={IMPACT[row.status]?.tone ?? "neutral"}>{IMPACT[row.status]?.label ?? row.status}</Badge></td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ))}
              </div>
              <p className="mt-3 text-xs text-ink-3">{report.note}</p>
            </Card>
          )}
        </motion.div>
      </div>

      <Drawer open={detail !== null} onClose={() => setDetail(null)} title={detail ? detail.token : ""} description={detail ? `${detail.requisition.title} · ${detail.stage}${detail.ranking ? ` · rank #${detail.ranking.rank} · score ${detail.ranking.score.toFixed(1)}` : ""}` : undefined} wide>
        {detail && (
          <div className="flex flex-col gap-5">
            {detail.ranking ? (
              <>
                <section aria-label="Explanation">
                  <h4 className="mb-2 text-sm font-semibold">Why this rank</h4>
                  <table className="w-full text-sm">
                    <thead><tr className="text-left text-xs text-ink-3"><th className="py-1 font-medium">Criterion</th><th className="py-1 text-right font-medium">Weight</th><th className="py-1 text-right font-medium">Points</th><th className="py-1 font-medium">Evidence</th></tr></thead>
                    <tbody>
                      {detail.ranking.criteria.map((c) => (
                        <tr key={c.key} className="border-t border-line align-top">
                          <td className="py-1.5 pr-2"><span className="font-medium">{c.label}</span>{c.reason && <span className="block text-xs text-ink-3">{c.reason}</span>}</td>
                          <td className="num py-1.5 text-right">{Math.round(c.weight * 100)}%</td>
                          <td className="num py-1.5 text-right">{Math.round(c.points * 100)}%</td>
                          <td className="py-1.5 pl-2 text-xs text-ink-2"><span className="font-mono">{c.evidence_span}</span></td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  <dl className="mt-3 grid gap-x-6 gap-y-1 text-sm sm:grid-cols-2">
                    <div><dt className="text-ink-3">Computed rank</dt><dd className="num">#{detail.ranking.computed_rank ?? detail.ranking.rank}{detail.ranking.override ? ` · overridden to #${detail.ranking.override.rank}` : ""}</dd></div>
                    <div><dt className="text-ink-3">Shortlist rule</dt><dd className="num">{detail.ranking.shortlist_rule}</dd></div>
                    <div><dt className="text-ink-3">Method</dt><dd>{detail.ranking.method}{detail.ranking.extracted_by_model ? " · features extracted by a model from the masked resume" : ""}</dd></div>
                    <div><dt className="text-ink-3">Ranked</dt><dd className="num">{fmtDateTime(detail.ranking.ranked_at)}</dd></div>
                  </dl>
                  <div className="mt-3 flex flex-wrap gap-1.5" aria-label="Excluded attributes">
                    <span className="text-xs text-ink-3">Excluded before scoring:</span>
                    {detail.ranking.excluded.map((x) => <Badge key={x} tone="neutral">{x}</Badge>)}
                  </div>
                  {detail.ranking.override && (
                    <p className="mt-3 rounded-md bg-accent-soft p-3 text-sm"><span className="font-semibold">Recruiter override</span> to #{detail.ranking.override.rank} (was #{detail.ranking.override.previous_rank ?? "–"}): {detail.ranking.override.reason}</p>
                  )}
                </section>
                {viewer.recruiter && detail.stage !== "rejected" && (
                  <section aria-label="Override" className="rounded-md border border-line p-4">
                    <h4 className="mb-2 text-sm font-semibold">Override the rank</h4>
                    <p className="mb-3 text-xs text-ink-3">Your reason is mandatory and goes into the audit chain next to the computed rank. Overriding never rejects anyone.</p>
                    <div className="grid gap-3 sm:grid-cols-[8rem_1fr]">
                      <Input label="New rank" type="number" min={1} value={override.rank} onChange={(e) => setOverride({ ...override, rank: e.target.value })} />
                      <Textarea label="Reason" value={override.reason} onChange={(e) => setOverride({ ...override, reason: e.target.value })} placeholder="At least ten characters; this is recorded." rows={2} />
                    </div>
                    <div className="mt-3 flex justify-end"><Button onClick={() => void submitOverride()} loading={busy === "override"} disabled={override.reason.trim().length < 10}>Override rank</Button></div>
                  </section>
                )}
              </>
            ) : (
              <p className="text-sm text-ink-2">Not ranked yet{detail.open_task?.kind === "security" ? ": the resume tried to instruct the system, so a person reads it first. Nothing on the application changed." : "."}</p>
            )}
            {viewer.staff && detail.stage !== "rejected" && (
              <section aria-label="Reserved decision" className="flex flex-wrap items-center justify-between gap-3 rounded-md border border-line p-4">
                <div>
                  <h4 className="text-sm font-semibold">Rejection is a reserved decision</h4>
                  <p className="text-xs text-ink-3">The hiring manager, then the Head of HR, decide with re-authentication and the explanation in front of them.</p>
                </div>
                <Button variant="danger" onClick={() => setRejecting(true)}>Request rejection</Button>
              </section>
            )}
            {detail.tasks.length > 0 && (
              <section aria-label="Tasks">
                <h4 className="mb-2 text-sm font-semibold">Human tasks</h4>
                <ul className="flex flex-col gap-1 text-sm">
                  {detail.tasks.map((t) => <li key={t.task_id} className="flex flex-wrap items-center gap-2"><Badge tone={t.decision_id ? "accent" : "neutral"}>{t.kind}</Badge><span>{t.title ?? t.kind}</span><span className="num text-xs text-ink-3">{t.status} · {fmtDateTime(t.created_at)}</span></li>)}
                </ul>
              </section>
            )}
            {detail.audit.length > 0 && (
              <section aria-label="Audit trail">
                <h4 className="mb-2 text-sm font-semibold">Audit trail</h4>
                <ul className="flex flex-col gap-1 text-sm">
                  {detail.audit.map((a) => <li key={a.seq} className="flex flex-wrap items-baseline gap-2"><span className="num text-xs text-ink-3">{fmtDateTime(a.ts)}</span><span className="font-mono text-xs">{a.action}</span><span className="text-ink-2">{a.actor_type} {a.actor_id}</span>{typeof a.output_summary.reason === "string" && <span className="text-ink-2">· {String(a.output_summary.reason)}</span>}</li>)}
                </ul>
              </section>
            )}
          </div>
        )}
      </Drawer>

      <Dialog open={rejecting} onClose={() => setRejecting(false)} title="Request a rejection" description="Opens the reserved decision hiring.final: the hiring manager and then the Head of HR must each approve with step-up. The stage changes only after both." footer={<><Button variant="secondary" onClick={() => setRejecting(false)}>Cancel</Button><Button variant="danger" loading={busy === "reject"} disabled={rejectReason.trim().length < 10} onClick={() => void requestRejection()}>Send to the hiring manager</Button></>}>
        <Textarea label="Why" value={rejectReason} onChange={(e) => setRejectReason(e.target.value)} placeholder="At least ten characters; identifiers are masked before storage." rows={3} />
      </Dialog>
    </div>
  );
}
