// Swipe a held step's card left to skip it (SwipeToSkip). Only the gesture
// lives here: whether the step runs or waits is not touched, a swipe is the
// same Skip as the button.

// How far the finger moves before the gesture picks a direction.
export const LOCK_PX = 10;
// How long the "Skipped · Undo" bar stays before the skip is sent.
export const UNDO_MS = 5000;

export type SwipeAxis = "none" | "x" | "y";

// Which way a drag is going once it has moved far enough to tell. A drag
// that is mostly up or down is a scroll and the card leaves it alone.
export function swipeAxis(dx: number, dy: number): SwipeAxis {
  if (Math.abs(dx) < LOCK_PX && Math.abs(dy) < LOCK_PX) return "none";
  return Math.abs(dx) > Math.abs(dy) ? "x" : "y";
}

// The card's offset while dragging: it follows a left drag and barely moves
// right, so a right drag reads as "not this way".
export function swipeOffset(dx: number): number {
  return dx < 0 ? dx : Math.min(dx * 0.15, 24);
}

// A left drag past a third of the card (at least 80 px), or a quick flick,
// skips it.
export function swipeSkips(dx: number, width: number, msTaken: number): boolean {
  if (dx >= 0) return false;
  const far = -dx >= Math.max(80, width / 3);
  const flick = -dx >= 50 && msTaken > 0 && -dx / msTaken > 0.6;
  return far || flick;
}

// A drag that starts in (or inside) a text box or a link is the person
// typing, selecting or following it, not a swipe.
export const NOT_A_SWIPE = "a, input, textarea, select, [contenteditable='true'], [contenteditable='']";

export function startsSwipe(target: { closest(selector: string): unknown } | null): boolean {
  return target != null && target.closest(NOT_A_SWIPE) == null;
}
