import { useState } from "react";
import { Button } from "./Button";
import { Dialog } from "./Dialog";
import { Select, Textarea } from "./Field";
import { cn } from "../lib/cn";

/** A P3 field as the policy shows it: hidden for roles that may not see it at all, masked by
 *  default, last-4 when the role allows, full value only after a reveal with a stated purpose
 *  (which the API logs against the person and the step). */
export function MaskedValue({ last4, hidden, onReveal, steps, label, className }: {
  last4?: string | null;
  hidden?: boolean;
  onReveal?: (purpose: string, step: string) => Promise<string>;
  steps?: string[];
  label: string;
  className?: string;
}) {
  const [full, setFull] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  const [purpose, setPurpose] = useState("");
  const [step, setStep] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const needsStep = !!steps && steps.length > 0 && !steps.includes("any");
  const reveal = async () => {
    if (!onReveal) return;
    if (purpose.trim().length < 8) { setError("Say why in a sentence; it is logged."); return; }
    if (needsStep && !step) { setError("Pick the step that needs this field."); return; }
    setBusy(true); setError(null);
    try {
      setFull(await onReveal(purpose.trim(), needsStep ? step : ""));
      setOpen(false);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Reveal refused");
    } finally {
      setBusy(false);
    }
  };
  if (hidden) return <span className={cn("text-xs text-ink-3", className)} aria-label={`${label}, hidden for your role`}>hidden for your role</span>;
  return (
    <span className={cn("num inline-flex items-center gap-2", className)}>
      <span aria-label={full ? label : `${label}, masked`}>{full ?? (last4 ? `•••• ${last4}` : "••••••••")}</span>
      {full && <span className="font-sans text-[10px] font-semibold uppercase tracking-wide text-warn-700">revealed · logged</span>}
      {onReveal && !full && (
        <button onClick={() => setOpen(true)} className="font-sans text-xs font-semibold text-primary hover:underline">reveal</button>
      )}
      <Dialog open={open} onClose={() => setOpen(false)} title={`Reveal ${label}`} description="The purpose and your name go into the reveal log and the audit chain. Reveal only what the step in front of you needs."
        footer={<><Button variant="secondary" onClick={() => setOpen(false)}>Cancel</Button><Button onClick={() => void reveal()} loading={busy}>Reveal and log</Button></>}>
        <div className="space-y-3">
          <Textarea label="Purpose" value={purpose} onChange={(e) => setPurpose(e.target.value)} rows={3} placeholder="e.g. final settlement transfer for the exit run" required />
          {needsStep && <Select label="Step that needs it" value={step} onChange={(e) => setStep(e.target.value)} options={[{ value: "", label: "Choose a step" }, ...(steps ?? []).map((s) => ({ value: s, label: s }))]} required />}
          {error && <p role="alert" className="text-sm text-danger-700">{error}</p>}
        </div>
      </Dialog>
    </span>
  );
}
