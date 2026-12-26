import { motion } from "motion/react";
import type { ReactNode } from "react";
import { cn } from "../lib/cn";
import { fadeUp } from "../lib/motion";

export interface CardProps {
  title?: ReactNode;
  eyebrow?: ReactNode;
  actions?: ReactNode;
  children?: ReactNode;
  className?: string;
  padded?: boolean;
  animate?: boolean;
}

export function Card({ title, eyebrow, actions, children, className, padded = true, animate = true }: CardProps) {
  const Wrapper = animate ? motion.section : "section";
  const motionProps = animate ? { variants: fadeUp, initial: "hidden", animate: "show" } : {};
  return (
    <Wrapper className={cn("surface", padded && "p-5", className)} {...(motionProps as object)}>
      {(title || actions || eyebrow) && (
        <header className={cn("flex items-start justify-between gap-4", padded ? "mb-4" : "p-5 pb-0 mb-2")}>
          <div className="min-w-0">
            {eyebrow && <div className="eyebrow mb-1">{eyebrow}</div>}
            {title && <h3 className="text-lg leading-tight">{title}</h3>}
          </div>
          {actions && <div className="flex shrink-0 items-center gap-2">{actions}</div>}
        </header>
      )}
      {children}
    </Wrapper>
  );
}
