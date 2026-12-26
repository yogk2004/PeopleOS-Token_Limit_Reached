import { motion } from "motion/react";
import { useState } from "react";
import { PageHeader } from "../components/AppShell";
import { ApprovalCard } from "../components/ApprovalCard";
import { Badge, StateBadge, type Tone } from "../components/Badge";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { ConfidenceMeter } from "../components/Confidence";
import { DataTable } from "../components/DataTable";
import { Dialog, Drawer } from "../components/Dialog";
import { EmptyState } from "../components/EmptyState";
import { Input, Select, Textarea } from "../components/Field";
import { MaskedValue } from "../components/Masked";
import { StatTile } from "../components/StatTile";
import { Tabs } from "../components/Tabs";
import { Timeline } from "../components/Timeline";
import { useToast } from "../components/Toast";
import type { Task } from "../lib/api";
import { stagger } from "../lib/motion";

const SWATCHES: Array<{ name: string; var: string; note: string }> = [
  { name: "primary", var: "--color-primary", note: "lagoon: actions, links, active nav" },
  { name: "primary-soft", var: "--color-primary-soft", note: "selected rows, soft badges" },
  { name: "accent", var: "--color-accent", note: "saffron: step-up, highlights, never for errors" },
  { name: "bg", var: "--color-bg", note: "page" },
  { name: "surface", var: "--color-surface", note: "cards" },
  { name: "surface-2", var: "--color-surface-2", note: "wells, hover" },
  { name: "line", var: "--color-line", note: "hairlines" },
  { name: "ink", var: "--color-ink", note: "text" },
  { name: "ink-2", var: "--color-ink-2", note: "secondary text" },
  { name: "ink-3", var: "--color-ink-3", note: "labels" },
  { name: "ok", var: "--color-ok-500", note: "allowed, done" },
  { name: "warn", var: "--color-warn-500", note: "needs a human" },
  { name: "danger", var: "--color-danger-500", note: "denied, failed, security" },
  { name: "info", var: "--color-info-500", note: "running, waiting" },
];

const TONES: Tone[] = ["neutral", "primary", "accent", "ok", "warn", "danger", "info"];

const SAMPLE_TASK: Task = {
  task_id: "task_demo000001",
  run_id: "run_demo",
  step_run_id: 7,
  kind: "approval",
  decision_id: "resignation_acceptance",
  action: "exit.accept_resignation",
  status: "open",
  reason_code: "reserved",
  assignee_user_id: "u_kavya",
  assignee_name: "Kavya Iyer (Head of HR)",
  chain: [{ user_id: "u_kavya", name: "Kavya Iyer", role: "hr_head" }],
  chain_position: 0,
  mode: "sequential",
  approvals_needed: 1,
  approvals_done: 0,
  subject_type: "employee",
  subject_id: "EMP-1042",
  subject_user_id: "u_1042",
  requester_user_id: "agent_exit_planner",
  context: { title: "Accept resignation and confirm release date", step_up_required: true },
  suggested_action: { release_date: "2027-02-14", notice_days: 60, note: "Agent proposal only. A named human decides." },
  sla_due: new Date(Date.now() + 86400e3).toISOString(),
  created_at: new Date().toISOString(),
};

const SAMPLE_ROWS = [
  { id: "wf-1", name: "onboarding.v1", subject: "EMP-1101", state: "human", cost: "0.84", touches: 1 },
  { id: "wf-2", name: "exit.v1", subject: "EMP-1042", state: "waiting", cost: "1.12", touches: 2 },
  { id: "wf-3", name: "leave.v1", subject: "EMP-1310", state: "done", cost: "0.03", touches: 0 },
  { id: "wf-4", name: "helpdesk.v1", subject: "EMP-1207", state: "failed", cost: "0.00", touches: 0 },
];

export function DesignSystemPage() {
  const toast = useToast();
  const [tab, setTab] = useState("one");
  const [dialog, setDialog] = useState(false);
  const [drawer, setDrawer] = useState(false);
  const [confidence, setConfidence] = useState(0.82);

  return (
    <>
      <PageHeader eyebrow="Design system" title="One palette, three typefaces, one easing" lead="Everything on this page is the shared component set. Packs and screens compose these; they do not restyle them." />

      <motion.div variants={stagger(0.06)} initial="hidden" animate="show" className="flex flex-col gap-6">
        <Card title="Typography" eyebrow="Fraunces · Manrope · JetBrains Mono">
          <div className="grid gap-6 md:grid-cols-3">
            <div>
              <div className="eyebrow mb-2">Display: Fraunces Variable</div>
              <h1 className="text-4xl">Humans decide.</h1>
              <h2 className="mt-2">Agents execute.</h2>
              <h3 className="mt-2">Policies watch every step.</h3>
            </div>
            <div>
              <div className="eyebrow mb-2">Text: Manrope Variable</div>
              <p>Body copy stays in Manrope at 16px with a 1.5 line height. Secondary text uses the ink-2 colour; labels use ink-3.</p>
              <p className="mt-2 text-sm text-ink-2">Small text at 14px for tables and metadata.</p>
              <p className="mt-2 text-xs text-ink-3">Captions and eyebrows at 12px, uppercase with wide tracking.</p>
            </div>
            <div>
              <div className="eyebrow mb-2">Data: JetBrains Mono Variable</div>
              <p className="num text-3xl">₹ 1,795.00</p>
              <p className="num mt-2 text-sm">EMP-1042 · run 01J8…ZQ · 0.0286 INR</p>
              <p className="mt-2 text-xs text-ink-3">Tabular numerals so columns line up; used for ids, money, times and tokens.</p>
            </div>
          </div>
        </Card>

        <Card title="Palette" eyebrow="CSS variables; flips with the theme toggle">
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:grid-cols-7">
            {SWATCHES.map((s) => (
              <div key={s.name} className="flex flex-col gap-1.5">
                <div className="h-14 rounded-md border border-line" style={{ background: `var(${s.var})` }} />
                <div className="text-xs font-semibold">{s.name}</div>
                <div className="text-[11px] leading-snug text-ink-3">{s.note}</div>
              </div>
            ))}
          </div>
        </Card>

        <div className="grid gap-6 lg:grid-cols-2">
          <Card title="Buttons" eyebrow="five variants · three sizes · loading">
            <div className="flex flex-wrap items-center gap-2">
              <Button>Primary</Button>
              <Button variant="secondary">Secondary</Button>
              <Button variant="ghost">Ghost</Button>
              <Button variant="accent">Step-up</Button>
              <Button variant="danger">Danger</Button>
              <Button loading>Saving</Button>
              <Button disabled>Disabled</Button>
            </div>
            <div className="mt-3 flex flex-wrap items-center gap-2">
              <Button size="sm" variant="secondary">Small</Button>
              <Button size="md" variant="secondary">Medium</Button>
              <Button size="lg" variant="secondary">Large</Button>
              <Button variant="secondary" onClick={() => toast.ok("Saved", "A toast slides in from the right and leaves after five seconds.")}>Show toast</Button>
              <Button variant="secondary" onClick={() => toast.error("Denied by policy", "The decision point returned DENY for this action.")}>Error toast</Button>
            </div>
          </Card>

          <Card title="Badges and states" eyebrow="one vocabulary for workflow, task and PDP states">
            <div className="flex flex-wrap gap-2">{TONES.map((t) => <Badge key={t} tone={t}>{t}</Badge>)}</div>
            <div className="mt-3 flex flex-wrap gap-2">
              {["queued", "running", "waiting", "human", "done", "failed", "ALLOW", "REQUIRE_HUMAN", "DENY"].map((s) => <StateBadge key={s} state={s} />)}
            </div>
          </Card>
        </div>

        <Card title="Measurement tiles" eyebrow="measured vs input is always labelled">
          <motion.div variants={stagger()} initial="hidden" animate="show" className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <StatTile label="INR per onboarding" value="0.84" unit="INR" delta={{ value: "−12% vs last run", good: true }} hint="200 synthetic runs" />
            <StatTile label="No-human automation" value="73" unit="%" hint="11 of 15 steps" />
            <StatTile label="Model latency p95" value="1,031" unit="ms" hint="qwen2.5:1.5b local" />
            <StatTile label="Monthly projection" value="4,120" unit="INR" measured={false} hint="at 1,795 members" />
          </motion.div>
        </Card>

        <div className="grid gap-6 lg:grid-cols-2">
          <Card title="Form fields" eyebrow="label · hint · error · required">
            <div className="flex flex-col gap-4">
              <Input label="Work email" placeholder="name@tbo.example" hint="Used for sign-in and notifications." required />
              <Select label="Reason code" options={[{ value: "r1", label: "Reserved: resignation" }, { value: "r2", label: "Review: low confidence" }]} />
              <Input label="Release date" type="date" error="Must be after the notice period ends." />
              <Textarea label="Reason" placeholder="Recorded in the audit chain." />
            </div>
          </Card>

          <Card title="Confidence, masking, tabs" eyebrow="gates and privacy made visible">
            <ConfidenceMeter value={confidence} threshold={0.85} calibrated />
            <input className="mt-2 w-full" type="range" min={0} max={100} value={Math.round(confidence * 100)} onChange={(e) => setConfidence(Number(e.target.value) / 100)} aria-label="Confidence demo slider" />
            <dl className="mt-4 grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 text-sm">
              <dt className="text-ink-3">PAN</dt>
              <dd><MaskedValue label="PAN" last4="4F" onReveal={async (p) => { toast.ok("Reveal logged", `Purpose: ${p}`); return "DEMO-MASKED-VALUE"; }} /></dd>
              <dt className="text-ink-3">Bank account</dt>
              <dd><MaskedValue label="bank account" last4="8812" /></dd>
              <dt className="text-ink-3">Aadhaar</dt>
              <dd><MaskedValue label="Aadhaar" /></dd>
            </dl>
            <Tabs className="mt-5" value={tab} onChange={setTab} items={[{ id: "one", label: "Steps", count: 15 }, { id: "two", label: "Audit", count: 42 }, { id: "three", label: "Model calls", count: 6 }]} />
            <p className="mt-3 text-sm text-ink-2">Selected tab: <span className="num">{tab}</span></p>
          </Card>
        </div>

        <Card title="Data table" eyebrow="dense rows · keyboard reachable · empty and loading states" padded={false}>
          <DataTable
            rows={SAMPLE_ROWS}
            rowKey={(r) => r.id}
            onRowClick={(r) => toast.push({ tone: "info", title: `Open ${r.name}`, body: `Subject ${r.subject}` })}
            columns={[
              { key: "name", header: "Workflow", render: (r) => <span className="font-semibold">{r.name}</span> },
              { key: "subject", header: "Subject", mono: true, render: (r) => r.subject },
              { key: "state", header: "State", render: (r) => <StateBadge state={r.state} /> },
              { key: "touches", header: "Human touches", align: "right", mono: true, render: (r) => r.touches },
              { key: "cost", header: "INR", align: "right", mono: true, render: (r) => r.cost },
            ]}
          />
        </Card>

        <div className="grid gap-6 lg:grid-cols-2">
          <Card title="Timeline" eyebrow="audit and step history; red dots mark security events">
            <Timeline events={[
              { id: "1", at: new Date(Date.now() - 3600e3).toISOString(), title: "Workflow started", actor: "system", state: "done" },
              { id: "2", at: new Date(Date.now() - 3000e3).toISOString(), title: "Agent planned 15 steps", actor: "agent:onboarding_planner", state: "done", detail: "Confidence 0.91 (calibrated), tier T1, qwen2.5:1.5b" },
              { id: "3", at: new Date(Date.now() - 2400e3).toISOString(), title: "PDP: REQUIRE_HUMAN for offer letter", actor: "pdp", state: "REQUIRE_HUMAN", detail: "Reserved decision: final offer. Routed to the hiring manager's manager." },
              { id: "4", at: new Date(Date.now() - 1200e3).toISOString(), title: "Agent token tried reserved:execute", actor: "agent:rogue_test", state: "DENY", security: true, detail: "Blocked at layer 2 (token scope) and layer 3 (DB trigger)." },
            ]} />
          </Card>
          <Card title="Overlays and empty state" eyebrow="dialog · drawer · empty">
            <div className="flex flex-wrap gap-2">
              <Button variant="secondary" onClick={() => setDialog(true)}>Open dialog</Button>
              <Button variant="secondary" onClick={() => setDrawer(true)}>Open drawer</Button>
            </div>
            <div className="mt-4 rounded-md border border-dashed border-line">
              <EmptyState title="No escalations" body="When an agent is unsure, the task lands here with the model's reasoning and a confidence reading." action={<Button size="sm" variant="secondary">Learn how routing works</Button>} />
            </div>
          </Card>
        </div>

        <Card title="Approval card" eyebrow="a reserved decision as the approver sees it (demo data; nothing is submitted)">
          <ApprovalCard task={SAMPLE_TASK} requiresStepUp onDecide={async (d) => { toast.push({ tone: d.decision === "approved" ? "ok" : "warn", title: `Demo only: ${d.decision}`, body: d.reason }); }} />
        </Card>
      </motion.div>

      <Dialog open={dialog} onClose={() => setDialog(false)} title="Switch to rules-only mode?" description="Agents keep running on deterministic rules. Any step that needs a model waits for a human instead." footer={<><Button variant="secondary" onClick={() => setDialog(false)}>Cancel</Button><Button variant="danger" onClick={() => { setDialog(false); toast.ok("Demo only", "No setting was changed."); }}>Switch</Button></>}>
        <p className="text-sm text-ink-2">This is a kill switch for model use, not for the platform. Writes still pass the policy decision point.</p>
      </Dialog>
      <Drawer open={drawer} onClose={() => setDrawer(false)} title="What did the model see?" description="The egress filter's record of one call" footer={<Button variant="secondary" onClick={() => setDrawer(false)}>Close</Button>}>
        <pre className="overflow-x-auto rounded-md bg-surface-2 p-3 text-xs">{JSON.stringify({ model: "qwen2.5-1.5b-local", fields_sent: ["event", "inputs.role", "inputs.start_date"], fields_dropped: ["inputs.pan:value:PAN", "inputs.phone"], masked_entities: ["EMAIL", "PHONE_IN"], tokens: { "EMP_7a1c2e": "subject.emp_id" } }, null, 2)}</pre>
      </Drawer>
    </>
  );
}
