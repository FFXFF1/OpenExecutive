"use client";

import { useId, type ReactNode } from "react";

import Icon, { type IconName } from "@/components/Icon";

// A card that folds to one line: icon, title, a one-line summary (the
// newest thing in it), a flag for what needs the person, a count, and a
// chevron. Tapping the line opens the full card in place. Used where a page
// is a stack of cards that each hold a list (Memory → What it knows), so the
// page reads as a short table of contents. Which ones are open is the page's
// (lib/useFolds.ts). The body stays mounted while folded, so it loads once.

export type FoldTone = "accent" | "amber" | "violet" | "emerald" | "neutral";

const ICON_TONE: Record<FoldTone, string> = {
  accent: "bg-accent/10 text-accent",
  amber: "bg-amber-500/15 text-amber-600 dark:text-amber-400",
  violet: "bg-violet-500/15 text-violet-700 dark:text-violet-300",
  emerald: "bg-emerald-500/15 text-emerald-700 dark:text-emerald-400",
  neutral: "bg-surface-overlay text-fg-muted",
};

const FLAG_TONE: Record<FoldTone, string> = {
  accent: "bg-accent/10 text-accent",
  amber: "bg-amber-500/15 text-amber-700 dark:text-amber-400",
  violet: "bg-violet-500/15 text-violet-700 dark:text-violet-300",
  emerald: "bg-emerald-500/15 text-emerald-700 dark:text-emerald-400",
  neutral: "bg-surface-overlay text-fg-muted",
};

export default function FoldCard({
  id,
  icon,
  tone = "accent",
  title,
  summary,
  flag,
  count,
  open,
  onToggle,
  children,
}: {
  /** The anchor a link can jump to (`#what-i-learned`). */
  id?: string;
  icon: IconName;
  tone?: FoldTone;
  title: string;
  /** One line under the title while folded: the newest thing, or what it is. */
  summary?: ReactNode;
  /** Something that needs the person ("3 to approve"); on phones it stands in for the count. */
  flag?: { text: string; tone?: FoldTone };
  /** "38 things"; on phones only the number shows. */
  count?: string;
  open: boolean;
  onToggle: () => void;
  children: ReactNode;
}) {
  const bodyId = useId();
  const number = count?.split(" ")[0];
  return (
    <section id={id} className="rounded-2xl border border-line bg-surface-elevated min-w-0 scroll-mt-20 overflow-hidden">
      {/* The disclosure pattern: the button sits in a heading, so the page
          can still be read heading by heading. */}
      <h2 className="m-0 text-base font-normal">
        <button
          type="button"
          aria-expanded={open}
          aria-controls={bodyId}
          onClick={onToggle}
          className="flex w-full items-center gap-3 sm:gap-4 px-4 sm:px-5 py-3.5 sm:py-4 text-left hover:bg-surface-overlay/60 transition-colors"
        >
          <span className={`flex h-9 w-9 flex-none items-center justify-center rounded-xl ${ICON_TONE[tone]}`} aria-hidden="true">
            <Icon name={icon} size="w-5 h-5" />
          </span>
          <span className="min-w-0 flex-1">
            <span className="block text-base font-semibold text-fg">{title}</span>
            {summary && <span className="mt-0.5 block truncate text-sm text-fg-muted">{summary}</span>}
          </span>
          {flag && (
            <span className={`shrink-0 rounded-full px-2.5 py-0.5 text-xs font-semibold whitespace-nowrap ${FLAG_TONE[flag.tone ?? "amber"]}`}>
              {flag.text}
            </span>
          )}
          {count && (
            <span
              className={`shrink-0 rounded-full bg-surface-overlay px-2.5 py-0.5 text-xs font-semibold text-fg-muted whitespace-nowrap ${flag ? "hidden sm:inline" : ""}`}
            >
              <span className="sm:hidden">{number}</span>
              <span className="hidden sm:inline">{count}</span>
            </span>
          )}
          <Icon
            name="chevron-right"
            size="w-4 h-4"
            className={`flex-none text-fg-subtle transition-transform ${open ? "rotate-90" : ""}`}
          />
        </button>
      </h2>
      {/* Kept mounted while folded: what it loaded (and anything opened
          inside it) stays, and aria-controls always names an element. */}
      <div id={bodyId} hidden={!open} className="border-t border-line px-4 sm:px-6 pb-5 pt-1">
        {children}
      </div>
    </section>
  );
}
