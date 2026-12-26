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
