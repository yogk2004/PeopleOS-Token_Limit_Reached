import { motion } from "motion/react";
import { Activity, BookOpen, Briefcase, CalendarDays, ChevronDown, Cpu, DoorOpen, Eye, Inbox, LayoutDashboard, LogOut, Menu, MessageSquare, Moon, Palette, Power, ScrollText, ShieldCheck, Sun, UserPlus, Users } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router";
import { type Me } from "../lib/api";
import { useAuth } from "../lib/auth";
import { cn } from "../lib/cn";
import { badgeText, useInbox } from "../lib/inbox";
import { useTheme } from "../lib/theme";
import { Badge } from "./Badge";
import { Drawer } from "./Dialog";
import { docsBase } from "./DocsLink";

interface NavItem { to: string; label: string; icon: ReactNode; roles?: string[]; soon?: boolean }

export const NAV: NavItem[] = [
  { to: "/", label: "Inbox", icon: <Inbox size={18} /> },
  { to: "/chat", label: "Chat", icon: <MessageSquare size={18} /> },
  { to: "/leave", label: "Leave", icon: <CalendarDays size={18} /> },
  { to: "/onboarding", label: "Onboarding", icon: <UserPlus size={18} /> },
  { to: "/exit", label: "Resignation & exit", icon: <DoorOpen size={18} /> },
  { to: "/runs", label: "Runs", icon: <Activity size={18} /> },
  { to: "/dashboard", label: "Dashboard", icon: <LayoutDashboard size={18} />, roles: ["hr_head", "hr_ops", "compliance", "it_owner", "finance_owner"] },
  { to: "/policies", label: "Policies", icon: <ScrollText size={18} />, roles: ["compliance", "hr_head", "hr_ops", "finance_owner", "it_owner"] },
  { to: "/hiring", label: "Hiring", icon: <Briefcase size={18} />, roles: ["recruiter", "hr_ops", "hr_head", "compliance"] },
  { to: "/people", label: "People", icon: <Users size={18} /> },
  { to: "/access", label: "Access & visibility", icon: <ShieldCheck size={18} /> },
  { to: "/controls", label: "Controls", icon: <Power size={18} />, roles: ["hr_head", "it_head", "it_owner", "admin_owner", "finance_owner", "compliance"] },
  { to: "/model-inputs", label: "Model inputs", icon: <Eye size={18} />, roles: ["hr_head", "hr_ops", "compliance", "it_head"] },
  { to: "/models", label: "Models", icon: <Cpu size={18} />, roles: ["hr_head", "it_head", "compliance"] },
  { to: "/design-system", label: "Design system", icon: <Palette size={18} /> },
];

export function Logo({ compact }: { compact?: boolean }) {
  return (
    <div className="flex items-center gap-2.5">
      <img src="/favicon.svg" alt="" width={28} height={28} className="rounded-md" />
      {!compact && (
        <span className="font-display text-lg font-semibold tracking-tight text-ink">
          TBO <span className="text-primary">PeopleOS</span>
        </span>
      )}
    </div>
  );
}

export function ThemeToggle({ withLabel }: { withLabel?: boolean }) {
  const { theme, toggle } = useTheme();
  const label = `Switch to ${theme === "dark" ? "light" : "dark"} theme`;
  return (
    <button onClick={toggle} aria-label={label} className={cn("flex min-h-11 items-center justify-center gap-2 rounded-md text-ink-2 hover:bg-surface-2 hover:text-ink", withLabel ? "px-3 text-sm font-semibold" : "size-11")}>
      {theme === "dark" ? <Sun size={18} /> : <Moon size={18} />}
      {withLabel && (theme === "dark" ? "Light theme" : "Dark theme")}
    </button>
  );
}

/** The Docs menu in the shell: the public documents, newest reader first. */
export const DOCS_MENU = [
  { file: "INDEX.md", label: "Documentation index" },
  { file: "USER_GUIDE.md", label: "User guide" },
  { file: "DEVELOPER_GUIDE.md", label: "Developer guide" },
  { file: "ARCHITECTURE.md", label: "Architecture" },
  { file: "SECURITY_AND_PRIVACY.md", label: "Security and privacy" },
  { file: "MEASUREMENT.md", label: "Measurement" },
  { file: "OPERATIONS.md", label: "Operations" },
  { file: "MODELS.md", label: "Models" },
  { file: "HARDWARE_PROFILES.md", label: "Hardware profiles" },
  { file: "RISKS.md", label: "Risks" },
];

/** Which navigation entries a signed-in person sees. */
export function navFor(me: Me | null): NavItem[] {
  const roles = new Set(me?.roles ?? []);
  return NAV.filter((n) => !n.roles || n.roles.some((r) => roles.has(r)));
}

/**
 * The unread count beside "Inbox": bold pill, capped at 99+. It is hidden from the accessibility
 * tree so the link keeps its plain name "Inbox"; the count is spoken through the link's title.
 */
export function UnreadBadge({ count, compact }: { count: number; compact?: boolean }) {
  if (count <= 0) return null;
  return (
    <span
      data-testid="inbox-unread"
      aria-hidden
      className={cn("num inline-flex items-center justify-center rounded-full bg-primary font-bold text-sand-0", compact ? "absolute -right-0.5 -top-0.5 h-4 min-w-4 px-1 text-[10px]" : "h-5 min-w-5 px-1.5 text-xs")}
    >
      {badgeText(count)}
    </span>
  );
}

function inboxTitle(unread: number): string | undefined {
  return unread > 0 ? `${unread} unread` : undefined;
}

export function NavList({ items, onNavigate }: { items: NavItem[]; onNavigate?: () => void }) {
  const { summary } = useInbox();
  const unread = summary?.unread ?? 0;
  return (
    <ul className="flex flex-col gap-0.5">
      {items.map((n) => (
        <li key={n.to}>
          <NavLink
            to={n.to}
            end={n.to === "/"}
            onClick={onNavigate}
            title={n.to === "/" ? inboxTitle(unread) : undefined}
            className={({ isActive }) => cn("flex min-h-11 items-center gap-3 rounded-md px-3 py-2 text-sm font-semibold transition-colors", isActive ? "bg-primary-soft text-ink" : "text-ink-2 hover:bg-surface-2 hover:text-ink")}
          >
            {n.icon}
            <span className="flex-1">{n.label}</span>
            {n.to === "/" && <UnreadBadge count={unread} />}
            {n.soon && <Badge tone="neutral" className="text-[10px]">phase 6+</Badge>}
          </NavLink>
        </li>
      ))}
    </ul>
  );
}

/** The icon-only navigation of the tablet rail; the label is the tooltip and the accessible name. */
function RailNav({ items }: { items: NavItem[] }) {
  const { summary } = useInbox();
  const unread = summary?.unread ?? 0;
  return (
    <ul className="flex flex-col items-center gap-1">
      {items.map((n) => (
        <li key={n.to}>
          <NavLink
            to={n.to}
            end={n.to === "/"}
            title={n.to === "/" && unread > 0 ? `Inbox (${badgeText(unread)} unread)` : n.label}
            aria-label={n.label}
            className={({ isActive }) => cn("relative flex size-11 items-center justify-center rounded-md transition-colors", isActive ? "bg-primary-soft text-ink" : "text-ink-2 hover:bg-surface-2 hover:text-ink")}
          >
            {n.icon}
            {n.to === "/" && <UnreadBadge count={unread} compact />}
          </NavLink>
        </li>
      ))}
    </ul>
  );
}

export function DocsMenu({ docs }: { docs: string }) {
  return (
    <details className="group rounded-md text-sm text-ink-2">
      <summary className="flex min-h-11 cursor-pointer list-none items-center gap-3 rounded-md px-3 py-2 hover:bg-surface-2 hover:text-ink" title="Documentation (opens on GitHub or the local docs folder)">
        <BookOpen size={18} /> <span className="flex-1">Docs</span>
        <ChevronDown size={14} className="transition-transform group-open:rotate-180" />
      </summary>
      <ul className="mt-1 flex max-h-56 flex-col gap-0.5 overflow-y-auto pl-9 text-xs">
        {DOCS_MENU.map((d) => (
          <li key={d.file}>
            <a href={`${docs}/${d.file}`} target="_blank" rel="noreferrer" className="block rounded px-2 py-1.5 hover:bg-surface-2 hover:text-ink" title={`Opens docs/${d.file}`}>{d.label}</a>
          </li>
        ))}
      </ul>
    </details>
  );
}

/** The signed-in person and their role chips; pinned at the foot of the sidebar so it is always visible. */
export function AccountCard({ me, className }: { me: Me | null; className?: string }) {
  return (
    <div className={cn("rounded-md bg-surface-2 p-3 text-xs", className)} data-testid="account-card">
      <div className="truncate font-semibold text-ink">{me?.name}</div>
      <div className="mt-1 flex flex-wrap gap-1">
        {(me?.roles ?? []).map((r) => <Badge key={r} tone="primary" className="text-[10px]">{r}</Badge>)}
      </div>
    </div>
  );
}

export function useDocsBase(): string {
  const [docs, setDocs] = useState("/docs");
  useEffect(() => { void docsBase().then(setDocs); }, []);
  return docs;
}

function initials(name: string | undefined): string {
  return (name ?? "").split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0]?.toUpperCase() ?? "").join("") || "·";
}

/**
 * The shell is exactly one viewport tall and never scrolls itself: the header and the sidebar stay
 * put, the sidebar's navigation scrolls between a fixed logo and a pinned footer (Docs menu and the
 * account card), and the content pane (<main>) is the only thing that scrolls on a page.
 *
 * Three widths: from 1024 px the full sidebar; between 768 and 1023 px an icon rail whose Docs and
 * account buttons open the menu drawer; under 768 px a top bar whose hamburger opens the same
 * drawer (navigation, Docs, account card, theme, sign out).
 */
export function AppShell() {
  const { me, logout } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const docs = useDocsBase();
  const items = navFor(me);
  const [menu, setMenu] = useState(false);
  useEffect(() => { setMenu(false); }, [location.pathname]);
  const signOut = () => { setMenu(false); logout(); navigate("/login"); };
  return (
    <div className="flex h-dvh overflow-hidden">
      <aside className="hidden w-60 shrink-0 flex-col border-r border-line bg-surface lg:flex" aria-label="Sidebar">
        <div className="shrink-0 px-5 pt-4 pb-2"><Logo /></div>
        <nav className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-3 py-3" aria-label="Main">
          <NavList items={items} />
        </nav>
        <div className="flex shrink-0 flex-col gap-2 border-t border-line px-3 py-3" data-testid="sidebar-footer">
          <DocsMenu docs={docs} />
          <AccountCard me={me} />
        </div>
      </aside>
      <aside className="hidden w-16 shrink-0 flex-col items-center border-r border-line bg-surface md:flex lg:hidden" aria-label="Sidebar">
        <div className="shrink-0 py-4"><Logo compact /></div>
        <nav className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-2 py-2" aria-label="Main">
          <RailNav items={items} />
        </nav>
        <div className="flex shrink-0 flex-col items-center gap-1 border-t border-line py-3">
          <button type="button" onClick={() => setMenu(true)} title="Docs" aria-label="Docs" className="flex size-11 items-center justify-center rounded-md text-ink-2 hover:bg-surface-2 hover:text-ink"><BookOpen size={18} /></button>
          <button type="button" onClick={() => setMenu(true)} title={me?.name} aria-label="Account" className="flex size-11 items-center justify-center rounded-full bg-primary-soft text-xs font-bold text-ink hover:brightness-95">{initials(me?.name)}</button>
        </div>
      </aside>
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-14 shrink-0 items-center justify-between gap-2 border-b border-line bg-surface/80 px-2 backdrop-blur md:px-6">
          <div className="flex items-center gap-1 md:hidden">
            <button type="button" onClick={() => setMenu(true)} aria-label="Open menu" className="flex size-11 items-center justify-center rounded-md text-ink-2 hover:bg-surface-2 hover:text-ink"><Menu size={20} /></button>
            <Logo compact />
          </div>
          <div className="hidden truncate text-sm text-ink-3 lg:block">Every agent action passes the policy check. Reserved decisions wait for a named human.</div>
          <div className="hidden shrink-0 items-center gap-1 md:flex">
            <ThemeToggle />
            <button onClick={signOut} className="flex min-h-11 items-center gap-2 rounded-md px-3 py-2 text-sm font-semibold text-ink-2 hover:bg-surface-2 hover:text-ink">
              <LogOut size={16} /> Sign out
            </button>
          </div>
          <div className="md:hidden"><ThemeToggle /></div>
        </header>
        <motion.main initial={{ opacity: 0 }} animate={{ opacity: 1 }} transition={{ duration: 0.2 }} className="relative min-h-0 flex-1 overflow-y-auto overscroll-contain px-4 py-6 md:px-8">
          <Outlet />
        </motion.main>
      </div>
      <Drawer open={menu} onClose={() => setMenu(false)} side="left" title={<Logo />} label="Menu">
        <nav aria-label="Menu"><NavList items={items} onNavigate={() => setMenu(false)} /></nav>
        <div className="mt-4 border-t border-line pt-3"><DocsMenu docs={docs} /></div>
        <AccountCard me={me} className="mt-3" />
        <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-line pt-3">
          <ThemeToggle withLabel />
          <button onClick={signOut} className="flex min-h-11 items-center gap-2 rounded-md px-3 py-2 text-sm font-semibold text-ink-2 hover:bg-surface-2 hover:text-ink">
            <LogOut size={16} /> Sign out
          </button>
        </div>
      </Drawer>
    </div>
  );
}

export function PageHeader({ title, eyebrow, lead, actions }: { title: ReactNode; eyebrow?: ReactNode; lead?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="mb-6 flex flex-wrap items-end justify-between gap-4">
      <div className="min-w-0 max-w-2xl">
        {eyebrow && <div className="eyebrow mb-1">{eyebrow}</div>}
        <h1 className="break-words">{title}</h1>
        {lead && <p className="mt-2 text-ink-2">{lead}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  );
}
