import { type RefObject, useCallback } from "react";
import { fromEntry } from "@/lib/mainChatEntry";

// `fn`, made for chat entry `entry`: once a newer entry replaces the Chat it
// was given to, a call goes to `onStale` (or nowhere) instead (see
// fromEntry), since the replaced Chat may still finish a turn. `current` is
// advanced where the new entry starts, before it renders, so the new Chat's
// own mount effects (an auto-sent seed calls onTurnStart) count as current.
export function useEntryGuard<A extends unknown[]>(
  entry: number,
  current: RefObject<number>,
  fn: (...args: A) => void,
  onStale?: (...args: A) => void,
): (...args: A) => void {
  return useCallback(
    (...args: A) => fromEntry(entry, () => current.current, fn, onStale)(...args),
    [entry, current, fn, onStale],
  );
}
