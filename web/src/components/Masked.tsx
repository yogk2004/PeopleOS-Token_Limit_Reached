import { useState } from "react";
import { cn } from "../lib/cn";

/** A P3 field as the policy shows it: masked by default, last-4 when the role allows,
 *  full value only after a reveal with a stated purpose (which the API logs). */
export function MaskedValue({ last4, onReveal, label, className }: { last4?: string | null; onReveal?: (purpose: string) => Promise<string>; label: string; className?: string }) {
  const [full, setFull] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const reveal = async () => {
    if (!onReveal) return;
    const purpose = window.prompt(`Why do you need to see ${label}? This reason is logged.`);
    if (!purpose) return;
    setBusy(true);
    try {
      setFull(await onReveal(purpose));
    } finally {
      setBusy(false);
    }
  };
  return (
    <span className={cn("num inline-flex items-center gap-2", className)}>
      <span aria-label={full ? label : `${label}, masked`}>{full ?? (last4 ? `•••• ${last4}` : "••••••••")}</span>
      {onReveal && !full && (
        <button onClick={reveal} disabled={busy} className="text-xs font-semibold text-primary hover:underline disabled:opacity-50">
          {busy ? "…" : "reveal"}
        </button>
      )}
    </span>
  );
}
