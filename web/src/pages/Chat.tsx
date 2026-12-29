import { AnimatePresence, motion } from "motion/react";
import { ArrowDown, Link2, MessageSquareShare, Send, Unlink } from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type FormEvent } from "react";
import { Link } from "react-router";
import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { Drawer } from "../components/Dialog";
import { EmptyState } from "../components/EmptyState";
import { useToast } from "../components/Toast";
import { api, fmtDateTime, type ChannelLink, type ChatMessage, type ChatReply } from "../lib/api";
import { useAuth } from "../lib/auth";
import { cn } from "../lib/cn";
import { fadeUp } from "../lib/motion";

const QUICK = ["leave balance", "status", "tasks", "help"];
/** Within this many pixels of the end the list counts as "at the latest message". */
const NEAR_BOTTOM_PX = 80;

function sameThread(a: ChatMessage[] | null, b: ChatMessage[]): boolean {
  if (!a || a.length !== b.length) return false;
  return a.every((m, i) => m.id === b[i].id && m.source === b[i].source && m.text === b[i].text);
}

/**
 * The chat fills the content pane: a header strip, a message list that is the only thing that
 * scrolls, and a composer pinned at the bottom. The list follows new messages only while the reader
 * is at the end; otherwise it keeps its position and offers "Jump to latest". The 3-second poll never
 * re-renders, let alone scrolls, when nothing changed.
 */
export function ChatPage() {
  const { me } = useAuth();
  const toast = useToast();
  const [messages, setMessages] = useState<ChatMessage[] | null>(null);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [atEnd, setAtEnd] = useState(true);
  const [unseen, setUnseen] = useState(0);
  const [channels, setChannels] = useState(false);
  const list = useRef<HTMLDivElement>(null);
  const atEndRef = useRef(true);
  const shown = useRef(0);
  const follow = useRef(false);

  const load = useCallback(async () => {
    try {
      const r = await api<{ messages: ChatMessage[] }>("/api/chat/messages", { query: { limit: 80 } });
      setMessages((prev) => (sameThread(prev, r.messages) ? prev : r.messages));
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setMessages((m) => m ?? []);
    }
  }, []);

  useEffect(() => {
    void load();
    const t = window.setInterval(() => void load(), 3000);
    return () => window.clearInterval(t);
  }, [load]);

  const scrollToEnd = useCallback((smooth = false) => {
    const el = list.current;
    if (!el) return;
    el.scrollTo({ top: el.scrollHeight, behavior: smooth ? "smooth" : "auto" });
    atEndRef.current = true;
    setAtEnd(true);
    setUnseen(0);
  }, []);

  useLayoutEffect(() => {
    if (!messages) return;
    const n = messages.length;
    const before = shown.current;
    shown.current = n;
    if (n === before) return;
    if (before === 0 || follow.current || atEndRef.current) {
      follow.current = false;
      scrollToEnd();
    } else if (n > before) {
      setUnseen((u) => u + (n - before));
    }
  }, [messages, scrollToEnd]);

  const onScroll = () => {
    const el = list.current;
    if (!el) return;
    const near = el.scrollHeight - el.scrollTop - el.clientHeight < NEAR_BOTTOM_PX;
    atEndRef.current = near;
    setAtEnd(near);
    if (near) setUnseen(0);
  };

  const send = async (text?: string, action?: string) => {
    if (busy) return;
    const body: Record<string, unknown> = { channel: "web" };
    if (action) body.action_value = action;
    else body.text = (text ?? draft).trim();
    if (!body.text && !body.action_value) return;
    setBusy(true);
    try {
      await api("/api/chat/messages", { body });
      setDraft("");
      follow.current = true;
      await load();
    } catch (e) {
      toast.error("The message was not sent", e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const submit = (e: FormEvent) => {
    e.preventDefault();
    void send();
  };

  return (
    <div className="flex h-full min-h-0 flex-col gap-4 lg:flex-row" data-testid="chat-layout">
      <section className="surface flex min-h-0 flex-1 flex-col" aria-label="Chat">
        <div className="flex shrink-0 flex-wrap items-end justify-between gap-x-6 gap-y-1 border-b border-line px-5 py-3">
          <div>
            <div className="eyebrow">Concierge</div>
            <h1 className="text-xl">Chat</h1>
          </div>
          <p className="hidden max-w-xl text-xs text-ink-3 xl:block">Ask, request and track. Entitlements come from rules, answers come from the handbook with sources, and every write is confirmed first. Reserved decisions are never completed here.</p>
          <Button variant="secondary" size="sm" className="lg:hidden" onClick={() => setChannels(true)}><MessageSquareShare size={14} /> Slack &amp; Teams</Button>
        </div>
        <div className="relative min-h-0 flex-1">
          <div ref={list} onScroll={onScroll} className="h-full space-y-3 overflow-y-auto overscroll-contain p-4" aria-live="polite" aria-label="Conversation" data-testid="chat-messages">
            {messages === null && <div className="skeleton h-16 w-2/3" />}
            {messages && messages.length === 0 && !error && (
              <EmptyState title="Say hello" body="Try “leave balance”, “2 days casual leave from next Monday” or a policy question." />
            )}
            {error && <EmptyState title="Chat is not available" body={error} />}
            <AnimatePresence initial={false}>
              {(messages ?? []).map((m) => (
                <motion.div key={`${m.source}-${m.id}`} data-message={m.direction} variants={fadeUp} initial="hidden" animate="show" className={cn("flex", m.direction === "in" ? "justify-end" : "justify-start")}>
                  {m.direction === "in" ? (
                    <div className="max-w-[75%] rounded-2xl rounded-br-sm bg-primary px-4 py-2 text-sm text-sand-0 shadow-sm">
                      <p className="whitespace-pre-wrap break-words">{m.text}</p>
                      <p className="mt-1 text-right text-[10px] text-sand-0/70">{fmtDateTime(m.created_at)} · {m.channel}</p>
                    </div>
                  ) : (
                    <BotCard message={m} onAction={(v) => void send(undefined, v)} busy={busy} />
                  )}
                </motion.div>
              ))}
            </AnimatePresence>
          </div>
          <AnimatePresence>
            {!atEnd && (
              <motion.button
                type="button"
                initial={{ opacity: 0, y: 8 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0, y: 8 }}
                onClick={() => scrollToEnd(true)}
                className="absolute bottom-3 left-1/2 flex h-9 -translate-x-1/2 items-center gap-1.5 rounded-full border border-line bg-surface px-3 text-xs font-semibold text-ink shadow-pop hover:bg-surface-2"
              >
                <ArrowDown size={14} /> Jump to latest{unseen > 0 ? ` (${unseen} new)` : ""}
              </motion.button>
            )}
          </AnimatePresence>
        </div>
        <form onSubmit={submit} className="shrink-0 border-t border-line p-3">
          <div className="mb-2 flex flex-wrap gap-1.5">
            {QUICK.map((q) => (
              <button key={q} type="button" onClick={() => void send(q)} className="rounded-full border border-line px-3 py-1.5 text-xs font-semibold text-ink-2 hover:bg-surface-2 hover:text-ink">
                {q}
              </button>
            ))}
          </div>
          <div className="flex gap-2">
            <input aria-label="Message" value={draft} onChange={(e) => setDraft(e.target.value)} placeholder="Message PeopleOS…" className="h-11 w-full rounded-md border border-line-strong bg-surface px-3 text-ink placeholder:text-ink-3 focus:border-primary focus:outline-none focus:ring-2 focus:ring-focus/40" />
            <Button type="submit" loading={busy} aria-label="Send" className="h-11 shrink-0"><Send size={16} /> Send</Button>
          </div>
          <p className="mt-2 text-xs text-ink-3">Identifiers such as phone or PAN numbers are masked before anything is stored or sent to a model. Complaints are routed confidentially and never kept in this history.</p>
        </form>
      </section>
      <aside className="hidden min-h-0 w-80 shrink-0 overflow-y-auto overscroll-contain lg:block" aria-label="Slack and Teams">
        <ChannelsPanel userName={me?.name ?? ""} />
      </aside>
      <Drawer open={channels} onClose={() => setChannels(false)} title="Slack and Teams" description="Link the chat to where you already work.">
        <ChannelsPanel userName={me?.name ?? ""} />
      </Drawer>
    </div>
  );
}

function BotCard({ message, onAction, busy }: { message: ChatMessage; onAction: (value: string) => void; busy: boolean }) {
  const p = (message.payload ?? {}) as Partial<ChatReply> & { kind?: string; title?: string; link?: string | null; intent_source?: string };
  const isNotification = message.source === "notification";
  const facts = p.facts ?? [];
  const actions = p.actions ?? [];
  const tone = p.kind === "error" ? "border-danger-500/40" : p.kind === "confirm" ? "border-saffron-500/50" : "border-line";
  const text = isNotification ? message.text.split("\n").slice(1).join("\n") : message.text;
  return (
    <div className={cn("max-w-[85%] rounded-2xl rounded-bl-sm border bg-surface px-4 py-3 text-sm shadow-sm", tone)}>
      {isNotification && (
        <div className="mb-1 flex items-center gap-2">
          <Badge tone="info">notification</Badge>
          <span className="font-semibold text-ink">{p.title ?? message.text.split("\n")[0]}</span>
        </div>
      )}
      <p className="whitespace-pre-wrap break-words text-ink">{text}</p>
      {facts.length > 0 && (
        <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 rounded-md bg-surface-2 p-3 text-xs">
          {facts.map(([k, v]) => (
            <FactRow key={k + v} k={k} v={v} />
          ))}
        </dl>
      )}
      {(p.citations?.length ?? 0) > 0 && <p className="mt-2 text-xs text-ink-3">Sources: {p.citations?.join(", ")}</p>}
      {(actions.length > 0 || p.link) && (
        <div className="mt-3 flex flex-wrap gap-2">
          {actions.map((a) =>
            a.url ? (
              <Link key={a.id} to={a.url.replace(/^https?:\/\/[^/]+/, "")} className="tap inline-flex h-8 items-center rounded-md border border-line px-3 text-xs font-semibold text-ink hover:bg-surface-2">
                {a.label}
              </Link>
            ) : (
              <Button key={a.id} size="sm" variant={a.style === "primary" ? "primary" : a.style === "danger" ? "danger" : "secondary"} disabled={busy} onClick={() => onAction(a.value)}>
                {a.label}
              </Button>
            ),
          )}
          {p.link && actions.every((a) => !a.url) && (
            <Link to={p.link.replace(/^https?:\/\/[^/]+/, "")} className="tap inline-flex h-8 items-center rounded-md px-2 text-xs font-semibold text-primary hover:underline">
              Open →
            </Link>
          )}
        </div>
      )}
      <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-[10px] text-ink-3">
        <span>{p.footnote ?? ""}</span>
        <span>
          {fmtDateTime(message.created_at)}
          {p.intent_source ? ` · understood by ${p.intent_source}` : ""}
        </span>
      </div>
    </div>
  );
}

function FactRow({ k, v }: { k: string; v: string }) {
  return (
    <>
      <dt className="text-ink-3">{k}</dt>
      <dd className="min-w-0 break-words font-semibold text-ink">{v}</dd>
    </>
  );
}

export function ChannelsPanel({ userName }: { userName: string }) {
  const toast = useToast();
  const [links, setLinks] = useState<ChannelLink[] | null>(null);
  const [code, setCode] = useState<{ channel: string; code: string; expires_at: string } | null>(null);

  const load = useCallback(async () => {
    try {
      const r = await api<{ links: ChannelLink[] }>("/api/channels/links");
      setLinks(r.links);
    } catch {
      setLinks([]);
    }
  }, []);
  useEffect(() => { void load(); }, [load]);

  const issue = async (channel: "slack" | "teams") => {
    try {
      const r = await api<{ code: string; expires_at: string }>("/api/channels/link-code", { body: { channel } });
      setCode({ channel, code: r.code, expires_at: r.expires_at });
    } catch (e) {
      toast.error("Could not create a link code", e instanceof Error ? e.message : String(e));
    }
  };
  const unlink = async (l: ChannelLink) => {
    try {
      await api(`/api/channels/links/${l.channel}/${encodeURIComponent(l.external_id)}`, { method: "DELETE" });
      toast.ok("Unlinked", `${l.channel} will ask for a new code next time.`);
      await load();
    } catch (e) {
      toast.error("Could not unlink", e instanceof Error ? e.message : String(e));
    }
  };

  return (
    <Card eyebrow="Where you work" title="Slack and Teams" animate={false}>
      <p className="text-sm text-ink-2">Link once; afterwards the bot acts as {userName || "you"} with your rights only. Notifications and answers follow you to every linked channel.</p>
      <ul className="mt-3 space-y-2">
        {(links ?? []).map((l) => (
          <li key={l.channel + l.external_id} className="flex items-center justify-between rounded-md bg-surface-2 px-3 py-2 text-sm">
            <span className="flex items-center gap-2"><Link2 size={14} /> <span className="font-semibold capitalize">{l.channel}</span> <span className="num text-xs text-ink-3">{l.external_id}</span> <Badge tone="ok">{l.verified_by}</Badge></span>
            <button onClick={() => void unlink(l)} className="flex size-9 items-center justify-center rounded-md text-ink-3 hover:text-danger-700" aria-label={`Unlink ${l.channel}`}><Unlink size={14} /></button>
          </li>
        ))}
        {links && links.length === 0 && <li className="text-sm text-ink-3">Nothing linked yet.</li>}
      </ul>
      <div className="mt-3 flex gap-2">
        <Button size="sm" variant="secondary" onClick={() => void issue("slack")}>Link Slack</Button>
        <Button size="sm" variant="secondary" onClick={() => void issue("teams")}>Link Teams</Button>
      </div>
      {code && (
        <div className="mt-3 rounded-md border border-saffron-500/50 bg-accent-soft p-3 text-sm" role="status">
          <div className="eyebrow">Your {code.channel} link code</div>
          <div className="num mt-1 text-2xl font-semibold tracking-[0.3em]">{code.code}</div>
          <p className="mt-1 text-xs text-ink-2">Message the PeopleOS bot in {code.channel}: <code>link {code.code}</code>. Expires {fmtDateTime(code.expires_at)}.</p>
        </div>
      )}
      <p className="mt-3 text-xs text-ink-3">Reserved decisions always come back here: chat shows a link to this signed-in page and asks you to re-authenticate.</p>
    </Card>
  );
}
