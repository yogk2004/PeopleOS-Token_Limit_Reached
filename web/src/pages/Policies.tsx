import { motion } from "motion/react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { PageHeader } from "../components/AppShell";
import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { Dialog } from "../components/Dialog";
import { DocsLink } from "../components/DocsLink";
import { EmptyState } from "../components/EmptyState";
import { useToast } from "../components/Toast";
import { api, VERSION_TONE, type CheckReport, type HelpReply, type PolicyDetail, type PolicyReference, type PolicyRule, type PolicyVersion } from "../lib/api";
import { cn } from "../lib/cn";
import { fadeUp, stagger } from "../lib/motion";

type ResultTab = "problems" | "diff" | "tests" | "shadow";
type SideTab = "keywords" | "help";

function when(iso: string | null | undefined): string {
  if (!iso) return "–";
  return new Date(iso).toLocaleString("en-IN", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
}

export function PoliciesPage() {
  const toast = useToast();
  const [rules, setRules] = useState<PolicyRule[] | null>(null);
  const [you, setYou] = useState<{ user_id: string; can_propose: boolean; can_approve: boolean } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [detail, setDetail] = useState<PolicyDetail | null>(null);
  const [draft, setDraft] = useState("");
  const [report, setReport] = useState<CheckReport | null>(null);
  const [tab, setTab] = useState<ResultTab>("problems");
  const [busy, setBusy] = useState<string | null>(null);
  const [effectiveFrom, setEffectiveFrom] = useState("");
  const [note, setNote] = useState("");
  const [stepUp, setStepUp] = useState<{ version: PolicyVersion; action: "approve" | "activate" } | null>(null);
  const [reject, setReject] = useState<PolicyVersion | null>(null);
  const [side, setSide] = useState<SideTab>("keywords");
  const [reference, setReference] = useState<PolicyReference | null>(null);

  const loadList = useCallback(() => {
    api<{ rules: PolicyRule[]; you: { user_id: string; can_propose: boolean; can_approve: boolean } }>("/api/policies")
      .then((d) => { setRules(d.rules); setYou(d.you); setSelected((s) => s ?? d.rules.find((r) => r.rule_id === "exit.fnf_timeline")?.rule_id ?? d.rules[0]?.rule_id ?? null); })
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
  }, []);
  const loadDetail = useCallback((ruleId: string, keepDraft = false) => {
    api<PolicyDetail>(`/api/policies/${ruleId}`).then((d) => { setDetail(d); if (!keepDraft) { setDraft(d.yaml); setReport(null); } }).catch((e) => toast.error(e instanceof Error ? e.message : String(e)));
  }, [toast]);
  useEffect(() => { loadList(); void api<PolicyReference>("/api/policies/reference").then(setReference).catch(() => setReference(null)); }, [loadList]);
  useEffect(() => { if (selected) loadDetail(selected); }, [selected, loadDetail]);

  const grouped = useMemo(() => {
    const g: Record<string, PolicyRule[]> = {};
    for (const r of rules ?? []) (g[r.domain] ??= []).push(r);
    return Object.entries(g).sort(([a], [b]) => a.localeCompare(b));
  }, [rules]);
  const dirty = detail !== null && draft !== detail.yaml;

  async function check() {
    if (!selected) return;
    setBusy("check");
    try {
      const r = await api<CheckReport>(`/api/policies/${selected}/check`, { method: "POST", body: { yaml: draft } });
      setReport(r);
      setTab(r.problems.length ? "problems" : r.tests_passed ? "shadow" : "tests");
    } catch (e) { toast.error(e instanceof Error ? e.message : String(e)); } finally { setBusy(null); }
  }
  async function propose() {
    if (!selected) return;
    setBusy("propose");
    try {
      const v = await api<PolicyVersion>(`/api/policies/${selected}/versions`, { method: "POST", body: { yaml: draft, effective_from: effectiveFrom || null, note } });
      toast.ok(`Version ${v.semver} saved as ${v.status}${v.status === "tested" ? ": ready for a second approver" : ": fix the golden tests before approval"}`);
      setNote(""); setEffectiveFrom("");
      loadDetail(selected, true); loadList();
    } catch (e) { toast.error(e instanceof Error ? e.message : String(e)); } finally { setBusy(null); }
  }
  async function act(version: PolicyVersion, action: "approve" | "activate", token: string) {
    setBusy(action);
    try {
      const v = await api<PolicyVersion>(`/api/policies/versions/${version.id}/${action}`, { method: "POST", body: { step_up_token: token } });
      toast.ok(`Version ${v.semver} is now ${v.status}`);
      setStepUp(null);
      if (selected) loadDetail(selected, true);
      loadList();
    } catch (e) { toast.error(e instanceof Error ? e.message : String(e)); } finally { setBusy(null); }
  }
  async function doReject(version: PolicyVersion, reason: string) {
    try {
      await api(`/api/policies/versions/${version.id}/reject`, { method: "POST", body: { reason } });
      toast.ok(`Version ${version.semver} rejected`);
      setReject(null);
      if (selected) loadDetail(selected, true);
      loadList();
    } catch (e) { toast.error(e instanceof Error ? e.message : String(e)); }
  }

  if (error) return <EmptyState title="Could not load the rules" body={error} />;
  if (!rules) return <div className="skeleton h-64" aria-busy />;

  return (
    <>
      <PageHeader
        eyebrow="Definitions"
        title="Policy editor"
        lead="Rules in code, edited as data. Check a draft for schema problems, see the diff, run its golden tests and replay past decisions through it. A second person approves with a fresh sign-in before anything activates; the help panel drafts and never activates."
        actions={<DocsLink file="POLICY_AUTHORING.md" anchor="writing-policy-rules">How to write a rule</DocsLink>}
      />
      <div className="grid gap-4 xl:grid-cols-[15rem_minmax(0,1fr)_20rem]">
        <nav aria-label="Rules" className="surface max-h-[80dvh] overflow-y-auto p-3">
          {grouped.map(([domain, list]) => (
            <div key={domain} className="mb-3">
              <div className="eyebrow mb-1 px-2">{domain}</div>
              <ul className="flex flex-col gap-0.5">
                {list.map((r) => (
                  <li key={r.rule_id}>
                    <button type="button" onClick={() => setSelected(r.rule_id)} aria-current={r.rule_id === selected ? "true" : undefined} className={cn("w-full rounded-md px-2 py-1.5 text-left text-sm transition-colors", r.rule_id === selected ? "bg-primary-soft text-ink" : "text-ink-2 hover:bg-surface-2")}>
                      <div className="flex items-center justify-between gap-2">
                        <span className="truncate">{r.rule_id.split(".").slice(1).join(".")}</span>
                        <span className="num text-[11px] text-ink-3">{r.version}</span>
                      </div>
                      <div className="mt-0.5 flex flex-wrap items-center gap-1 text-[10px] text-ink-3">
                        <span>{r.owner}</span>
                        {r.needs_legal_confirmation && <Badge tone="warn" className="px-1.5 text-[9px]">legal</Badge>}
                        {r.pending_versions > 0 && <Badge tone="info" className="px-1.5 text-[9px]">{r.pending_versions} pending</Badge>}
                        {r.active_version_id !== null && <Badge tone="ok" className="px-1.5 text-[9px]">versioned</Badge>}
                      </div>
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </nav>

        <div className="flex min-w-0 flex-col gap-4">
          {detail ? (
            <>
              <Card animate={false} eyebrow={detail.domain} title={detail.rule_id} actions={<DocsLink file="POLICY_AUTHORING.md" anchor="document-schema">Schema</DocsLink>}>
                <div className="mb-2 flex flex-wrap items-center gap-2"><Badge tone="neutral">v{detail.version}</Badge><Badge tone="primary">{detail.owner}</Badge>{detail.needs_legal_confirmation && <Badge tone="warn" dot>needs legal confirmation</Badge>}</div>
                <p className="text-sm text-ink-2">{detail.description || "No description in the file yet."}</p>
                {detail.citation && <p className="mt-1 text-xs text-ink-3">Source: {detail.citation}</p>}
                <p className="mt-1 text-xs text-ink-3">
                  {detail.evaluations} recorded decisions{detail.last_evaluated ? `, last ${when(detail.last_evaluated)}` : ""} · inputs {Object.keys(detail.inputs).join(", ")} · outputs {detail.outputs.join(", ")}
                  {detail.override ? ` · running version ${detail.override.semver} from the editor, active since ${when(detail.override.activated_at)}` : ` · running from ${detail.path ?? "a stored version"}`}
                </p>
                <label className="mt-4 block">
                  <span className="eyebrow">Draft</span>
                  <textarea value={draft} onChange={(e) => setDraft(e.target.value)} spellCheck={false} aria-label="Rule YAML" className="num mt-1 block min-h-[26rem] w-full resize-y rounded-md border border-line bg-surface-2 p-3 text-xs leading-relaxed text-ink outline-none focus:ring-2 focus:ring-focus" />
                </label>
                <div className="mt-3 flex flex-wrap items-end gap-3">
                  <Button variant="secondary" onClick={() => void check()} loading={busy === "check"} disabled={!draft.trim()}>Check draft</Button>
                  {you?.can_propose && (
                    <>
                      <label className="text-xs text-ink-3">Effective from<input type="date" value={effectiveFrom} onChange={(e) => setEffectiveFrom(e.target.value)} className="mt-1 block rounded-md border border-line bg-surface px-2 py-1.5 text-sm text-ink" /></label>
                      <label className="min-w-[14rem] flex-1 text-xs text-ink-3">Note for the approver<input value={note} onChange={(e) => setNote(e.target.value)} placeholder="why this changes" className="mt-1 block w-full rounded-md border border-line bg-surface px-2 py-1.5 text-sm text-ink" /></label>
                      <Button onClick={() => void propose()} loading={busy === "propose"} disabled={!dirty || (report !== null && !report.ok)} title={!dirty ? "change the draft first" : report && !report.ok ? "fix the problems first" : "save as a version for a second approver"}>Propose version</Button>
                    </>
                  )}
                  {!dirty && <span className="text-xs text-ink-3">The draft matches what runs now.</span>}
                </div>
              </Card>

              {report && (
                <Card animate={false} eyebrow="Check" title={report.ok ? (report.tests_passed ? "Ready for a second approver" : "Schema fine, golden tests fail") : `${report.problems.length} problem${report.problems.length === 1 ? "" : "s"}`} actions={<Badge tone={report.ok ? (report.tests_passed ? "ok" : "warn") : "danger"} dot>{report.ok ? (report.tests_passed ? "tests pass" : "tests fail") : "not valid"}</Badge>}>
                  <div role="tablist" className="mb-3 flex gap-1 border-b border-line text-sm">
                    {(["problems", "diff", "tests", "shadow"] as const).map((t) => (
                      <button key={t} role="tab" type="button" aria-selected={tab === t} onClick={() => setTab(t)} className={cn("-mb-px border-b-2 px-3 py-1.5 capitalize", tab === t ? "border-primary font-semibold text-ink" : "border-transparent text-ink-3 hover:text-ink")}>
                        {t === "tests" ? `golden tests (${report.tests.filter((x) => x.ok).length}/${report.tests.length})` : t === "shadow" ? `shadow (${report.shadow?.changed ?? 0} changed)` : t === "diff" ? `diff (${report.diff.filter((l) => l.startsWith("+") || l.startsWith("-")).length} lines)` : `problems (${report.problems.length})`}
                      </button>
                    ))}
                  </div>
                  {tab === "problems" && (report.problems.length ? <ul className="list-disc pl-5 text-sm text-danger-700">{report.problems.map((p) => <li key={p}>{p}</li>)}</ul> : <p className="text-sm text-ink-2">The document parses and follows the schema.</p>)}
                  {tab === "diff" && (report.diff.length ? <pre className="num max-h-80 overflow-auto rounded-md bg-surface-2 p-3 text-xs leading-relaxed">{report.diff.map((l, i) => <div key={i} className={cn(l.startsWith("+") && !l.startsWith("+++") && "bg-ok-500/15", l.startsWith("-") && !l.startsWith("---") && "bg-danger-500/10", l.startsWith("@@") && "text-ink-3")}>{l}</div>)}</pre> : <p className="text-sm text-ink-2">No change against the running version.</p>)}
                  {tab === "tests" && (
                    <ul className="flex flex-col gap-1 text-sm">
                      {report.tests.map((t) => <li key={t.test} className="flex items-start gap-2"><Badge tone={t.ok ? "ok" : "danger"}>{t.ok ? "pass" : "fail"}</Badge><span>{t.test}{!t.ok && <span className="block text-xs text-danger-700">{t.failures.join("; ")}</span>}</span></li>)}
                      {!report.tests.length && <li className="text-ink-3">No golden tests: the draft needs at least one.</li>}
                    </ul>
                  )}
                  {tab === "shadow" && (report.shadow ? (
                    <div className="text-sm">
                      <p className="text-ink-2">{report.shadow.replayed} past decisions replayed through the draft: <strong>{report.shadow.same}</strong> unchanged, <strong>{report.shadow.changed}</strong> changed, <strong>{report.shadow.errors}</strong> could not run{report.shadow.first_error ? ` (${report.shadow.first_error})` : ""}. {report.shadow.note}.</p>
                      {report.shadow.samples.length > 0 && (
                        <ul className="mt-2 flex flex-col gap-2">
                          {report.shadow.samples.map((s, i) => <li key={i} className="rounded-md border border-line p-2 text-xs"><div className="text-ink-3">{when(s.at)} · inputs {JSON.stringify(s.inputs)}</div>{Object.entries(s.changes).map(([k, v]) => <div key={k} className="num">{k}: {String(v.before)} → {String(v.after)}</div>)}</li>)}
                        </ul>
                      )}
                    </div>
                  ) : <p className="text-sm text-ink-3">Shadow evaluation runs when the schema passes.</p>)}
                </Card>
              )}

              <Card animate={false} eyebrow="Versions" title="Proposed, approved and active versions" actions={<DocsLink file="POLICY_AUTHORING.md" anchor="from-draft-to-active">Approval flow</DocsLink>}>
                {detail.versions.length === 0 ? (
                  <p className="text-sm text-ink-3">No stored version yet: the file under policies/ runs as is.</p>
                ) : (
                  <motion.ul variants={stagger(0.03)} initial="hidden" animate="show" className="flex flex-col gap-2">
                    {detail.versions.map((v) => (
                      <motion.li key={v.id} variants={fadeUp} className="rounded-md border border-line p-3">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex flex-wrap items-center gap-2 text-sm">
                            <span className="num font-semibold">{v.semver}</span>
                            <Badge tone={VERSION_TONE[v.status]} dot>{v.status}</Badge>
                            <span className="text-xs text-ink-3">proposed by {v.proposed_by ?? "–"} {when(v.created_at)}</span>
                            {v.approved_by && <span className="text-xs text-ink-3">· approved by {v.approved_by} {when(v.approved_at)}{v.step_up_verified ? " with step-up" : ""}</span>}
                            {v.activated_at && <span className="text-xs text-ink-3">· active since {when(v.activated_at)}</span>}
                            {v.effective_from && <Badge tone="accent">effective {v.effective_from}</Badge>}
                            <Badge tone={v.tests_passed ? "ok" : "danger"}>{v.tests_passed ? `${v.tests_report?.length ?? 0} tests pass` : "tests fail"}</Badge>
                            {v.shadow_report && <span className="text-xs text-ink-3">· shadow {v.shadow_report.changed} changed of {v.shadow_report.replayed}</span>}
                          </div>
                          {you?.can_approve && (
                            <div className="flex gap-2">
                              {v.status === "tested" && <Button size="sm" variant="secondary" disabled={v.proposed_by === you.user_id} title={v.proposed_by === you.user_id ? "a second person must approve" : "approve with a fresh sign-in"} onClick={() => setStepUp({ version: v, action: "approve" })}>Approve</Button>}
                              {v.status === "approved" && <Button size="sm" onClick={() => setStepUp({ version: v, action: "activate" })}>Activate</Button>}
                              {(v.status === "proposed" || v.status === "tested" || v.status === "approved") && <Button size="sm" variant="ghost" onClick={() => setReject(v)}>Reject</Button>}
                            </div>
                          )}
                        </div>
                        {v.note && <p className="mt-1 text-xs text-ink-2">{v.note}</p>}
                        {v.status === "proposed" && <p className="mt-1 text-xs text-warn-700">Cannot be approved: {v.tests_report?.filter((t) => !t.ok).map((t) => t.test).join("; ") || "golden tests failed"}.</p>}
                      </motion.li>
                    ))}
                  </motion.ul>
                )}
              </Card>
            </>
          ) : <div className="skeleton h-96" aria-busy />}
        </div>

        <aside className="surface flex max-h-[80dvh] flex-col p-3">
          <div role="tablist" className="mb-2 flex gap-1 border-b border-line text-sm">
            {(["keywords", "help"] as const).map((t) => (
              <button key={t} role="tab" type="button" aria-selected={side === t} onClick={() => setSide(t)} className={cn("-mb-px border-b-2 px-3 py-1.5 capitalize", side === t ? "border-primary font-semibold text-ink" : "border-transparent text-ink-3 hover:text-ink")}>{t === "help" ? "Help chatbot" : "Keywords"}</button>
            ))}
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto pr-1">
            {side === "keywords" ? <KeywordPanel ref_={reference} /> : <HelpPanel ruleId={selected} draft={draft} onInsert={(snippet) => setDraft((d) => `${d.replace(/\s+$/, "")}\n\n# suggested by the help chatbot: check it, it is only a draft\n${snippet}\n`)} />}
          </div>
        </aside>
      </div>

      <StepUpDialog request={stepUp} onClose={() => setStepUp(null)} onToken={(token) => stepUp && void act(stepUp.version, stepUp.action, token)} busy={busy === "approve" || busy === "activate"} />
      <RejectDialog version={reject} onClose={() => setReject(null)} onReject={(reason) => reject && void doReject(reject, reason)} />
    </>
  );
}

function KeywordPanel({ ref_ }: { ref_: PolicyReference | null }) {
  if (!ref_) return <div className="skeleton h-40" aria-busy />;
  return (
    <div className="flex flex-col gap-4 text-sm">
      <section>
        <div className="eyebrow mb-1">Functions</div>
        <ul className="flex flex-col gap-1.5">
          {ref_.functions.map((f) => <li key={f.name}><code className="num text-xs text-ink">{f.signature}</code><div className="text-xs text-ink-2">{f.description}</div>{f.example && <div className="num text-[11px] text-ink-3">{f.example}</div>}</li>)}
        </ul>
      </section>
      <section><div className="eyebrow mb-1">Types</div><ul className="flex flex-col gap-1">{ref_.types.map((t) => <li key={t.type} className="text-xs"><code className="num text-ink">{t.type}</code> <span className="text-ink-2">{t.meaning}</span></li>)}</ul></section>
      <section><div className="eyebrow mb-1">Operators</div><ul className="num flex flex-col gap-0.5 text-xs text-ink-2">{ref_.operators.map((o) => <li key={o}>{o}</li>)}</ul></section>
      <section><div className="eyebrow mb-1">Refused</div><ul className="list-disc pl-4 text-xs text-ink-2">{ref_.forbidden.map((o) => <li key={o}>{o}</li>)}</ul></section>
      <section><div className="eyebrow mb-1">Document</div><p className="text-xs text-ink-2">required: <span className="num">{ref_.document.required.join(", ")}</span></p><p className="text-xs text-ink-2">optional: <span className="num">{ref_.document.optional.join(", ")}</span></p><p className="text-xs text-ink-2">flag kinds: <span className="num">{ref_.document.flag_kinds.join(", ")}</span></p></section>
      <section><div className="eyebrow mb-1">Lifecycle</div><ol className="list-decimal pl-4 text-xs text-ink-2">{ref_.lifecycle.map((o) => <li key={o}>{o}</li>)}</ol></section>
      <DocsLink file="POLICY_AUTHORING.md" anchor="keywords">Full keyword reference</DocsLink>
    </div>
  );
}

function HelpPanel({ ruleId, draft, onInsert }: { ruleId: string | null; draft: string; onInsert: (snippet: string) => void }) {
  const [question, setQuestion] = useState("");
  const [reply, setReply] = useState<HelpReply | null>(null);
  const [busy, setBusy] = useState(false);
  const toast = useToast();
  async function ask() {
    if (question.trim().length < 3) return;
    setBusy(true);
    try {
      setReply(await api<HelpReply>("/api/policies/help", { method: "POST", body: { question, rule_id: ruleId, draft_yaml: draft.slice(0, 20_000) } }));
    } catch (e) { toast.error(e instanceof Error ? e.message : String(e)); } finally { setBusy(false); }
  }
  return (
    <div className="flex flex-col gap-3 text-sm">
      <p className="text-xs text-ink-3">Grounded on the authoring guide and the rule schema, answered by the cheapest tier. It drafts and cites; it cannot save, propose, approve or activate, and it never sees employee data.</p>
      <label className="block"><span className="eyebrow">Ask</span><textarea value={question} onChange={(e) => setQuestion(e.target.value)} aria-label="Question for the help chatbot" rows={3} placeholder="How do I add a deadline two working days after the last working day?" className="mt-1 block w-full rounded-md border border-line bg-surface-2 p-2 text-sm text-ink outline-none focus:ring-2 focus:ring-focus" /></label>
      <Button size="sm" variant="secondary" onClick={() => void ask()} loading={busy} disabled={question.trim().length < 3}>Ask the guide</Button>
      {reply && (
        <div className="flex flex-col gap-2">
          <div className="rounded-md border border-line bg-surface-2 p-3 text-sm leading-relaxed">{reply.answer}</div>
          {reply.note && <p className="text-xs text-warn-700">{reply.note}</p>}
          {reply.citations.length > 0 && (
            <div><div className="eyebrow mb-1">Sources</div><ul className="flex flex-col gap-1">{reply.citations.map((c) => <li key={c.id} className="text-xs"><span className="num text-ink-3">{c.id}</span>{c.heading && <span className="text-ink-2"> · {c.heading}</span>}</li>)}</ul></div>
          )}
          {reply.suggested_yaml && (
            <div>
              <div className="mb-1 flex items-center justify-between"><span className="eyebrow">Suggested draft</span><Badge tone="warn">draft only</Badge></div>
              <pre className="num max-h-60 overflow-auto rounded-md bg-surface-2 p-2 text-xs">{reply.suggested_yaml}</pre>
              <Button size="sm" variant="ghost" className="mt-1" onClick={() => onInsert(reply.suggested_yaml)}>Insert into the draft for checking</Button>
            </div>
          )}
          <p className="num text-[11px] text-ink-3">{reply.model} · tier {reply.tier} · ₹{reply.cost_inr.toFixed(4)}</p>
        </div>
      )}
    </div>
  );
}

function StepUpDialog({ request, onClose, onToken, busy }: { request: { version: PolicyVersion; action: "approve" | "activate" } | null; onClose: () => void; onToken: (token: string) => void; busy: boolean }) {
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  useEffect(() => { setPassword(""); setError(null); }, [request]);
  async function submit() {
    if (!request) return;
    setPending(true); setError(null);
    try {
      const t = await api<{ step_up_token: string }>(`/api/policies/versions/${request.version.id}/step-up`, { method: "POST", body: { password } });
      onToken(t.step_up_token);
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); } finally { setPending(false); }
  }
  return (
    <Dialog open={request !== null} onClose={onClose} title={request ? `${request.action === "approve" ? "Approve" : "Activate"} ${request.version.rule_id} ${request.version.semver}` : ""} description="A reserved change needs a fresh sign-in. Your password is checked and a one-time token bound to this version is used once." footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button onClick={() => void submit()} loading={pending || busy} disabled={!password}>{request?.action === "approve" ? "Re-authenticate and approve" : "Re-authenticate and activate"}</Button></>}>
      <label className="block text-sm"><span className="eyebrow">Password</span><input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" className="mt-1 block w-full rounded-md border border-line bg-surface px-3 py-2 text-ink" /></label>
      {request?.action === "activate" && request.version.effective_from && <p className="mt-2 text-xs text-ink-3">Effective from {request.version.effective_from}: the record changes now, the running rule on that date.</p>}
      {error && <p className="mt-2 text-sm text-danger-700">{error}</p>}
    </Dialog>
  );
}

function RejectDialog({ version, onClose, onReject }: { version: PolicyVersion | null; onClose: () => void; onReject: (reason: string) => void }) {
  const [reason, setReason] = useState("");
  useEffect(() => setReason(""), [version]);
  return (
    <Dialog open={version !== null} onClose={onClose} title={version ? `Reject ${version.rule_id} ${version.semver}` : ""} description="The version stays in the record as rejected with your reason." footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="danger" onClick={() => onReject(reason)} disabled={reason.trim().length < 3}>Reject</Button></>}>
      <label className="block text-sm"><span className="eyebrow">Reason</span><input value={reason} onChange={(e) => setReason(e.target.value)} className="mt-1 block w-full rounded-md border border-line bg-surface px-3 py-2 text-ink" /></label>
    </Dialog>
  );
}
