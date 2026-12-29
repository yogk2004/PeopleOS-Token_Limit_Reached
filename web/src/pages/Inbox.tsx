import { AnimatePresence, motion } from "motion/react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";
import { PageHeader } from "../components/AppShell";
import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { Dialog, Drawer } from "../components/Dialog";
import { EmptyState } from "../components/EmptyState";
import { InboxDetail } from "../components/InboxDetail";
import { Tabs } from "../components/Tabs";
import { useToast } from "../components/Toast";
import { api, ApiError, INBOX_DELETE_NOTE, type InboxFolder, type InboxItem } from "../lib/api";
import { cn } from "../lib/cn";
import { announceInboxChange, useInbox } from "../lib/inbox";
import { fadeUp } from "../lib/motion";
import { useMediaQuery } from "../lib/useMediaQuery";

const FOLDERS: Array<{ id: InboxFolder; label: string }> = [
  { id: "inbox", label: "Inbox" },
  { id: "completed", label: "Completed" },
  { id: "deleted", label: "Deleted" },
];

function relative(iso: string): string {
  const d = new Date(iso);
  const today = new Date();
  const sameDay = d.toDateString() === today.toDateString();
  if (sameDay) return d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
  return d.toLocaleDateString(undefined, { day: "2-digit", month: "short" });
}

/**
 * The Inbox, mail-client style: one list of the decisions waiting for me, my own requests in
 * flight ("Waiting on Meera Rao, manager") and the notices addressed to me. Unread rows are bold
 * with a dot; opening a row marks it read; finished items move to Completed once read; Delete
 * hides an item from my inbox only (the record and its audit trail stay) and can be undone from
 * Deleted. The detail opens in a drawer from 768 px and as its own page on phones.
 */
export function InboxPage() {
  const toast = useToast();
  const navigate = useNavigate();
  const { summary, refresh } = useInbox();
  const [params, setParams] = useSearchParams();
  const folder = (FOLDERS.some((f) => f.id === params.get("folder")) ? params.get("folder") : "inbox") as InboxFolder;
  const [items, setItems] = useState<InboxItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [checked, setChecked] = useState<Set<string>>(new Set());
  const [confirmBulk, setConfirmBulk] = useState(false);
  const [busy, setBusy] = useState(false);
  const phone = useMediaQuery("(max-width: 767px)");

  const load = useCallback(async () => {
    setError(null);
    try {
      const r = await api<{ items: InboxItem[] }>("/api/inbox", { query: { folder } });
      setItems(r.items);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setItems([]);
    }
  }, [folder]);
  useEffect(() => { void load(); setChecked(new Set()); }, [load]);
  useEffect(() => {
    const t = window.setInterval(() => void load(), 30_000);
    return () => window.clearInterval(t);
  }, [load]);

  const setFolder = (f: string) => setParams(f === "inbox" ? {} : { folder: f }, { replace: true });

  const open = useCallback((key: string) => {
    if (phone) navigate(`/inbox/${key}`);
    else setSelected(key);
  }, [phone, navigate]);

  // "/?task=<id>" (the secure-page link chat gives for a reserved decision) opens that task's item
  const wanted = params.get("task");
  useEffect(() => {
    if (!wanted) return;
    open(`task:${wanted}`);
    const next = new URLSearchParams(params);
    next.delete("task");
    setParams(next, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wanted]);

  const changed = useCallback(async () => {
    await Promise.all([load(), refresh()]);
  }, [load, refresh]);

  const deletable = useMemo(() => (items ?? []).filter((i) => checked.has(i.key) && i.can_delete), [items, checked]);
  const blocked = useMemo(() => (items ?? []).filter((i) => checked.has(i.key) && !i.can_delete), [items, checked]);

  const bulkDelete = async () => {
    setBusy(true);
    let done = 0;
    try {
      for (const i of deletable) {
        try {
          await api(`/api/inbox/${i.key}`, { method: "DELETE" });
          done += 1;
        } catch (e) {
          toast.error(`Not removed: ${i.title}`, e instanceof ApiError ? e.message : String(e));
        }
      }
      if (done) toast.ok(`Removed ${done} item${done === 1 ? "" : "s"} from your inbox`, "The records and their audit trails are kept.");
      setConfirmBulk(false);
      setChecked(new Set());
      announceInboxChange();
      await changed();
    } finally {
      setBusy(false);
    }
  };

  const restore = async (i: InboxItem) => {
    try {
      await api(`/api/inbox/${i.key}/restore`, { method: "POST", body: {} });
      toast.ok("Restored", i.title);
      announceInboxChange();
      await changed();
    } catch (e) {
      toast.error("Not restored", e instanceof ApiError ? e.message : String(e));
    }
  };

  const toggle = (key: string) => setChecked((s) => { const n = new Set(s); if (n.has(key)) n.delete(key); else n.add(key); return n; });
  const allChecked = Boolean(items?.length) && items!.every((i) => checked.has(i.key));
  const unreadHere = (items ?? []).filter((i) => i.unread).length;

  return (
    <>
      <PageHeader
        eyebrow="Your inbox"
        title="Inbox"
        lead="Decisions waiting for you, your own requests and who they are waiting on, and the notices addressed to you. Nothing here is auto-approved."
        actions={<Button variant="secondary" onClick={() => void changed()}>Refresh</Button>}
      />
      <Card padded={false} animate={false}>
        <div className="flex flex-wrap items-center justify-between gap-2 px-3 pt-1">
          <Tabs
            value={folder}
            onChange={setFolder}
            items={FOLDERS.map((f) => ({ id: f.id, label: f.label, count: f.id === "inbox" ? summary?.inbox : f.id === "completed" ? summary?.completed : summary?.deleted }))}
          />
          <div className="flex items-center gap-2 py-1 text-xs text-ink-3">
            {folder === "inbox" && <span data-testid="inbox-unread-here">{unreadHere} unread</span>}
            {summary && summary.open_tasks > 0 && folder === "inbox" && <Badge tone="warn" dot>{summary.open_tasks} for your decision</Badge>}
          </div>
        </div>
        {error ? (
          <EmptyState title="Could not load your inbox" body={error} action={<Button variant="secondary" onClick={() => void load()}>Try again</Button>} />
        ) : items === null ? (
          <div className="flex flex-col gap-2 p-3" aria-busy>{Array.from({ length: 5 }).map((_, i) => <div key={i} className="skeleton h-12" />)}</div>
        ) : items.length === 0 ? (
          <EmptyState
            title={folder === "inbox" ? "Inbox zero" : folder === "completed" ? "Nothing completed yet" : "Nothing deleted"}
            body={folder === "inbox" ? "Agents keep working; anything that needs you, and every update on your own requests, lands here." : folder === "completed" ? "Decided tasks and finished requests move here once you have read them." : "Items you delete stay here and can be restored. The records themselves are never deleted."}
          />
        ) : (
          <>
            <div className="flex min-h-11 items-center gap-3 border-b border-line px-3 text-xs text-ink-3">
              <input type="checkbox" aria-label="Select all" className="size-4 accent-primary" checked={allChecked} onChange={() => setChecked(allChecked ? new Set() : new Set(items.map((i) => i.key)))} />
              {checked.size > 0 ? (
                <>
                  <span className="num">{checked.size} selected</span>
                  {folder === "deleted" ? (
                    <Button size="sm" variant="secondary" onClick={() => void Promise.all(items.filter((i) => checked.has(i.key)).map(restore))}>Restore selected</Button>
                  ) : (
                    <Button size="sm" variant="danger" disabled={deletable.length === 0} onClick={() => setConfirmBulk(true)}>Delete selected</Button>
                  )}
                  {blocked.length > 0 && <span>{blocked.length} still waiting for your decision cannot be deleted</span>}
                </>
              ) : (
                <span>Select items to delete them together</span>
              )}
            </div>
            <ul className="divide-y divide-line" aria-label={`${folder} items`} data-testid="inbox-list">
              <AnimatePresence initial={false}>
                {items.map((i) => (
                  <motion.li key={i.key} variants={fadeUp} initial="hidden" animate="show" exit={{ opacity: 0 }} className={cn("group flex min-w-0 items-stretch gap-2 px-2 hover:bg-surface-2 sm:gap-3 sm:px-3", i.unread && "bg-primary-soft/30")} data-testid="inbox-row" data-unread={i.unread} data-key={i.key}>
                    <label className="flex shrink-0 items-center pl-1" onClick={(e) => e.stopPropagation()}>
                      <input type="checkbox" aria-label={`Select ${i.title}`} className="size-4 accent-primary" checked={checked.has(i.key)} onChange={() => toggle(i.key)} />
                    </label>
                    <button type="button" onClick={() => open(i.key)} className="flex min-h-14 min-w-0 flex-1 items-center gap-3 py-2 text-left">
                      <span aria-hidden className={cn("size-2 shrink-0 rounded-full", i.unread ? "bg-primary" : "bg-transparent")} />
                      <span className="min-w-0 flex-1">
                        <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5">
                          <span className={cn("truncate text-sm", i.unread ? "font-bold text-ink" : "font-medium text-ink-2")}>{i.title}</span>
                          {i.needs_my_decision && <Badge tone="warn" dot>decide</Badge>}
                          {i.reserved && <Badge tone="accent">reserved</Badge>}
                          {i.confidential && <Badge tone="danger">confidential</Badge>}
                        </span>
                        <span className={cn("mt-0.5 block truncate text-xs", i.unread ? "text-ink" : "text-ink-3")} data-testid="inbox-summary">{i.summary}</span>
                      </span>
                      <span className="flex shrink-0 flex-col items-end gap-1">
                        <time className={cn("num text-xs", i.unread ? "font-semibold text-ink" : "text-ink-3")} dateTime={i.changed_at}>{relative(i.changed_at)}</time>
                        {i.asked_by && i.asked_by.name !== "you" && <span className="hidden text-[11px] text-ink-3 sm:block">from {i.asked_by.name}</span>}
                      </span>
                    </button>
                    {folder === "deleted" && (
                      <div className="flex shrink-0 items-center">
                        <Button size="sm" variant="secondary" onClick={() => void restore(i)}>Restore</Button>
                      </div>
                    )}
                  </motion.li>
                ))}
              </AnimatePresence>
            </ul>
          </>
        )}
      </Card>
      <Drawer open={Boolean(selected) && !phone} onClose={() => setSelected(null)} title="Inbox item" wide label="Inbox item">
        {selected && <InboxDetail itemKey={selected} onChanged={() => void changed()} onClose={() => setSelected(null)} />}
      </Drawer>
      <Dialog
        open={confirmBulk}
        onClose={() => setConfirmBulk(false)}
        title={`Delete ${deletable.length} item${deletable.length === 1 ? "" : "s"} from your inbox?`}
        description={INBOX_DELETE_NOTE}
        footer={<><Button variant="secondary" onClick={() => setConfirmBulk(false)}>Keep</Button><Button variant="danger" loading={busy} onClick={() => void bulkDelete()}>Delete</Button></>}
      >
        <ul className="max-h-48 list-disc overflow-y-auto pl-5 text-sm text-ink-2">
          {deletable.map((i) => <li key={i.key}>{i.title}</li>)}
        </ul>
      </Dialog>
    </>
  );
}

/** The phone route for one item (also reachable by link on any width). */
export function InboxItemPage() {
  const { itemKey = "" } = useParams();
  const navigate = useNavigate();
  const { refresh } = useInbox();
  return (
    <>
      <PageHeader eyebrow={<Link to="/">← Inbox</Link>} title="Inbox item" />
      <Card animate={false}>
        <InboxDetail itemKey={itemKey} onChanged={() => void refresh()} onClose={() => navigate("/")} />
      </Card>
    </>
  );
}
