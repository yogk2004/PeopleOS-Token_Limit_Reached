/** Motion presets: one easing, three durations, and variants shared by every component. */
import type { Transition, Variants } from "motion/react";

export const ease: [number, number, number, number] = [0.22, 1, 0.36, 1];

export const durations = { fast: 0.14, base: 0.24, slow: 0.42 } as const;

export const spring: Transition = { type: "spring", stiffness: 420, damping: 34, mass: 0.8 };

export const fadeUp: Variants = {
  hidden: { opacity: 0, y: 8 },
  show: { opacity: 1, y: 0, transition: { duration: durations.base, ease } },
  exit: { opacity: 0, y: -6, transition: { duration: durations.fast, ease } },
};

export const stagger = (delay = 0.04): Variants => ({
  hidden: {},
  show: { transition: { staggerChildren: delay, delayChildren: 0.02 } },
});

export const scaleIn: Variants = {
  hidden: { opacity: 0, scale: 0.96 },
  show: { opacity: 1, scale: 1, transition: spring },
  exit: { opacity: 0, scale: 0.98, transition: { duration: durations.fast, ease } },
};

export const slideFromRight: Variants = {
  hidden: { x: 24, opacity: 0 },
  show: { x: 0, opacity: 1, transition: { duration: durations.slow, ease } },
  exit: { x: 24, opacity: 0, transition: { duration: durations.base, ease } },
};

export const slideFromLeft: Variants = {
  hidden: { x: -24, opacity: 0 },
  show: { x: 0, opacity: 1, transition: { duration: durations.slow, ease } },
  exit: { x: -24, opacity: 0, transition: { duration: durations.base, ease } },
};
