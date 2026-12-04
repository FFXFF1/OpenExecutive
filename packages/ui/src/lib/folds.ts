// Sections that fold to one line (FoldCard): which ones a person left open,
// kept in this browser so the page comes back the way they left it. Closed
// is the default, so a long page opens short. Pure helpers, so they can be
// tested without a DOM; useFolds wraps them for a page.

/** The ids stored under a page's key, or none when nothing (or junk) is there. */
export function parseOpen(raw: string | null | undefined): string[] {
  if (!raw) return [];
  try {
    const value: unknown = JSON.parse(raw);
    return Array.isArray(value) ? value.filter((v): v is string => typeof v === "string") : [];
  } catch {
    return [];
  }
}

/** `open` with `id` flipped, in a stable order. */
export function toggleOpen(open: readonly string[], id: string): string[] {
  return open.includes(id) ? open.filter((x) => x !== id) : [...open, id];
}

/** Every id open, or none: what "Open all" / "Close all" does. */
export function setAllOpen(ids: readonly string[], open: boolean): string[] {
  return open ? [...ids] : [];
}

/** "1 lesson" / "14 lessons". */
export function countLabel(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

/** Whether About you goes inside a fold: only on a page that folds it, and
 *  not when what you said couldn't be read (null), when the card may have
 *  nothing to show and so keeps its own title and frame. */
export function foldsAboutYou(pageFolds: boolean, notes: readonly unknown[] | null | undefined): boolean {
  return pageFolds && notes !== null;
}
