"use client";

import Link from "next/link";
import { useEffect, useMemo, useState, useSyncExternalStore } from "react";

import BrandMark from "@/components/BrandMark";
import ApprovalsChip from "@/components/shell/ApprovalsChip";
import Icon, { IconName } from "@/components/Icon";
import UserBadge from "@/components/UserBadge";
import { BetaTag } from "@/components/ui/BetaTag";
import { useWorkspace } from "@/components/workspace/WorkspaceContext";
import {
  buildDestinations,
  groupBySection,
  isDestinationActive,
  isAdvancedPath,
  isNavActive,
  NEW_CHAT_DESCRIPTION,
  SETTINGS_NAV_ITEM,
  type NavSectionKey,
} from "@/components/shell/navConfig";
import { CHATS_READ_EVENT, getReviewStats, getTexts, getUnreadChats, listMemoryChanges, listUnansweredQuestions, TEXTS_CHANGED_EVENT } from "@/lib/api";
import { MEMORY_VISITED_EVENT, readLastVisit, writeLastVisit } from "@/lib/memoryChanges";

/**
 * Wiring the chat home passes in. `/` keeps its state in memory (mode,
 * active session), so its entries are buttons that call back into the page;
 * everywhere else the same entries are links (`/?new=1`, `/?session=<id>`)
 * that the home page consumes on mount.
 */
export interface SidebarHomeControls {
  mode: "briefing" | "chat";
  activeSessionId?: string;
  onBriefing: () => void;
  onNewChat: () => void;
}

interface AppSidebarProps {
  pathname: string;
  open: boolean;
  onClose: () => void;
  /** Width at which the sidebar stops being a drawer and sits in the layout. */
  breakpoint: "md" | "lg";
  isOnboarded?: boolean;
  companyName?: string;
  home?: SidebarHomeControls;
}

// Full literal class strings per breakpoint so Tailwind keeps them in the build.
const ASIDE_CLASSES = {
  md: "w-64 md:w-56 md:top-0 md:relative md:translate-x-0 md:transition-none",
  lg: "w-64 lg:w-56 lg:top-0 lg:relative lg:translate-x-0 lg:transition-none",
} as const;
const HIDE_FROM = { md: "md:hidden", lg: "lg:hidden" } as const;

export default function AppSidebar({
  pathname,
  open,
  onClose,
  breakpoint,
  isOnboarded,
  companyName,
  home,
}: AppSidebarProps) {
  const { mode, role, hasDepartments } = useWorkspace();
  const [reviewBadge, setReviewBadge] = useState(0);

  // Knowledge badge: items waiting in its review queue plus the questions it
  // could not answer. Refetched on navigation so approving an item or
  // answering a question clears it once you move on, rather than only on a
  // full reload. Either count failing leaves it out.
  useEffect(() => {
    Promise.all([
      getReviewStats()
        .then((s) => s.pending + s.needs_revision)
        .catch(() => 0),
      listUnansweredQuestions()
        .then((q) => q.count)
        .catch(() => 0),
    ]).then(([review, questions]) => setReviewBadge(review + questions));
  }, [pathname]);

  const memoryNews = useMemoryNews(pathname);
  const chatsBadge = useUnreadChats(pathname);

  const destinations = buildDestinations({
    isOnboarded,
    reviewBadge,
    chatsBadge,
    mode,
    roleKind: role.role_kind,
    hasDepartments,
    textsEnabled: useTextsNav(),
  });
  const sections = groupBySection(destinations);
  const [folded, toggleFolded] = useFoldedSections();
  const newChatActive = home ? home.mode === "chat" && home.activeSessionId === undefined : false;

  return (
    <aside
      className={`
        fixed top-8 bottom-0 left-0 z-40 flex-shrink-0
        border-r border-line flex flex-col bg-surface-elevated
        transform transition-transform duration-200
        ${ASIDE_CLASSES[breakpoint]}
        ${open ? "translate-x-0" : "-translate-x-full"}
      `}
    >
      <div className="px-4 py-4 flex items-center justify-between flex-shrink-0">
        <SidebarEntry
          href={home ? undefined : "/"}
          onClick={home ? home.onBriefing : onClose}
          ariaLabel="Back to home"
          className="flex items-center gap-2.5 min-w-0 text-left text-fg cursor-pointer hover:opacity-80 transition-opacity"
        >
          <span className="flex-shrink-0">
            <BrandMark size="sm" />
          </span>
          <span className="min-w-0">
            <span className="block font-display text-[17px] font-extrabold tracking-tight truncate">Open Executive</span>
            {companyName && (
              <span className="block text-xs text-fg-muted truncate">{companyName}</span>
            )}
          </span>
        </SidebarEntry>
        <button
          type="button"
          aria-label="Close menu"
          onClick={onClose}
          className={`${HIDE_FROM[breakpoint]} min-h-touch min-w-touch flex items-center justify-center text-fg-muted hover:text-fg cursor-pointer rounded-lg hover:bg-surface-overlay transition-colors`}
        >
          <Icon name="close" size="w-5 h-5" />
        </button>
      </div>

      <div className="px-3 pb-2 flex-shrink-0">
        <SidebarEntry
          href={home ? undefined : "/?new=1"}
          onClick={home ? home.onNewChat : onClose}
          title={NEW_CHAT_DESCRIPTION}
          ariaCurrent={newChatActive}
          className="w-full h-11 rounded-xl bg-accent-strong text-white text-[15px] font-semibold flex items-center justify-center gap-2 shadow-sm hover:bg-accent-strong/90 transition-colors cursor-pointer"
        >
          <Icon name="plus" size="w-5 h-5" />
          New chat
        </SidebarEntry>
      </div>

      {/* The six places. Everything else is a tab inside one of them, or a
          tool on Settings. */}
      <nav aria-label="Main" className="flex-1 min-h-0 overflow-y-auto overscroll-contain px-3 py-2">
        <div className="space-y-2">
          {sections.map((section) => {
            const isActive = (d: (typeof destinations)[number]) =>
              d.key === "home" && home ? home.mode === "briefing" : isDestinationActive(d, pathname);
            // The heading holding the page you're on never folds it away.
            const holdsPage = section.items.some(isActive);
            const open = holdsPage || !folded.includes(section.key);
            const listId = `nav-section-${section.key}`;
            const rows = (
              <div id={listId} className="space-y-1">
                {section.items.map((d) => {
                  const isHome = d.key === "home";
                  return (
                    <NavRow
                      key={d.key}
                      href={isHome && home ? undefined : d.href}
                      onClick={isHome && home ? home.onBriefing : onClose}
                      label={d.label}
                      icon={d.icon}
                      description={d.description}
                      active={isActive(d)}
                      badge={d.badge}
                      beta={d.beta}
                      dot={d.key === "pulse" && memoryNews}
                    />
                  );
                })}
              </div>
            );
            // No heading (Home on top): its rows, always showing.
            if (!section.label) return <div key={section.key}>{rows}</div>;
            return (
              <div key={section.key}>
                <button
                  type="button"
                  onClick={() => toggleFolded(section.key)}
                  disabled={holdsPage}
                  aria-expanded={open}
                  aria-controls={listId}
                  className="w-full flex items-center gap-1.5 px-3 pt-2 pb-1 text-[11px] font-semibold uppercase tracking-wider text-fg-muted hover:text-fg disabled:hover:text-fg-muted cursor-pointer disabled:cursor-default"
                >
                  <span className="flex-1 text-left">{section.label}</span>
                  <Icon
                    name="chevron-right"
                    size="w-3.5 h-3.5"
                    className={`transition-transform ${open ? "rotate-90" : ""} ${holdsPage ? "opacity-0" : ""}`}
                  />
                </button>
                {open && rows}
              </div>
            );
          })}
        </div>
      </nav>

      <div className="px-3 pb-2 pt-2 border-t border-line flex-shrink-0">
        <ApprovalsChip onNavigate={onClose} />
        <NavRow
          href={SETTINGS_NAV_ITEM.href}
          onClick={onClose}
          label={SETTINGS_NAV_ITEM.label}
          icon={SETTINGS_NAV_ITEM.icon}
          description={SETTINGS_NAV_ITEM.description}
          active={isNavActive(SETTINGS_NAV_ITEM.href, pathname) || isAdvancedPath(pathname)}
        />
      </div>

      <UserBadge variant="sidebar" />
    </aside>
  );
}

// A link when `href` is given, otherwise a button — the chat home drives
// its in-page entries through callbacks, every other route through URLs.
function SidebarEntry({
  href,
  onClick,
  title,
  ariaLabel,
  ariaCurrent,
  className,
  children,
}: {
  href?: string;
  onClick: () => void;
  title?: string;
  ariaLabel?: string;
  ariaCurrent?: boolean;
  className: string;
  children: React.ReactNode;
}) {
  const current = ariaCurrent ? ("page" as const) : undefined;
  if (href) {
    return (
      <Link
        href={href}
        onClick={onClick}
        title={title}
        aria-label={ariaLabel}
        aria-current={current}
        className={className}
      >
        {children}
      </Link>
    );
  }
  return (
    <button
      type="button"
      onClick={onClick}
      title={title}
      aria-label={ariaLabel}
      aria-current={current}
      className={className}
    >
      {children}
    </button>
  );
}

function NavRow({
  href,
  onClick,
  label,
  icon,
  description,
  active,
  badge,
  beta,
  dot,
}: {
  href?: string;
  onClick: () => void;
  label: string;
  icon: IconName;
  /** Tooltip explaining the destination — shown via `title` on hover. */
  description?: string;
  active: boolean;
  badge?: number;
  /** Still new: a small "Beta" tag after the label. */
  beta?: boolean;
  /** Something new to see there (Memory, since the last visit). */
  dot?: boolean;
}) {
  const tone = active
    ? "bg-accent/10 text-accent font-semibold"
    : "text-fg-muted font-medium hover:text-fg hover:bg-surface-overlay";
  return (
    <SidebarEntry
      href={href}
      onClick={onClick}
      title={description}
      ariaCurrent={active}
      className={`w-full text-left px-3 h-11 rounded-xl flex items-center gap-3 text-[15px] transition-colors cursor-pointer ${tone}`}
    >
      <Icon name={icon} size="w-5 h-5" />
      <span className="flex-1 min-w-0 flex items-center gap-2">
        <span className="truncate">{label}</span>
        {beta && <BetaTag />}
      </span>
      {badge != null && badge > 0 && <Badge count={badge} />}
      {dot && (
        <span className="h-2 w-2 rounded-full bg-emerald-400" role="status" aria-label="New since your last visit" />
      )}
    </SidebarEntry>
  );
}

// Which sidebar headings this browser folded away.
const FOLDED_KEY = "oe.nav.folded";

// Every sidebar on the page reads the same saved value and hears a change.
const foldListeners = new Set<() => void>();

function savedFolded(): string {
  try {
    return window.localStorage.getItem(FOLDED_KEY) ?? "[]";
  } catch {
    return "[]";
  }
}

function useFoldedSections(): [NavSectionKey[], (key: NavSectionKey) => void] {
  const raw = useSyncExternalStore(
    (onChange) => {
      foldListeners.add(onChange);
      return () => foldListeners.delete(onChange);
    },
    savedFolded,
    // Before the page loads in the browser: every heading open.
    () => "[]",
  );
  const folded = useMemo<NavSectionKey[]>(() => {
    try {
      const saved: unknown = JSON.parse(raw);
      return Array.isArray(saved) ? saved.filter((k): k is NavSectionKey => typeof k === "string") : [];
    } catch {
      return [];
    }
  }, [raw]);
  const toggle = (key: NavSectionKey) => {
    const next = folded.includes(key) ? folded.filter((k) => k !== key) : [...folded, key];
    try {
      window.localStorage.setItem(FOLDED_KEY, JSON.stringify(next));
    } catch {
      // Storage is off: nothing to remember it in.
    }
    foldListeners.forEach((hear) => hear());
  };
  return [folded, toggle];
}

/** Whether Texts belongs in this person's menu: on for the company, set up
 * or not (the Texts page walks them through setup). Looked at once, then
 * again when they flip it. */
function useTextsNav(): boolean {
  const [on, setOn] = useState(false);
  const [flips, setFlips] = useState(0);
  useEffect(() => {
    const onFlip = () => setFlips((n) => n + 1);
    window.addEventListener(TEXTS_CHANGED_EVENT, onFlip);
    return () => window.removeEventListener(TEXTS_CHANGED_EVENT, onFlip);
  }, []);
  useEffect(() => {
    const ctl = new AbortController();
    getTexts(ctl.signal)
      .then((t) => setOn(Boolean(t?.available)))
      .catch(() => {});
    return () => ctl.abort();
  }, [flips]);
  return on;
}

/** Whether Memory has something new since it was last opened in this
 * browser: looked at on each move and every few minutes, cleared when
 * Memory is opened. The first time, the clock starts now. */
function useMemoryNews(pathname: string): boolean {
  const [news, setNews] = useState(false);
  const [visits, setVisits] = useState(0);
  const [tick, setTick] = useState(0);

  useEffect(() => {
    const onVisit = () => {
      setNews(false);
      setVisits((n) => n + 1);
    };
    window.addEventListener(MEMORY_VISITED_EVENT, onVisit);
    const timer = window.setInterval(() => setTick((n) => n + 1), 3 * 60_000);
    return () => {
      window.removeEventListener(MEMORY_VISITED_EVENT, onVisit);
      window.clearInterval(timer);
    };
  }, []);

  useEffect(() => {
    if (pathname.startsWith("/memories")) return;
    const since = readLastVisit();
    if (!since) {
      writeLastVisit(new Date().toISOString());
      return;
    }
    let cancelled = false;
    listMemoryChanges(since)
      .then((rows) => {
        if (!cancelled) setNews(Boolean(rows && rows.length > 0));
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [pathname, visits, tick]);

  // On Memory itself there is nothing to point at; the visit restarts the clock.
  return news && !pathname.startsWith("/memories");
}

// How often the Chats badge reads again while the page is in view: a report
// back lands in a chat with nothing else on the page changing.
const UNREAD_POLL_MS = 60_000;

/** The Chats badge: how many of the person's own chats have a reply they
 * haven't opened (a booked call's report, a turn that finished on its own).
 * Read on navigation, when a chat is opened, when the tab comes back into
 * view, and every minute while it is in view. A failed read keeps the last
 * count. */
function useUnreadChats(pathname: string): number {
  const [count, setCount] = useState(0);
  useEffect(() => {
    let live = true;
    const read = () => {
      if (document.hidden) return;
      getUnreadChats()
        .then((n) => {
          if (live) setCount(n);
        })
        .catch(() => {});
    };
    read();
    const timer = setInterval(read, UNREAD_POLL_MS);
    window.addEventListener(CHATS_READ_EVENT, read);
    document.addEventListener("visibilitychange", read);
    return () => {
      live = false;
      clearInterval(timer);
      window.removeEventListener(CHATS_READ_EVENT, read);
      document.removeEventListener("visibilitychange", read);
    };
  }, [pathname]);
  return count;
}

function Badge({ count }: { count: number }) {
  return (
    <span className="text-xs bg-amber-500 text-white rounded-full px-2 py-0.5 leading-none font-semibold">
      {count}
    </span>
  );
}
