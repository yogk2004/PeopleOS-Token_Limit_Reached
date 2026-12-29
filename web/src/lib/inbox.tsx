import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useNavigate } from "react-router";
import { useToast } from "../components/Toast";
import { api, type InboxSummary } from "./api";
import { ANNOUNCE_INBOX_KEY, useAuth } from "./auth";

interface InboxState {
  summary: InboxSummary | null;
  /** re-read the counts now (after any action); the shell also polls every 30 seconds */
  refresh: () => Promise<void>;
}

const InboxContext = createContext<InboxState | null>(null);
const POLL_MS = 30_000;
/** Dispatch this on `window` after anything that changes an inbox (read, delete, decide). */
export const INBOX_CHANGED = "peopleos:inbox-changed";

export function badgeText(n: number): string {
  return n > 99 ? "99+" : String(n);
}

/**
 * Unread counts for the whole shell: the Inbox badge, the browser tab title "(4) PeopleOS", and
 * the one-time "You have 4 unread items" toast after a sign-in. Refreshes every 30 seconds and
 * whenever a page announces a change.
 */
export function InboxProvider({ children }: { children: ReactNode }) {
  const { me } = useAuth();
  const toast = useToast();
  const navigate = useNavigate();
  const [summary, setSummary] = useState<InboxSummary | null>(null);
  const baseTitle = useRef(document.title.replace(/^\(\d+\+?\)\s*/, ""));

  const refresh = useCallback(async () => {
    if (!me) return;
    try {
      setSummary(await api<InboxSummary>("/api/inbox/summary"));
    } catch {
      /* keep the last known count; the next poll tries again */
    }
  }, [me]);

  useEffect(() => {
    if (!me) {
      setSummary(null);
      return;
    }
    void refresh();
    const timer = window.setInterval(() => void refresh(), POLL_MS);
    const onChange = () => void refresh();
    const onNavigate = (e: Event) => navigate(String((e as CustomEvent<string>).detail || "/"));
    window.addEventListener(INBOX_CHANGED, onChange);
    window.addEventListener("peopleos:navigate", onNavigate);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener(INBOX_CHANGED, onChange);
      window.removeEventListener("peopleos:navigate", onNavigate);
    };
  }, [me, refresh, navigate]);

  const unread = summary?.unread ?? 0;
  useEffect(() => {
    document.title = unread > 0 ? `(${badgeText(unread)}) PeopleOS` : baseTitle.current;
    return () => { document.title = baseTitle.current; };
  }, [unread]);

  useEffect(() => {
    if (!me || !summary) return;
    if (sessionStorage.getItem(ANNOUNCE_INBOX_KEY) !== "1") return;
    sessionStorage.removeItem(ANNOUNCE_INBOX_KEY);
    if (summary.unread > 0) {
      toast.push({
        tone: "info",
        title: `You have ${summary.unread} unread item${summary.unread === 1 ? "" : "s"}`,
        body: summary.open_tasks > 0 ? `${summary.open_tasks} waiting for your decision.` : "Updates on your requests are waiting in your Inbox.",
        action: { label: "Open Inbox", href: "/" },
      });
    }
  }, [me, summary, toast]);

  const value = useMemo(() => ({ summary, refresh }), [summary, refresh]);
  return <InboxContext.Provider value={value}>{children}</InboxContext.Provider>;
}

export function useInbox(): InboxState {
  const ctx = useContext(InboxContext);
  if (!ctx) throw new Error("useInbox must be used inside InboxProvider");
  return ctx;
}

/** Tell the shell an inbox changed so the badge and title update at once. */
export function announceInboxChange(): void {
  window.dispatchEvent(new Event(INBOX_CHANGED));
}
