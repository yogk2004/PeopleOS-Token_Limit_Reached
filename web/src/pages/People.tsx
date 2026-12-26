import { ShieldAlert } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { PageHeader } from "../components/AppShell";
import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { DataTable } from "../components/DataTable";
import { Drawer } from "../components/Dialog";
import { DocsLink } from "../components/DocsLink";
import { EmptyState } from "../components/EmptyState";
import { Input, Select } from "../components/Field";
import { MaskedValue } from "../components/Masked";
import { StatTile } from "../components/StatTile";
import { Timeline } from "../components/Timeline";
import { useToast } from "../components/Toast";
import { api, ApiError, fmtDate, fmtDateTime, P3_LABELS, STATUS_TONE, type AuditRow, type PeopleList, type PersonProfile, type PersonRow } from "../lib/api";
import { useAuth } from "../lib/auth";

const STATUSES = ["", "candidate", "offered", "preboarding", "active", "on_notice", "exited", "archived"];

export function PeoplePage() {
  const { me } = useAuth();
  const toast = useToast();
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("");
  const [limit, setLimit] = useState(50);
  const [list, setList] = useState<PeopleList | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const isWide = !!me?.roles.some((r) => ["hr_ops", "hr_head", "compliance"].includes(r));

  const load = useCallback(async () => {
    setError(null);
    try {
      setList(await api<PeopleList>("/api/people", { query: { q, status, limit } }));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, [q, status, limit]);
  useEffect(() => { void load(); }, [load]);

  return (
    <>
      <PageHeader eyebrow="System of record" title="People" lead={isWide ? "Everyone, as HR may see them: identifiers masked, the last four digits only where governance allows, a reveal only with a logged purpose." : "You and your direct reports. Managers never see sensitive fields; HR sees them masked."} actions={<><DocsLink file="SECURITY_AND_PRIVACY.md" anchor="field-masking-and-reveal">Masking and reveal</DocsLink><Button variant="secondary" onClick={() => void load()}>Refresh</Button></>} />
      <form className="mb-4 flex flex-wrap items-end gap-3" onSubmit={(e) => { e.preventDefault(); void load(); }}>
        <Input label="Search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="name, employee id, e-mail or title" className="w-72" />
        <Select label="Lifecycle state" value={status} onChange={(e) => setStatus(e.target.value)} options={STATUSES.map((s) => ({ value: s, label: s ? s.replace("_", " ") : "any state" }))} />
        {isWide && <Select label="Rows asked for" value={String(limit)} onChange={(e) => setLimit(Number(e.target.value))} options={[{ value: "25", label: "25" }, { value: "50", label: "50 (limit)" }, { value: "500", label: "500 (raises an alert)" }]} hint="The policy judges what you ask for" />}
        <Button type="submit">Search</Button>
      </form>
      {list?.bulk_alert && (
        <div role="alert" className="mb-4 flex items-start gap-3 rounded-md border border-danger-700/40 bg-danger-50 p-3 text-sm text-danger-700">
          <ShieldAlert size={18} className="mt-0.5 shrink-0" />
          <div><strong>Bulk-read alert raised.</strong> You asked for more rows than the governance limit of {list.limited_to}, or kept browsing past the per-minute threshold. The page stays limited, the read is logged with your name, and compliance sees the alert. Insider over-reach is detected, not prevented by secrecy.</div>
        </div>
      )}
      <Card padded={false} animate={false} eyebrow={list ? `${list.rows.length} shown${list.truncated ? ` · limited to ${list.limited_to}` : ""} · scope ${list.scope === "all" ? "everyone" : "you and your reports"}` : "People"} title="Directory">
        {error ? <EmptyState title="Could not load" body={error} /> : (
          <DataTable<PersonRow>
            columns={[
              { key: "name", header: "Name", render: (r) => <div><div className="font-semibold text-ink">{r.first_name} {r.last_name}</div><div className="num text-xs text-ink-3">{r.name_token} · token used in model payloads</div></div> },
              { key: "emp", header: "Employee id", mono: true, nowrap: true, render: (r) => r.emp_id },
              { key: "title", header: "Title", render: (r) => <div><div>{r.title ?? "–"}</div><div className="text-xs text-ink-3">{r.level_key} · {r.band_key}</div></div> },
              { key: "unit", header: "Unit", render: (r) => r.org_unit ?? r.org_unit_id ?? "–" },
              { key: "status", header: "State", render: (r) => <Badge tone={STATUS_TONE[r.status] ?? "neutral"} dot>{r.status.replace("_", " ")}</Badge> },
              { key: "manager", header: "Manager", render: (r) => r.manager_name ?? r.manager_emp_id ?? "–" },
              { key: "join", header: "Joined", mono: true, nowrap: true, render: (r) => fmtDate(r.join_date) },
            ]}
            rows={list?.rows ?? []}
            rowKey={(r) => r.emp_id}
            loading={!list && !error}
            onRowClick={(r) => setSelected(r.emp_id)}
            empty={<EmptyState title="Nobody matches" body="Try another name or state." />}
          />
        )}
      </Card>
      <ProfileDrawer empId={selected} onClose={() => setSelected(null)} onError={(m) => toast.error("Refused", m)} />
    </>
  );
}

function ProfileDrawer({ empId, onClose, onError }: { empId: string | null; onClose: () => void; onError: (m: string) => void }) {
  const [profile, setProfile] = useState<PersonProfile | null>(null);
  const [audit, setAudit] = useState<AuditRow[]>([]);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!empId) return;
    setProfile(null); setError(null); setAudit([]);
    void api<PersonProfile>(`/api/people/${empId}`).then(setProfile).catch((e) => setError(e instanceof Error ? e.message : String(e)));
    void api<AuditRow[]>("/api/audit", { query: { subject_id: empId, limit: 8 } }).then(setAudit).catch(() => setAudit([]));
  }, [empId]);
  const reveal = (field: string) => async (purpose: string, step: string) => {
    try {
      const r = await api<{ value: string | number | null }>(`/api/people/${empId}/reveal`, { body: { field, purpose, step_id: step } });
      return r.value === null ? "(empty)" : String(r.value);
    } catch (e) {
      const msg = e instanceof ApiError ? e.message : "Reveal refused";
      onError(msg);
      throw new Error(msg);
    }
  };
  return (
    <Drawer open={!!empId} onClose={onClose} wide title={profile ? `${profile.first_name} ${profile.last_name}` : (error ? "Not available" : "Loading…")} description={profile ? <span>{profile.title} · {profile.org_unit ?? profile.org_unit_id} · <Badge tone={STATUS_TONE[profile.status] ?? "neutral"} dot>{profile.status.replace("_", " ")}</Badge></span> : undefined}>
      {error && <EmptyState title="The policy said no" body={error} />}
      {profile && (
        <div className="space-y-5">
          <div className="grid gap-3 sm:grid-cols-3">
            <StatTile label="Your access" value={profile.access.rule} hint={`sensitive fields: ${profile.access.p3}`} measured={false} />
            <StatTile label="Lifecycle state" value={profile.status.replace("_", " ")} hint={profile.lifecycle.note ?? ""} measured={false} />
            <StatTile label="Joined" value={fmtDate(profile.join_date)} hint={profile.employment_type} measured={false} />
          </div>
          <Card eyebrow="P2 · personal" title="Record" animate={false}>
            <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-1.5 text-sm">
              <dt className="text-ink-3">Employee id</dt><dd className="num">{profile.emp_id}</dd>
              <dt className="text-ink-3">Pseudonym</dt><dd className="num">{profile.name_token} <span className="font-sans text-xs text-ink-3">(what a model sees instead of the name)</span></dd>
              <dt className="text-ink-3">E-mail</dt><dd>{profile.email}</dd>
              <dt className="text-ink-3">City</dt><dd>{profile.city ?? "–"}</dd>
              <dt className="text-ink-3">Level · band</dt><dd className="num">{profile.level_key} · {profile.band_key}</dd>
              <dt className="text-ink-3">Job family</dt><dd>{profile.job_family ?? "–"}</dd>
              <dt className="text-ink-3">Manager</dt><dd>{profile.manager_name ?? profile.manager_emp_id ?? "–"}</dd>
            </dl>
          </Card>
          <Card eyebrow="P3 · sensitive" title="Identifiers and pay" actions={<DocsLink file="SECURITY_AND_PRIVACY.md" anchor="field-masking-and-reveal">Reveal rules</DocsLink>} animate={false}>
            <p className="mb-3 text-xs text-ink-3">Encrypted at rest (AES-256-GCM). Never sent to a model, not even the last four digits. A reveal needs an entitled role, the step that needs the field and a purpose; all three are logged.</p>
            <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-2 text-sm">
              {profile.sensitive.map((s) => (
                <SensitiveRow key={s.field} field={s.field} s={s} onReveal={s.can_reveal ? reveal(s.field) : undefined} />
              ))}
            </dl>
          </Card>
          {profile.leave_balances && (
            <Card eyebrow="Ledger" title="Leave balances" animate={false}>
              <div className="flex flex-wrap gap-2">{Object.entries(profile.leave_balances).map(([t, n]) => <Badge key={t} tone="primary">{t}: {n} days</Badge>)}</div>
            </Card>
          )}
          {profile.assets && profile.assets.length > 0 && (
            <Card eyebrow="IT and admin" title="Assets" animate={false}>
              <ul className="space-y-1 text-sm">{profile.assets.map((a) => <li key={a.asset_id} className="flex justify-between gap-3"><span>{a.kind} {a.model ? `· ${a.model}` : ""}</span><span className="num text-ink-3">{a.status} · {fmtDate(a.allocated_at)}</span></li>)}</ul>
            </Card>
          )}
          <Card eyebrow="Visibility" title="Who can see this record now" animate={false}>
            <div className="flex flex-wrap gap-1.5">{(profile.lifecycle.visible_to ?? []).map((v) => <Badge key={v}>{v}</Badge>)}</div>
            {profile.lifecycle.fields_hidden && profile.lifecycle.fields_hidden.length > 0 && <p className="mt-2 text-xs text-ink-3">Hidden in this state: {profile.lifecycle.fields_hidden.join(", ")}</p>}
          </Card>
          <Card eyebrow="Hash-chained" title="Recent audit on this record" animate={false}>
            {audit.length === 0 ? <p className="text-sm text-ink-3">Nothing recorded yet, or not visible to you.</p> : (
              <Timeline events={audit.map((a) => ({ id: String(a.seq), at: fmtDateTime(a.ts), title: a.action, actor: `${a.actor_type} ${a.actor_id}`, state: a.decision ? a.decision.toLowerCase() : undefined, security: a.security }))} />
            )}
          </Card>
        </div>
      )}
    </Drawer>
  );
}

function SensitiveRow({ field, s, onReveal }: { field: string; s: PersonProfile["sensitive"][number]; onReveal?: (purpose: string, step: string) => Promise<string> }) {
  return (
    <>
      <dt className="text-ink-3">{P3_LABELS[field] ?? field}</dt>
      <dd className="flex flex-wrap items-center gap-3">
        {!s.present ? <span className="text-xs text-ink-3">not on record</span> : <MaskedValue label={P3_LABELS[field] ?? field} last4={s.last4} hidden={s.shown === "hidden"} onReveal={onReveal} steps={s.reveal_steps} />}
        <span className="text-[11px] text-ink-3">{s.reveal_roles.length ? `reveal: ${s.reveal_roles.join(", ")} at ${s.reveal_steps.join(", ")}` : "never revealed on screen"}</span>
      </dd>
    </>
  );
}
