import { motion } from "motion/react";
import { cn } from "../lib/cn";

/** A confidence reading against its threshold. Says whether it was calibrated (measured) or raw. */
export function ConfidenceMeter({ value, threshold, calibrated, className }: { value: number; threshold: number; calibrated?: boolean; className?: string }) {
  const pct = Math.round(Math.min(Math.max(value, 0), 1) * 100);
  const pass = value >= threshold;
  return (
    <div className={cn("flex flex-col gap-1", className)}>
      <div className="flex items-center justify-between text-xs">
        <span className="font-semibold text-ink">
          Confidence <span className="num">{pct}%</span>
        </span>
        <span className="text-ink-3">
          gate <span className="num">{Math.round(threshold * 100)}%</span> · {calibrated ? "calibrated" : "uncalibrated (model's own number)"}
        </span>
      </div>
      <div className="relative h-2 overflow-hidden rounded-full bg-surface-2" role="meter" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}>
        <motion.div initial={{ width: 0 }} animate={{ width: `${pct}%` }} transition={{ duration: 0.6, ease: [0.22, 1, 0.36, 1] }} className={cn("h-full rounded-full", pass ? "bg-ok-500" : "bg-warn-500")} />
        <span aria-hidden className="absolute inset-y-0 w-0.5 bg-ink" style={{ left: `${Math.round(threshold * 100)}%` }} />
      </div>
    </div>
  );
}
