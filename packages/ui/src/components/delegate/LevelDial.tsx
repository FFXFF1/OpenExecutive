"use client";

import { useRef, useState, type KeyboardEvent, type ReactNode } from "react";

import { announceApprovals, LEVEL_ORDER, radioKeyTarget } from "@/lib/approvalsLevel";
import { setOutsideContent, type ApprovalsWeek, type OutsideContentMode, type OutsideContentSetting } from "@/lib/api";
import { APPROVALS_SENDS } from "@/lib/reach";

// The top of the Delegate page: When it asks you first, the Approvals level
// as a dial (Careful, Balanced, Hands-off). It saves the same setting as the
// sidebar's picker and the full card on the Approvals view
// (/executive/outside-content). Whoever can't change it sees where it
// stands. Under it, what the level did in the last 7 days, and links to the
// rest of how it decides (your rules, In training, Could go on its own, the
// AI line), all on the Approvals view.

const SHORT: Record<OutsideContentMode, string> = {
  ask: "Asks before anything goes out",
  outsiders: "Routine goes on its own, the rest asks",
  trust: "Everything goes on its own",
};

export function weekCounts(week: ApprovalsWeek | null | undefined): string | null {
  if (!week || (week.went === 0 && week.waited === 0)) return null;
  return `Last ${week.days} days: ${week.went} went on ${week.went === 1 ? "its" : "their"} own, ${week.waited} asked you first.`;
}

export default function LevelDial({
  setting,
  week,
  links,
}: {
  setting: OutsideContentSetting | null;
  week: ApprovalsWeek | null;
  links: ReactNode;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const mode = setting?.mode ?? null;
  const canChange = Boolean(setting?.can_change);
  const at = mode ? LEVEL_ORDER.indexOf(mode) : -1;

  const pick = async (next: OutsideContentMode) => {
    if (!setting || !canChange || busy || next === setting.mode) return;
    setBusy(true);
    setError(null);
    try {
      announceApprovals(await setOutsideContent(next));
    } catch (e) {
      setError(e instanceof Error ? e.message : "Couldn't save that. Try again.");
    } finally {
      setBusy(false);
    }
  };

  // A radio group's keys: one Tab stop (the level it's on), and the arrow
  // keys, Home and End pick the level next to it.
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  const move = (event: KeyboardEvent<HTMLDivElement>) => {
    if (!canChange) return;
    const to = radioKeyTarget(event.key, at < 0 ? 0 : at, LEVEL_ORDER.length);
    if (to < 0) return;
    event.preventDefault();
    // While a save runs the dial stays where it is, and keeps the focus.
    if (busy) return;
    refs.current[to]?.focus();
    void pick(LEVEL_ORDER[to]);
  };

  const counts = weekCounts(week);

  return (
    <section aria-labelledby="dial-label" className="rounded-2xl border border-line bg-surface-elevated p-5 sm:p-6">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <h2 id="dial-label" className="text-base sm:text-lg font-semibold text-fg">
          When it asks you first
        </h2>
        <span className="text-sm text-fg-muted">
          {canChange || !mode ? "One setting for every job" : "The account owner sets this"}
        </span>
      </div>

      <div className="relative mt-5">
        <div aria-hidden="true" className="absolute inset-x-2 top-0 h-2 rounded-full bg-accent/15">
          {at >= 0 && (
            <>
              <span
                className="absolute inset-y-0 left-0 rounded-full bg-accent transition-[width] duration-200"
                style={{ width: `${at * 50}%` }}
              />
              <span
                className="absolute top-1/2 h-5 w-5 -translate-x-1/2 -translate-y-1/2 rounded-full border-[3px] border-accent bg-surface-elevated transition-[left] duration-200"
                style={{ left: `${at * 50}%` }}
              />
            </>
          )}
        </div>
        <div role="radiogroup" aria-labelledby="dial-label" aria-busy={busy} onKeyDown={move} className="grid grid-cols-3 gap-2 pt-5">
          {LEVEL_ORDER.map((level, i) => {
            const on = level === mode;
            const align = i === 0 ? "items-start text-left" : i === 1 ? "items-center text-center" : "items-end text-right";
            return (
              <button
                key={level}
                ref={(el) => {
                  refs.current[i] = el;
                }}
                type="button"
                role="radio"
                aria-checked={on}
                tabIndex={on || (at < 0 && i === 0) ? 0 : -1}
                disabled={!canChange}
                aria-disabled={busy || undefined}
                onClick={() => void pick(level)}
                className={`flex min-w-0 flex-col gap-0.5 rounded-xl border px-2 py-2 sm:px-3 ${align} ${
                  on ? "border-accent/40 bg-surface" : "border-transparent"
                } ${canChange ? "cursor-pointer hover:bg-surface-hover" : "cursor-default"} disabled:opacity-100`}
              >
                <span className={`text-[15px] font-semibold ${on ? "text-accent" : "text-fg"}`}>
                  {APPROVALS_SENDS[level].label}
                </span>
                <span className="text-[12px] sm:text-[13px] leading-snug text-fg-muted">{SHORT[level]}</span>
              </button>
            );
          })}
        </div>
      </div>

      {counts && <p className="mt-3 text-sm text-fg">{counts}</p>}
      {error && <p className="mt-2 text-sm text-red-500">{error}</p>}
      <div className="mt-4 flex flex-wrap gap-x-4 gap-y-1 border-t border-line pt-3 text-sm">{links}</div>
    </section>
  );
}
