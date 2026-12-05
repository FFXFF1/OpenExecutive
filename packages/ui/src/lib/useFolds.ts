"use client";

import { useCallback, useMemo, useSyncExternalStore } from "react";

import { parseOpen, setAllOpen, toggleOpen } from "./folds";

// Which FoldCards on a page are open, kept in this browser's localStorage
// under the page's key. The server render (and so the first paint) has every
// section closed; the stored state follows on hydration. When storage is
// blocked it still opens and closes, it just isn't remembered.

const CHANGED = "oe-folds-changed";
const fallback = new Map<string, string>();

function read(key: string): string | null {
  // A value that couldn't be stored wins, so a fold still opens when only
  // setItem throws (a full store, some private modes).
  const kept = fallback.get(key);
  if (kept !== undefined) return kept;
  try {
    return window.localStorage.getItem(key);
  } catch {
    return fallback.get(key) ?? null;
  }
}

function write(key: string, value: string) {
  try {
    window.localStorage.setItem(key, value);
    fallback.delete(key);
  } catch {
    fallback.set(key, value);
  }
  window.dispatchEvent(new Event(CHANGED));
}

function subscribe(onChange: () => void) {
  window.addEventListener("storage", onChange);
  window.addEventListener(CHANGED, onChange);
  return () => {
    window.removeEventListener("storage", onChange);
    window.removeEventListener(CHANGED, onChange);
  };
}

export function useFolds(storageKey: string) {
  const raw = useSyncExternalStore(
    subscribe,
    () => read(storageKey),
    () => null,
  );
  const open = useMemo(() => parseOpen(raw), [raw]);
  const save = useCallback((next: string[]) => write(storageKey, JSON.stringify(next)), [storageKey]);

  return {
    isOpen: (id: string) => open.includes(id),
    toggle: (id: string) => save(toggleOpen(open, id)),
    /** Opens one (a link to a section), leaving the rest as they are. */
    reveal: (id: string) => {
      if (!open.includes(id)) save([...open, id]);
    },
    setAll: (ids: readonly string[], value: boolean) => save(setAllOpen(ids, value)),
    /** Whether any of these (the folds on the page now) is open. */
    anyOpen: (ids: readonly string[]) => ids.some((id) => open.includes(id)),
  };
}
