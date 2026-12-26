import { motion } from "motion/react";
import type { ReactNode } from "react";
import { cn } from "../lib/cn";
import { fadeUp, stagger } from "../lib/motion";
import { StateBadge } from "./Badge";

export interface TimelineEvent {
  id: string;
  at: string;
  title: ReactNode;
  actor?: ReactNode;
  state?: string;
  detail?: ReactNode;
  security?: boolean;
}

export function Timeline({ events, className }: { events: TimelineEvent[]; className?: string }) {
  return (
    <motion.ol variants={stagger()} initial="hidden" animate="show" className={cn("relative ml-2 border-l border-line pl-5", className)}>
      {events.map((e) => (
        <motion.li key={e.id} variants={fadeUp} className="relative pb-5 last:pb-0">
          <span aria-hidden className={cn("absolute -left-[26px] top-1.5 size-3 rounded-full border-2 border-surface", e.security ? "bg-danger-500" : "bg-primary")} />
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-sm font-semibold text-ink">{e.title}</span>
            {e.state && <StateBadge state={e.state} />}
          </div>
          <div className="mt-0.5 flex flex-wrap gap-x-3 text-xs text-ink-3">
            <time className="num" dateTime={e.at}>{new Date(e.at).toLocaleString()}</time>
            {e.actor && <span>{e.actor}</span>}
          </div>
          {e.detail && <div className="mt-1.5 text-sm text-ink-2">{e.detail}</div>}
        </motion.li>
      ))}
    </motion.ol>
  );
}
