import { AnimatePresence, motion } from "motion/react";
import { useEffect, type ReactNode } from "react";
import { cn } from "../lib/cn";
import { scaleIn, slideFromLeft, slideFromRight } from "../lib/motion";

interface OverlayProps {
  open: boolean;
  onClose: () => void;
  title: ReactNode;
  children: ReactNode;
  footer?: ReactNode;
  description?: ReactNode;
}

function useEscape(open: boolean, onClose: () => void) {
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);
}

export function Dialog({ open, onClose, title, description, children, footer }: OverlayProps) {
  useEscape(open, onClose);
  return (
    <AnimatePresence>
      {open && (
        <motion.div className="fixed inset-0 z-50 flex items-center justify-center p-4" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}>
          <div className="absolute inset-0 bg-sand-950/50 backdrop-blur-[2px]" onClick={onClose} aria-hidden />
          <motion.div role="dialog" aria-modal aria-label={typeof title === "string" ? title : undefined} variants={scaleIn} initial="hidden" animate="show" exit="exit" className="surface relative max-h-[calc(100dvh-2rem)] w-full max-w-lg overflow-y-auto p-5 shadow-pop sm:p-6">
            <h3 className="text-xl">{title}</h3>
            {description && <p className="mt-1 text-sm text-ink-2">{description}</p>}
            <div className="mt-4">{children}</div>
            {footer && <div className="mt-6 flex flex-wrap justify-end gap-2">{footer}</div>}
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}

export interface DrawerProps extends OverlayProps {
  wide?: boolean;
  /** which edge the sheet slides in from; the left side is the navigation drawer on small screens */
  side?: "left" | "right";
  /** an accessible name when the title is not plain text */
  label?: string;
}

export function Drawer({ open, onClose, title, description, children, footer, wide, side = "right", label }: DrawerProps) {
  useEscape(open, onClose);
  return (
    <AnimatePresence>
      {open && (
        <motion.div className="fixed inset-0 z-50" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}>
          <div className="absolute inset-0 bg-sand-950/40" onClick={onClose} aria-hidden />
          <motion.aside
            role="dialog"
            aria-modal
            aria-label={label ?? (typeof title === "string" ? title : undefined)}
            variants={side === "left" ? slideFromLeft : slideFromRight}
            initial="hidden"
            animate="show"
            exit="exit"
            className={cn("absolute inset-y-0 flex w-full flex-col bg-surface shadow-pop", side === "left" ? "left-0 max-w-xs" : "right-0", side === "right" && (wide ? "max-w-3xl" : "max-w-xl"))}
          >
            <header className="flex items-start justify-between gap-4 border-b border-line px-4 py-3 sm:px-6 sm:py-4">
              <div className="min-w-0">
                {typeof title === "string" ? <h3 className="text-xl">{title}</h3> : title}
                {description && <p className="mt-1 text-sm text-ink-2">{description}</p>}
              </div>
              <button onClick={onClose} aria-label="Close" className="flex size-11 shrink-0 items-center justify-center rounded-md text-ink-3 hover:bg-surface-2 hover:text-ink">×</button>
            </header>
            <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-4 py-4 sm:px-6">{children}</div>
            {footer && <footer className="flex flex-wrap justify-end gap-2 border-t border-line px-4 py-3 sm:px-6 sm:py-4">{footer}</footer>}
          </motion.aside>
        </motion.div>
      )}
    </AnimatePresence>
  );
}
