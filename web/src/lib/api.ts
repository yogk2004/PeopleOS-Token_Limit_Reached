/** Typed fetch wrapper for the PeopleOS API: bearer token, friendly errors, the DB-down shield. */

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    public detail: unknown = undefined,
  ) {
    super(message);
  }
  get isAuth(): boolean {
    return this.status === 401;
  }
  get isForbidden(): boolean {
    return this.status === 403;
  }
  get isDatabaseDown(): boolean {
    return this.status === 503;
  }
}

const TOKEN_KEY = "peopleos.token";

export const tokenStore = {
  get: (): string | null => sessionStorage.getItem(TOKEN_KEY),
  set: (t: string): void => sessionStorage.setItem(TOKEN_KEY, t),
  clear: (): void => sessionStorage.removeItem(TOKEN_KEY),
};

export interface RequestOptions {
  method?: "GET" | "POST" | "PUT" | "DELETE";
  body?: unknown;
  query?: Record<string, string | number | boolean | undefined | null>;
  signal?: AbortSignal;
}

function buildUrl(path: string, query?: RequestOptions["query"]): string {
  const url = new URL(path.startsWith("/") ? path : `/api/${path}`, window.location.origin);
  if (query) {
    for (const [k, v] of Object.entries(query)) {
      if (v !== undefined && v !== null && v !== "") url.searchParams.set(k, String(v));
    }
  }
  return url.pathname + url.search;
}

export async function api<T>(path: string, opts: RequestOptions = {}): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  const token = tokenStore.get();
  if (token) headers.Authorization = `Bearer ${token}`;
  if (opts.body !== undefined) headers["Content-Type"] = "application/json";
  let res: Response;
  try {
    res = await fetch(buildUrl(path, opts.query), {
      method: opts.method ?? (opts.body !== undefined ? "POST" : "GET"),
      headers,
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
      signal: opts.signal,
    });
  } catch (err) {
    throw new ApiError(0, "The API is not reachable. Start it with `peopleos run api`.", err);
  }
  if (res.status === 204) return undefined as T;
  const text = await res.text();
  let data: unknown = text;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    /* non-JSON body: keep the text */
  }
  if (!res.ok) {
    const detail = (data as { detail?: unknown; fix?: string } | null) ?? null;
    let message = typeof detail?.detail === "string" ? detail.detail : res.statusText;
    if (res.status === 503) {
      message = "The database is not running. Run `docker compose up -d db` and try again.";
    }
    if (res.status === 401) tokenStore.clear();
    throw new ApiError(res.status, message, data);
  }
  return data as T;
}

/* ---- shapes shared by the pages (kept small; pages define their own extensions) ---- */
export interface Me {
  user_id: string;
  kind: "human" | "agent" | "system";
  name: string;
  roles: string[];
  emp_id?: string | null;
  org_unit?: string | null;
}

export interface LoginResponse {
  token: string;
  principal: Me;
}

export interface HealthResponse {
  ok: boolean;
  db: boolean;
  packs: string[];
  workflows: string[];
  rules: string[];
  reserved_version: number;
  hardware_profile?: string | null;
}

export interface Task {
  task_id: string;
  run_id: string | null;
  step_run_id: number | null;
  kind: "approval" | "review" | "exception" | "conflict" | "outage" | "security" | "dsar" | "budget" | string;
  decision_id: string | null; // reserved-registry id when this is a reserved decision
  action: string | null;
  status: "open" | "approved" | "rejected" | "escalated" | "cancelled" | "resolved" | string;
  reason_code: string | null;
  assignee_user_id: string | null;
  assignee_name: string | null;
  chain: Array<{ user_id: string; name?: string; role?: string }>;
  chain_position: number;
  mode: "sequential" | "parallel" | string;
  approvals_needed: number;
  approvals_done: number;
  subject_type: string | null;
  subject_id: string | null;
  subject_user_id: string | null;
  requester_user_id: string | null;
  context: Record<string, unknown> & { title?: string; step_up_required?: boolean; sla?: Record<string, string> };
  suggested_action: Record<string, unknown> | null;
  sla_due: string | null;
  decided_by_user_id?: string | null;
  decided_at?: string | null;
  decision?: string | null;
  reason?: string | null;
  step_up_verified?: boolean;
  created_at: string;
  updated_at?: string;
}

/** Human-readable title: the context bundle's title, else the action, else the kind. */
export function taskTitle(t: Task): string {
  return t.context?.title ?? t.action ?? t.kind;
}

export function taskIsReserved(t: Task): boolean {
  return Boolean(t.decision_id) || t.reason_code === "reserved";
}

export function taskNeedsStepUp(t: Task): boolean {
  return Boolean(t.context?.step_up_required);
}

/* ---- runs ---- */
export interface RunRow {
  run_id: string;
  workflow_id: string;
  workflow_version: string;
  pack: string;
  subject_type: string | null;
  subject_id: string | null;
  state: "running" | "waiting" | "paused" | "completed" | "failed" | "cancelled" | string;
  cost_inr: number;
  tag: string | null;
  started_at: string;
  ended_at: string | null;
  error: string | null;
  principal: Record<string, unknown>;
  context: Record<string, unknown>;
  /** named person (with role) a live run waits on; null once it has ended */
  waiting_on?: string | null;
}

export interface StepRow {
  step_run_id: number;
  step_id: string;
  step_type: string;
  state: string;
  attempt: number;
  tier: string | null;
  model: string | null;
  provider: string | null;
  confidence: number | null;
  error: string | null;
  cost_inr: number;
  human_touch: boolean;
  human_touch_kind: string | null;
  started_at: string | null;
  ended_at: string | null;
  wait_event: string | null;
  wait_until: string | null;
  pdp_decision: { decision?: string; reason_code?: string; reason?: string } | null;
  output: Record<string, unknown> | null;
}

export interface AuditRow {
  seq: number;
  ts: string;
  actor_type: string;
  actor_id: string;
  action: string;
  decision: string;
  output_summary: Record<string, unknown> | null;
  security: boolean;
}

export interface RunDetail {
  run: RunRow;
  steps: StepRow[];
  open_tasks: Array<Task & { waiting?: WaitingInfo }>;
  /** who the run waits on now: a named person with their role, a timer, or the system */
  waiting?: WaitingInfo;
  human_touch: boolean;
  back_office_touch: boolean;
  audit: AuditRow[];
}

/* ---- who a request waits on (shared by Inbox, Leave, Runs and the run detail) ---- */
export interface WaitingPerson {
  name: string;
  role: string;
  /** plain role: manager, HR business partner, Head of HR, standing in for the manager ... */
  label: string;
  user_id: string;
  /** 1-based place in the chain */
  position: number;
  status: "approved" | "declined" | "current" | "next" | "escalated" | string;
  /** "Meera Rao (manager)" */
  text: string;
}
export interface WaitingInfo {
  kind: "human" | "wait" | "system" | "paused" | "none" | "confidential" | string;
  text: string;
  people: WaitingPerson[];
  chain: WaitingPerson[];
  position: number;
  total: number;
  mode: string;
  step_id: string | null;
  step_title: string | null;
  next_text: string;
  due: string | null;
  timeout_text: string;
  task_id: string | null;
  run_id: string | null;
}

/* ---- inbox ---- */
export type InboxFolder = "inbox" | "completed" | "deleted";
export interface InboxMessage { id: number; title: string; body: string; link: string | null; created_at: string; read_at: string | null }
export interface InboxItem {
  key: string;
  kind: "task" | "request" | "notification";
  id: string;
  title: string;
  summary: string;
  state: string;
  folder: InboxFolder;
  unread: boolean;
  live: boolean;
  read_at: string | null;
  deleted_at: string | null;
  changed_at: string;
  created_at: string;
  run_id: string | null;
  task_id: string | null;
  workflow_id: string | null;
  subject_type: string | null;
  subject_id: string | null;
  subject_name: string | null;
  asked_by: { user_id: string; name: string } | null;
  waiting_on: string;
  waiting?: WaitingInfo | null;
  needs_my_decision: boolean;
  reserved: boolean;
  step_up: boolean;
  confidential: boolean;
  messages: InboxMessage[];
  can_delete: boolean;
  delete_blocked_reason: string | null;
  link: string;
  run_link: string | null;
}
export interface InboxSummary { unread: number; open_tasks: number; inbox: number; completed: number; deleted: number }
export interface InboxDetailData {
  item: InboxItem;
  task: (Task & { approvals: Array<{ approval_id: number; approver_user_id: string; decision: string; reason: string; step_up_verified: boolean; channel: string; decided_at: string | null }> }) | null;
  run: { run: RunRow; steps: StepRow[]; open_tasks: Array<Task & { waiting: WaitingInfo }>; audit: AuditRow[]; title: string } | null;
  chain: WaitingPerson[];
  waiting: WaitingInfo | null;
  confidential_note?: string;
  can_decide: boolean;
  requires_step_up: boolean;
  can_delete: boolean;
  delete_blocked_reason: string | null;
  delete_note: string;
  links: { inbox: string; run: string | null };
}
/** The wording of the delete confirmation; the API carries the same sentence. */
export const INBOX_DELETE_NOTE = "This removes it from your inbox only. The action itself and its audit record are kept permanently in the database.";

const WORKFLOW_TITLES: Record<string, string> = {
  "onboarding.v1": "Onboarding",
  "exit.v1": "Resignation and exit",
  "exit.interview.v1": "Exit interview",
  "leave.v1": "Leave request",
  "helpdesk.v1": "Helpdesk question",
  "helpdesk.complaint.v1": "Complaint routing",
};

export function workflowTitle(id: string): string {
  return WORKFLOW_TITLES[id] ?? id;
}

/* ---- chat ---- */
export interface ChatAction { id: string; label: string; value: string; style: string; url: string | null }
export interface ChatReply {
  text: string;
  kind: string;
  title: string;
  facts: Array<[string, string]>;
  citations: string[];
  actions: ChatAction[];
  footnote: string;
  link: string | null;
}
export interface ChatPending { type?: string; token?: string; consumed?: boolean; expired?: boolean }
export interface ChatMessage {
  /** always "chat": tasks and notifications live in the Inbox, not in the conversation */
  source: "chat";
  id: number;
  conversation_id?: number | null;
  direction: "in" | "out";
  text: string;
  payload: (Partial<ChatReply> & { kind?: string; intent?: string; intent_source?: string; link?: string | null; title?: string; pending?: ChatPending | null }) | null;
  channel: string;
  created_at: string;
}
/** One visit to Chat (web) or one stretch of messages on Slack/Teams; closed ones are the History. */
export interface Conversation {
  id: number;
  channel: string;
  title: string | null;
  started_at: string;
  last_message_at: string;
  ended_at: string | null;
  status: "active" | "closed";
  message_count?: number;
}
export interface ChannelLink { channel: string; external_id: string; display: string | null; verified_by: string; linked_at: string }

/* ---- formatting ---- */
export const fmtDateTime = (iso: string | null | undefined): string => (iso ? new Date(iso).toLocaleString() : "–");
export const fmtDate = (iso: string | null | undefined): string => (iso ? new Date(iso).toLocaleDateString(undefined, { day: "2-digit", month: "short", year: "numeric" }) : "–");
export const fmtInr = (n: number | null | undefined): string => (n === null || n === undefined ? "–" : `₹${Number(n).toFixed(4)}`);
export const todayIso = (): string => new Date().toISOString().slice(0, 10);
export const plusDaysIso = (days: number): string => new Date(Date.now() + days * 86_400_000).toISOString().slice(0, 10);

// ---- people and governance (Phase 6) -------------------------------------------------------
export interface PersonRow {
  emp_id: string; person_id: string; first_name: string; last_name: string; name_token: string; email: string; city: string | null;
  title: string | null; level_key: string | null; band_key: string | null; job_family: string | null; org_unit_id: string | null; org_unit: string | null;
  manager_emp_id: string | null; manager_name: string | null; status: string; join_date: string | null; employment_type: string;
}
export interface PeopleList { rows: PersonRow[]; limited_to: number; truncated: boolean; bulk_alert: boolean; scope: "all" | "own_and_reports" }
export interface SensitiveField { field: string; present: boolean; shown: "hidden" | "masked"; last4: string | null; reveal_roles: string[]; reveal_steps: string[]; can_reveal: boolean }
export interface PersonProfile extends PersonRow {
  sensitive: SensitiveField[];
  access: { rule: string; p3: "last4" | "masked" | "hidden"; roles: string[] };
  leave_balances?: Record<string, number>;
  assets?: Array<{ asset_id: string; kind: string; model: string | null; status: string; allocated_at: string | null }>;
  lifecycle: { visible_to?: string[]; fields_hidden?: string[]; note?: string; self?: string };
}
export const P3_LABELS: Record<string, string> = {
  "person.phone": "Phone", "person.aadhaar": "Aadhaar", "person.pan": "PAN", "person.bank_account": "Bank account",
  "person.uan": "UAN (PF)", "person.address": "Address", "person.dob": "Date of birth", "employment.monthly_gross_inr": "Monthly gross salary",
};
export interface LifecycleState { state: string; title: string; what_happens: string; agents_do: string; humans_decide: string; packs: string[]; visible_to: string[]; fields_hidden: string[]; note: string; count: number | null }
export interface RoleSpec { description: string; inherits: string[]; scopes: Record<string, boolean>; actions: string[]; never: string[]; data: Record<string, string[]> }
export interface ReservedEntry { id: string; title: string; actions: string[]; floor: boolean; chain: string[]; mode: string; by_policy_owner: boolean; evidence_required: string[]; sla: Record<string, unknown>; step_up_auth: boolean; model_blind: boolean }
export interface Governance {
  data_classes: Record<string, { name: string; examples: string[]; to_model: string }>;
  fields: Record<string, { class: string; encrypted?: boolean; last4?: boolean; model_blind?: boolean; untrusted?: boolean; purpose?: string }>;
  roles: Record<string, RoleSpec>;
  reveal_rules: Record<string, { roles: string[]; at_steps: string[] }>;
  bulk_read: { default_row_limit: number; alert_threshold_rows_per_minute: number };
  lifecycle: LifecycleState[];
  reserved: { version: number; entries: ReservedEntry[] };
  you: { roles: string[]; scopes: Record<string, boolean>; actions: string[]; never: string[] };
  policy_versions: string[];
}
export const STATUS_TONE: Record<string, "neutral" | "primary" | "accent" | "ok" | "warn" | "danger" | "info"> = {
  candidate: "neutral", offered: "info", preboarding: "accent", active: "ok", on_notice: "warn", exited: "neutral", archived: "neutral",
};

// ---- measurement dashboard ------------------------------------------------------------------
export interface Stats { n: number; median: number; mean: number; p95: number; max: number; total: number }
export interface FamilyMetrics {
  runs: number;
  by_state?: Record<string, number>;
  completed?: number;
  cost_inr?: Stats;
  list_cost_inr_total?: number;
  cost_by_tier?: Record<string, number | { calls?: number; cost_inr?: number; list_cost_inr?: number }>;
  cost_by_hardware_profile?: Record<string, number>;
  models?: Array<{ provider?: string; model: string; calls: number; cost_inr: number }>;
  model_calls?: number;
  model_payloads_logged?: number;
  model_calls_failed?: number;
  model_retries?: number;
  model_escalations?: number;
  model_escalation_rate?: number | null;
  model_escalation_cost_inr?: number;
  tokens?: { in: number; out: number };
  automation?: { no_back_office_touch: number | null; no_human_touch: number | null; completed: number };
  escalation?: { runs_with_exception_or_outage: number; rate: number | null; runs_with_reserved_decision: number; reserved_rate: number | null; steps_retried: number };
  cycle_time?: { machine_seconds: Stats; simulated_seconds: Stats };
  semantic_cache_hits?: number;
}
export interface ProjectionLine { family: string; monthly_volume: number; measured_mean_inr: number; list_mean_inr: number; measured_monthly_inr: number; list_monthly_inr: number; runs_measured: number }
export interface Projection {
  members: number;
  lines: ProjectionLine[];
  fixed_inr_per_month: Record<string, number>;
  variable_measured_inr_per_month: number;
  variable_list_price_inr_per_month: number;
  total_measured_inr_per_month: number;
  total_list_price_inr_per_month: number;
  note: string;
}
export interface Modelled {
  reference_model: string | null;
  inr_per_model_call?: number;
  per_run_inr?: Record<string, number>;
  assumptions?: { tokens_per_model_call: { in: number; out: number }; model_calls_per_run: Record<string, number>; fx_inr_per_usd: number };
  note?: string;
}
export interface BenchmarkSummary {
  tag: string;
  scripted: boolean | null;
  fault_rate: number | null;
  hardware_profile: string | null;
  sizes: Record<string, number> | null;
  faults_injected: Record<string, number> | null;
  families: Record<string, FamilyMetrics>;
  projection: Projection | null;
  modelled: Modelled | null;
  started_at: string | null;
}
export interface DashboardSummary {
  window_days: number;
  families: Record<string, FamilyMetrics>;
  cost: {
    total_inr: number; list_total_inr: number; credits_used_usd: number; llm_calls: number; embedding_calls: number; tokens_in: number; tokens_out: number;
    by_tier: Array<{ tier: string; calls: number; cost_inr: number; list_cost_inr: number }>;
    by_model: Array<{ provider: string; model: string; hosting_region: string; calls: number; cost_inr: number; avg_latency_ms: number }>;
    by_hardware_profile: Array<{ hardware_profile: string; calls: number; cost_inr: number }>;
    daily: Array<{ day: string; runs: number; completed: number; cost_inr: number }>;
    escalations: EscalationStats;
  };
  governance: {
    reserved_tasks_open: number; reserved_decided: number; approvals_with_step_up: number; approvals_total: number; pdp_decisions: number; pdp_denies: number; agent_denies: number;
    security_events: number; security_events_unhandled: number; bulk_read_alerts: number;
    kill_switch: { read_ok: boolean; paused: Array<{ scope: string; target: string; reason: string }> };
    reserved_registry_version: number; auto_approvals: number;
  };
  compliance: {
    reveals_logged: number; reads_logged: number; consents: number; dsar_requests: { n: number; open: number }; complaints_routed: number; model_payloads_logged: number;
    encryption_key: { key_id?: string; created_at?: string }; retention_last_job: { entity?: string; action?: string; ran_at?: string; rows_affected?: number };
  };
  safe_failure: { runs_failed: number; runs_paused: number; steps_retried: number; outage_tasks: number; exception_tasks: number; budget_tasks: number; model_calls_failed: number; model_retries: number };
  benchmark_latest: BenchmarkSummary | null;
  projection: Projection;
  modelled: Modelled;
  projection_inputs: Record<string, unknown>;
  hardware_profile: string;
  measured: boolean;
}
export interface BenchmarkRow {
  tag: string; started_at: string; ended_at: string | null; hardware_profile: string | null; scripted: boolean | null; fault_rate: number | null;
  sizes: Record<string, number> | null; git_sha: string | null; projection: Projection | null; faults_injected: Record<string, number> | null;
}
export const FAMILY_LABEL: Record<string, string> = { onboarding: "Onboarding", exit: "Exit", leave: "Leave", helpdesk: "Helpdesk" };

// ---- policy editor ---------------------------------------------------------------------------
export interface PolicyRule {
  rule_id: string; version: string; owner: string; needs_legal_confirmation: boolean; description: string; citation: string;
  domain: string; path: string | null; inputs: Record<string, string>; outputs: string[]; tests: number;
  active_version_id: number | null; pending_versions: number;
}
export interface PolicyYou { user_id: string; can_propose: boolean; can_approve: boolean }
export interface PolicyVersion {
  id: number; rule_id: string; semver: string; yaml: string; source: string | null; owner: string | null;
  effective_from: string | null; effective_to: string | null; status: "proposed" | "tested" | "approved" | "active" | "retired" | "rejected";
  tests_passed: boolean | null; tests_report: Array<{ rule: string; test: string; ok: boolean; failures: string[] }> | null;
  shadow_report: ShadowReport | null; needs_legal_confirmation: boolean; proposed_by: string | null; approved_by: string | null;
  activated_by: string | null; approved_at: string | null; activated_at: string | null; created_at: string; note: string | null; diff: string | null;
  step_up_verified: boolean;
}
export interface ShadowReport { replayed: number; same: number; changed: number; errors: number; first_error: string; samples: Array<{ at: string; inputs: Record<string, unknown>; changes: Record<string, { before: unknown; after: unknown }> }>; note: string }
export interface PolicyDetail extends PolicyRule {
  yaml: string; versions: PolicyVersion[]; evaluations: number; last_evaluated: string | null;
  override: { version_id: number; semver: string; activated_at: string | null; effective_from: string | null } | null; you: PolicyYou;
}
export interface CheckReport {
  rule_id: string; ok: boolean; problems: string[]; diff: string[]; tests: Array<{ rule: string; test: string; ok: boolean; failures: string[] }>;
  tests_passed: boolean; shadow: ShadowReport | null; summary: Record<string, unknown>;
}
export interface PolicyReference {
  functions: Array<{ name: string; signature: string; description: string; example: string }>;
  types: Array<{ type: string; meaning: string }>; operators: string[]; forbidden: string[];
  document: { required: string[]; optional: string[]; flag_kinds: string[]; statuses: string[] };
  test_format: Record<string, string>; lifecycle: string[];
}
export interface HelpReply {
  answer: string; citations: Array<{ id: string; heading: string; section: string; text: string }>; suggested_yaml: string;
  drafts_only: boolean; model: string; tier: string; cost_inr: number; note: string;
  passages: Array<{ id: string; heading: string; section: string; text: string; score: number }>;
}
export const VERSION_TONE: Record<PolicyVersion["status"], "neutral" | "primary" | "accent" | "ok" | "warn" | "danger" | "info"> = {
  proposed: "warn", tested: "info", approved: "primary", active: "ok", retired: "neutral", rejected: "danger",
};

// ---- hiring pack -----------------------------------------------------------------------------
export interface HiringCriterion { key: string; label: string; weight: number; type: string; [k: string]: unknown }
export interface Requisition {
  req_id: string; title: string; level_key: string | null; status: string; criteria: HiringCriterion[];
  hiring_manager: { emp_id: string | null; name: string }; recruiter: { emp_id: string | null; name: string };
  counts: { applicants: number; ranked: number; shortlisted: number; rejected: number; awaiting: number };
}
export interface RankedCriterion {
  key: string; label: string; weight: number; points: number; reason?: string; evidence_span: string;
  matched_required?: string[]; missing_required?: string[]; matched_nice?: string[];
}
export interface RankingOverride { rank: number; reason: string; by: string; at: string; previous_rank: number | null; computed_rank: number | null }
export interface Ranking {
  cand_token: string; rank: number; computed_rank?: number; score: number; criteria: RankedCriterion[];
  features_used: string[]; excluded: string[]; method: string; needs_human_review: boolean;
  decision: "shortlist" | "hold" | "below_bar" | string; shortlist_rule: string; extracted_by_model: boolean; ranked_at: string;
  override?: RankingOverride | null; rejection?: { approved_by: string; task_id: string; at: string; recruiter_reason?: string } | null;
}
export interface BoardCandidate {
  cand_id: string; token: string; stage: string; features: Record<string, unknown>; ranking: Ranking | null; applied_at: string | null;
  open_task: { task_id: string; kind: string; title: string | null; assignee: string; reserved: boolean } | null;
  run: { run_id: string; state: string; workflow_id: string } | null;
}
export interface HiringBoard {
  requisition: { req_id: string; title: string; criteria: HiringCriterion[]; status: string };
  candidates: BoardCandidate[]; blind: boolean; viewer: { recruiter: boolean; staff: boolean };
}
export interface CandidateDetail extends BoardCandidate {
  requisition: { req_id: string; title: string; criteria: HiringCriterion[] };
  tasks: Array<{ task_id: string; kind: string; status: string; decision_id: string | null; title: string | null; created_at: string; decided_at: string | null }>;
  audit: Array<{ seq: number; ts: string; actor_type: string; actor_id: string; action: string; decision: string; output_summary: Record<string, unknown> }>;
}
export interface AdverseRow { group: string; selected: number; total: number; rate: number; impact_ratio: number | null; status: "ok" | "below_four_fifths" | "too_few_to_judge" | string }
export interface AdverseReport {
  req_id: string; basis: string; candidates: number; with_demographics: number;
  dimensions: Record<string, { threshold: number; rows: AdverseRow[]; flagged_groups: string[]; verdict: string; note: string }>;
  never_model_input: boolean; note: string;
}

// ---- controls (kill switch) and model inputs ----
export interface ControlRow { target_type: string; target_id: string; paused: boolean; reason: string | null; set_by: string | null; set_at: string }
export interface ModelTierEntry {
  key: string; provider: string; name: string; region: string; location: string; free_tier: boolean; local: boolean;
  price_usd_per_mtok: { in: number; out: number }; price_confidence: string; licence: string; enabled: boolean;
  est_cost_inr: number; est_seconds: number; capability: number; capability_source: "measured" | "assumed"; capability_detail: string;
  order: number | null; skipped_because: string | null;
}
export interface RoutingCapacity { source: string; measured_at: string; ram_total_gb: number | null; ram_available_gb: number | null; vram_total_gb: number | null; installed: string[]; ollama_ok: boolean }
export interface RoutingSettings {
  preference: "lowest_cost" | "balanced" | "best_quality"; max_escalations: number; max_failovers: number; default_min_confidence: number;
  capability_floor: Record<string, { simple: number; moderate: number; complex: number }>; capacity: RoutingCapacity; measured_models: string[];
}
export interface TierSettings { floor: string; gate: number; allowed_task_classes: string[]; description: string }
export interface ModelConfig {
  mode: string; hardware_profile: string; price_table_version: string; fx_inr_per_usd: number; rules_only: boolean;
  tiers: Record<string, ModelTierEntry[]>; tier_settings: Record<string, TierSettings>; routing: RoutingSettings;
  budgets: Record<string, unknown>; hosted_list_cost_today_inr: number;
  egress: { never_send: string[]; region_allow_production: string[]; tokenise_keys: string[] };
}
// The routing decision the gateway stores with every payload (response_summary.routing).
export interface RoutingCandidate {
  model: string; name: string; provider: string; local: boolean; region: string; est_cost_inr: number; est_seconds: number;
  capability: { value: number; source: "measured" | "assumed"; detail: string }; fit: string; excluded: string | null; skipped: string | null;
}
export interface RoutingAttempt { model: string; provider: string; outcome: string; detail: string; latency_ms: number | null; confidence: number | null; cost_inr: number; reason: string }
export interface RoutingLog {
  complexity: { score: number; label: string; task_class: string; reasons: string[] }; preference: string; capability_floor: number; gate: number;
  order: string[]; candidates: RoutingCandidate[]; capacity: RoutingCapacity; attempts: RoutingAttempt[]; chosen: string; escalations: number; failovers: number; gate_met: boolean;
}
export interface ResponseSummary { served_model?: string; finish_reason?: string; text?: string; attempts?: RoutingAttempt[]; chosen?: boolean; routing?: RoutingLog; [k: string]: unknown }
export interface EscalationStats { since_days: number; calls: number; escalated_calls: number; rate: number | null; cost_inr: number; list_cost_inr: number; by_workflow: Array<{ workflow_id: string; calls: number; escalated_calls: number; rate: number | null; cost_inr: number }> }
export interface PayloadRow { id: number; ts: string; run_id: string | null; step_run_id: string | null; agent_id: string | null; tier: string; provider: string; model: string; hosting_region: string | null; hosting_location: string | null; purpose: string | null; tokens_in: number; tokens_out: number; cost_inr: number; fields_sent: number; fields_dropped: number }
export interface DroppedField { field: string; reason: string }
export interface PayloadDetail extends Omit<PayloadRow, "fields_sent" | "fields_dropped"> { fields_sent: string[]; fields_dropped: DroppedField[]; masked_payload: unknown; masked_entities: Array<Record<string, unknown>>; response_summary: ResponseSummary | string | null }
export interface CostTotals { calls: number; errors: number; retries: number; escalations: number; escalation_cost_inr: number; tokens_in: number; tokens_out: number; cost_inr: number; list_cost_inr: number; credits_used_usd: number; compute_seconds: number }
export interface CostByModel { provider: string; model: string; tier: string; hosting_region: string | null; calls: number; errors: number; escalations: number; tokens_in: number; tokens_out: number; cost_inr: number; list_cost_inr: number; avg_latency_ms: number }
export interface CostSummary { since_days: number; totals: CostTotals; by_model: CostByModel[]; per_workflow: Array<Record<string, unknown>>; hosted_list_cost_today_inr: number; daily_hosted_budget_inr: number; price_table_version: string; escalations: EscalationStats }

// ---- the Models page (/models): this machine, every model, keys (presence only), plan and apply
export interface MachineSpecs {
  ram_total_gb: number | null; ram_available_gb: number | null; vram_total_gb: number | null; vram_used_gb: number | null; gpu_name: string;
  cpus: number | null; cpu_name: string; disk_free_gb: number | null; disk_total_gb: number | null; host_os: string; source: "measured" | "injected"; measured_at: string;
  reserve_gb: number; room_gb: number | null; room_now_gb: number | null;
}
export interface PullState { key: string; name: string; size_gb: number | null; status: string; percent: number; done: boolean; error: string; started_at: string }
export interface ModelRowBase {
  key: string; name: string; provider: string; enabled: boolean; overridden: boolean; licence: string; licence_vetted: boolean; params_b: number | null;
  capability: number; capability_source: "measured" | "assumed"; capability_detail: string; est_cost_inr: number | null; est_seconds: number | null;
  measured_latency_ms: number | null; price_usd_per_mtok: { in: number; out: number }; price_confidence: string; allowed_data_classes: string[]; in_pool: boolean; left_out: string;
}
export interface LocalModelRow extends ModelRowBase {
  status: "installed" | "downloadable" | "cannot_run"; reason: string; borderline: boolean; ram_needed_gb: number | null; download_gb: number | null;
  tokens_per_s: number | null; speed_source: "measured" | "estimated" | ""; first_token_s: number | null; peak_ram_gb: number | null; measured_at: string; runnable: boolean; pull: PullState | null;
}
export interface HostedModelRow extends ModelRowBase {
  region: string; location: string; free_tier: boolean; production_ok: boolean; key_env: string[]; key_present: boolean; needs_key: boolean; base_url_present: boolean; custom: boolean;
}
export interface PlanItem { kind: string; subject: string; detail: string; size_gb: number | null; blocked: string; done: string }
export interface ChoiceRow {
  task_class: string; tier: string; complexity: string; preference: string; capability_floor: number; gate: number; chosen: string | null; reason: string;
  est_cost_inr_per_call: number | null; est_cost_inr_per_1000: number | null; order: string[]; left_out: Array<{ model: string; why: string }>;
}
export interface ModelSpend { calls: number; errors: number; escalations: number; cost_inr: number; list_cost_inr: number; escalation_rate: number | null }
export interface ModelsAdmin {
  machine: { specs: MachineSpecs; ollama: { ok: boolean; version?: string; detail?: string; base_url?: string }; installed: string[]; measured_at: string | null; measurement_id: number | null; measured_models: string[] };
  local: LocalModelRow[]; hosted: HostedModelRow[];
  routing: { preference: "lowest_cost" | "balanced" | "best_quality"; base_preference: string; max_escalations: number; capability_floor: Record<string, { simple: number; moderate: number; complex: number }> };
  local_file: { path: string; present: boolean; overrides: Record<string, unknown> };
  plan: PlanItem[]; pulls: PullState[]; choices: ChoiceRow[];
  spend: { since_days: number; by_model: Record<string, ModelSpend>; totals: CostTotals }; escalations: EscalationStats;
  price_table_version: string; fx_inr_per_usd: number; hardware_profile: string; mode: string; applied?: PlanItem[];
}
export const MODELS_ADMIN_ROLES = ["hr_head", "it_head", "compliance"];
