"use client";

import { useCallback, useSyncExternalStore } from "react";

import { HOME_VIEW, stepsAfter, tabForClick, tabFromHash, type DelegateTab } from "@/lib/reach";

// Which Delegate view is open: the page itself (no #hash) or one job's view.
// A link's #hash picks it (AS_YOU_HREF, AS_ME_HREF, APPROVALS_HREF, …),
// including a link clicked while the page is already open: the app's own
// links change the address without a hashchange, so a click on one is read
// here too. Opening a view from the page adds it to history, so Back returns
// to the page; a reload or a shared link opens the same view. Going back to
// the page from a view opened that way steps back in history too, so the
// page isn't in history twice.

let current: DelegateTab | null = null;
// How many history entries the open view is past the page (stepsAfter).
let steps: number | null = null;
const listeners = new Set<() => void>();

function set(tab: DelegateTab) {
  if (tab === current) return;
  current = tab;
  listeners.forEach((fn) => fn());
}

function fromAddress() {
  const tab = tabFromHash(window.location.hash);
  // The address a click just opened (onClick saw it first) changes nothing.
  // Anything else (Back, Forward, a typed hash) leaves the count unknown.
  if (tab !== current) steps = tab === HOME_VIEW ? 0 : null;
  set(tab);
}

function onClick(event: MouseEvent) {
  const link = (event.target as Element | null)?.closest?.("a[href]") as HTMLAnchorElement | null;
  if (!link) return;
  const tab = tabForClick({
    button: event.button,
    modified: event.metaKey || event.ctrlKey || event.shiftKey || event.altKey,
    target: link.target,
    href: link.href,
    origin: window.location.origin,
  });
  if (tab) {
    steps = stepsAfter(steps, current ?? tabFromHash(window.location.hash), tab);
    set(tab);
  }
}

function subscribe(fn: () => void) {
  listeners.add(fn);
  if (listeners.size === 1) {
    current = tabFromHash(window.location.hash);
    steps = current === HOME_VIEW ? 0 : null;
    window.addEventListener("hashchange", fromAddress);
    window.addEventListener("popstate", fromAddress);
    document.addEventListener("click", onClick, true);
  }
  fn();
  return () => {
    listeners.delete(fn);
    if (listeners.size === 0) {
      current = null;
      steps = null;
      window.removeEventListener("hashchange", fromAddress);
      window.removeEventListener("popstate", fromAddress);
      document.removeEventListener("click", onClick, true);
    }
  };
}

function snapshot(): DelegateTab {
  return current ?? tabFromHash(window.location.hash);
}

export function useDelegateTab(): [DelegateTab, (tab: DelegateTab) => void] {
  const tab = useSyncExternalStore<DelegateTab>(subscribe, snapshot, () => HOME_VIEW);
  const pick = useCallback((next: DelegateTab) => {
    const from = tabFromHash(window.location.hash);
    if (next === HOME_VIEW && from !== HOME_VIEW && steps) {
      // The page is `steps` entries back: go back to it.
      window.history.go(-steps);
      return;
    }
    const url = next === HOME_VIEW ? window.location.pathname + window.location.search : `#${next}`;
    const push = from === HOME_VIEW && next !== HOME_VIEW;
    if (push) window.history.pushState(window.history.state, "", url);
    else window.history.replaceState(window.history.state, "", url);
    steps = stepsAfter(steps, from, next, !push);
    set(next);
  }, []);
  return [tab, pick];
}
