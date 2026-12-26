import { AnimatePresence, motion } from "motion/react";
import { Link2, Send, Unlink } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { Link } from "react-router";
import { PageHeader } from "../components/AppShell";
import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { EmptyState } from "../components/EmptyState";
import { useToast } from "../components/Toast";
import { api, fmtDateTime, type ChannelLink, type ChatMessage, type ChatReply } from "../lib/api";
import { useAuth } from "../lib/auth";
import { cn } from "../lib/cn";
import { fadeUp } from "../lib/motion";

const QUICK = ["leave balance", "status", "tasks", "help"];

export function ChatPage() {
  const { me } = useAuth();
  const toast = useToast();
  const [messages, setMessages] = useState<ChatMessage[] | null>(null);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const bottom = useRef<HTMLDivElement>(null);

  const load = useCallback(async () => {
    try {
      const r = await api<{ messages: ChatMessage[] }>("/api/chat/messages", { query: { limit: 80 } });
      setMessages(r.messages);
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

  useEffect(() => {
    bottom.current?.scrollIntoView({ block: "end" });
  }, [messages?.length]);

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
    <>
      <PageHeader eyebrow="Concierge" title="Chat" lead="Ask, request and track. Entitlements come from rules, answers come from the handbook with sources, and every write is confirmed first. Reserved decisions are never completed here." />
      <div className="grid gap-6 lg:grid-cols-[1fr_320px]">
        <Card padded={false} animate={false} className="flex min-h-[60dvh] flex-col">
          <div className="flex-1 space-y-3 overflow-y-auto p-4" aria-live="polite" aria-label="Conversation">
            {messages === null && <div className="skeleton h-16 w-2/3" />}
            {messages && messages.length === 0 && !error && (
              <EmptyState title="Say hello" body="Try “leave balance”, “2 days casual leave from next Monday” or a policy question." />
            )}
            {error && <EmptyState title="Chat is not available" body={error} />}
            <AnimatePresence initial={false}>
              {(messages ?? []).map((m) => (
                <motion.div key={`${m.source}-${m.id}`} variants={fadeUp} initial="hidden" animate="show" className={cn("flex", m.direction === "in" ? "justify-end" : "justify-start")}>
                  {m.direction === "in" ? (
                    <div className="max-w-[75%] rounded-2xl rounded-br-sm bg-primary px-4 py-2 text-sm text-sand-0 shadow-sm">
                      <p className="whitespace-pre-wrap">{m.text}</p>
                      <p className="mt-1 text-right text-[10px] text-sand-0/70">{fmtDateTime(m.created_at)} · {m.channel}</p>
                    </div>
                  ) : (
                    <BotCard message={m} onAction={(v) => void send(undefined, v)} busy={busy} />
                  )}
                </motion.div>
              ))}
            </AnimatePresence>
            <div ref={bottom} />
          </div>
          <form onSubmit={submit} className="border-t border-line p-3">
            <div className="mb-2 flex flex-wrap gap-1.5">
              {QUICK.map((q) => (
                <button key={q} type="button" onClick={() => void send(q)} className="rounded-full border border-line px-3 py-1 text-xs font-semibold text-ink-2 hover:bg-surface-2 hover:text-ink">
                  {q}
                </button>
              ))}
            </div>
            <div className="flex gap-2">
              <input aria-label="Message" value={draft} onChange={(e) => setDraft(e.target.value)} placeholder="Message PeopleOS…" className="h-11 w-full rounded-md border border-line-strong bg-surface px-3 text-ink placeholder:text-ink-3 focus:border-primary focus:outline-none focus:ring-2 focus:ring-focus/40" />
              <Button type="submit" loading={busy} aria-label="Send"><Send size={16} /> Send</Button>
            </div>
            <p className="mt-2 text-xs text-ink-3">Identifiers such as phone or PAN numbers are masked before anything is stored or sent to a model. Complaints are routed confidentially and never kept in this history.</p>
          </form>
        </Card>
        <ChannelsPanel userName={me?.name ?? ""} />
      </div>
    </>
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
      <p className="whitespace-pre-wrap text-ink">{text}</p>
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
              <Link key={a.id} to={a.url.replace(/^https?:\/\/[^/]+/, "")} className="inline-flex h-8 items-center rounded-md border border-line px-3 text-xs font-semibold text-ink hover:bg-surface-2">
                {a.label}
              </Link>
            ) : (
              <Button key={a.id} size="sm" variant={a.style === "primary" ? "primary" : a.style === "danger" ? "danger" : "secondary"} disabled={busy} onClick={() => onAction(a.value)}>
                {a.label}
              </Button>
            ),
          )}
          {p.link && actions.every((a) => !a.url) && (
            <Link to={p.link.replace(/^https?:\/\/[^/]+/, "")} className="inline-flex h-8 items-center rounded-md px-2 text-xs font-semibold text-primary hover:underline">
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
      <dd className="font-semibold text-ink">{v}</dd>
    </>
  );
}

function ChannelsPanel({ userName }: { userName: string }) {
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
            <button onClick={() => void unlink(l)} className="text-ink-3 hover:text-danger-700" aria-label={`Unlink ${l.channel}`}><Unlink size={14} /></button>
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
