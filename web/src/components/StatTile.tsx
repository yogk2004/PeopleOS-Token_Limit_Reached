import { motion } from "motion/react";
import type { ReactNode } from "react";
import { cn } from "../lib/cn";
import { fadeUp } from "../lib/motion";

export interface StatTileProps {
  label: ReactNode;
  value: ReactNode;
  unit?: ReactNode;
  delta?: { value: string; good?: boolean };
  hint?: ReactNode;
  measured?: boolean; // true: from real runs; false: an input or an estimate (shown honestly)
  className?: string;
}

export function StatTile({ label, value, unit, delta, hint, measured = true, className }: StatTileProps) {
  return (
    <motion.div variants={fadeUp} className={cn("surface flex min-w-0 flex-col gap-1 p-4", className)}>
      <div className="flex items-center justify-between gap-2">
        <span className="eyebrow">{label}</span>
        <span className={cn("rounded-full px-1.5 text-[10px] font-bold uppercase tracking-wider", measured ? "bg-ok-500/15 text-ok-700 dark:text-ok-500" : "bg-warn-500/20 text-warn-700 dark:text-warn-500")}>
          {measured ? "measured" : "input"}
        </span>
      </div>
      <div className="flex items-baseline gap-1.5">
        <span className="num min-w-0 break-words text-3xl font-semibold leading-none text-ink">{value}</span>
        {unit && <span className="text-sm text-ink-3">{unit}</span>}
      </div>
      <div className="flex items-center gap-2 text-xs text-ink-3">
        {delta && <span className={cn("num font-semibold", delta.good === false ? "text-danger-700" : "text-ok-700")}>{delta.value}</span>}
        {hint}
      </div>
    </motion.div>
  );
}
