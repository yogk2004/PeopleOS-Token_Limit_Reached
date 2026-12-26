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
  open_tasks: Task[];
  human_touch: boolean;
  back_office_touch: boolean;
  audit: AuditRow[];
}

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
export interface ChatMessage {
  source: "chat" | "notification";
  id: number;
  direction: "in" | "out";
  text: string;
  payload: (Partial<ChatReply> & { kind?: string; intent?: string; intent_source?: string; link?: string | null; title?: string }) | null;
  channel: string;
  created_at: string;
}
export interface ChannelLink { channel: string; external_id: string; display: string | null; verified_by: string; linked_at: string }

/* ---- formatting ---- */
export const fmtDateTime = (iso: string | null | undefined): string => (iso ? new Date(iso).toLocaleString() : "–");
export const fmtDate = (iso: string | null | undefined): string => (iso ? new Date(iso).toLocaleDateString(undefined, { day: "2-digit", month: "short", year: "numeric" }) : "–");
export const fmtInr = (n: number | null | undefined): string => (n === null || n === undefined ? "–" : `₹${Number(n).toFixed(4)}`);
export const todayIso = (): string => new Date().toISOString().slice(0, 10);
export const plusDaysIso = (days: number): string => new Date(Date.now() + days * 86_400_000).toISOString().slice(0, 10);
