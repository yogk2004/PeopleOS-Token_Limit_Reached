import { AnimatePresence, motion } from "motion/react";
import { createContext, useCallback, useContext, useMemo, useRef, useState, type ReactNode } from "react";
import { cn } from "../lib/cn";
import type { Tone } from "./Badge";

interface ToastItem { id: number; tone: Tone; title: string; body?: string }
interface ToastApi { push: (t: Omit<ToastItem, "id">) => void; ok: (title: string, body?: string) => void; error: (title: string, body?: string) => void }

const ToastContext = createContext<ToastApi | null>(null);

const toneBar: Record<Tone, string> = {
  neutral: "bg-ink-3", primary: "bg-primary", accent: "bg-accent", ok: "bg-ok-500", warn: "bg-warn-500", danger: "bg-danger-500", info: "bg-info-500",
};

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([]);
  const seq = useRef(0);
  const push = useCallback((t: Omit<ToastItem, "id">) => {
    const id = ++seq.current;
    setItems((xs) => [...xs, { ...t, id }]);
    window.setTimeout(() => setItems((xs) => xs.filter((x) => x.id !== id)), 5000);
  }, []);
  const api = useMemo<ToastApi>(() => ({
    push,
    ok: (title, body) => push({ tone: "ok", title, body }),
    error: (title, body) => push({ tone: "danger", title, body }),
  }), [push]);
  return (
    <ToastContext.Provider value={api}>
      {children}
      <div className="pointer-events-none fixed right-4 bottom-4 z-[60] flex w-80 flex-col gap-2" aria-live="polite">
        <AnimatePresence>
          {items.map((t) => (
            <motion.div key={t.id} layout initial={{ opacity: 0, x: 24 }} animate={{ opacity: 1, x: 0 }} exit={{ opacity: 0, x: 24 }} className="surface pointer-events-auto flex gap-3 overflow-hidden p-3 shadow-pop">
              <span className={cn("w-1 shrink-0 rounded-full", toneBar[t.tone])} />
              <div className="min-w-0">
                <p className="text-sm font-semibold">{t.title}</p>
                {t.body && <p className="mt-0.5 text-xs text-ink-2">{t.body}</p>}
              </div>
            </motion.div>
          ))}
        </AnimatePresence>
      </div>
    </ToastContext.Provider>
  );
}

export function useToast(): ToastApi {
  const ctx = useContext(ToastContext);
  if (!ctx) throw new Error("useToast must be used inside ToastProvider");
  return ctx;
}
