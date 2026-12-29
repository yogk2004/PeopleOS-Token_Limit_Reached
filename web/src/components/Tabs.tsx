import { motion } from "motion/react";
import type { ReactNode } from "react";
import { cn } from "../lib/cn";

export interface TabItem { id: string; label: ReactNode; count?: number }

export function Tabs({ items, value, onChange, className }: { items: TabItem[]; value: string; onChange: (id: string) => void; className?: string }) {
  return (
    <div role="tablist" className={cn("flex max-w-full flex-wrap gap-1 border-b border-line", className)}>
      {items.map((t) => {
        const active = t.id === value;
        return (
          <button key={t.id} role="tab" aria-selected={active} onClick={() => onChange(t.id)} className={cn("relative -mb-px flex shrink-0 items-center gap-2 whitespace-nowrap px-3 py-2 text-sm font-semibold", active ? "text-ink" : "text-ink-3 hover:text-ink-2")}>
            {t.label}
            {t.count !== undefined && <span className="num rounded-full bg-surface-2 px-1.5 text-xs text-ink-2">{t.count}</span>}
            {active && <motion.span layoutId="tab-underline" className="absolute inset-x-2 -bottom-px h-0.5 rounded-full bg-primary" />}
          </button>
        );
      })}
    </div>
  );
}
