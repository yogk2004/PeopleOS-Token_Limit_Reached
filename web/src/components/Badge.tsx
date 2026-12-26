import type { ReactNode } from "react";
import { cn } from "../lib/cn";

export type Tone = "neutral" | "primary" | "accent" | "ok" | "warn" | "danger" | "info";

const tones: Record<Tone, string> = {
  neutral: "bg-surface-2 text-ink-2 border-line",
  primary: "bg-primary-soft text-lagoon-800 border-transparent dark:text-lagoon-100",
  accent: "bg-accent-soft text-saffron-700 border-transparent dark:text-saffron-300",
  ok: "bg-ok-500/15 text-ok-700 border-transparent dark:text-ok-500",
  warn: "bg-warn-500/20 text-warn-700 border-transparent dark:text-warn-500",
  danger: "bg-danger-500/15 text-danger-700 border-transparent dark:text-danger-500",
  info: "bg-info-500/15 text-info-500 border-transparent",
};

export function Badge({ tone = "neutral", children, className, dot }: { tone?: Tone; children: ReactNode; className?: string; dot?: boolean }) {
  return (
    <span className={cn("inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-semibold whitespace-nowrap", tones[tone], className)}>
      {dot && <span aria-hidden className="size-1.5 rounded-full bg-current" />}
      {children}
    </span>
  );
}

/** Workflow / task / decision states mapped to one vocabulary of tones. */
export const stateTone: Record<string, Tone> = {
  queued: "neutral", claimed: "info", running: "info", waiting: "info", human: "warn", paused: "warn",
  done: "ok", completed: "ok", skipped: "neutral", failed: "danger", cancelled: "neutral",
  open: "warn", approved: "ok", rejected: "danger", escalated: "warn", resolved: "ok",
  ALLOW: "ok", REQUIRE_HUMAN: "warn", DENY: "danger",
};

export function StateBadge({ state }: { state: string }) {
  return <Badge tone={stateTone[state] ?? "neutral"} dot>{state.replace("_", " ").toLowerCase()}</Badge>;
}
