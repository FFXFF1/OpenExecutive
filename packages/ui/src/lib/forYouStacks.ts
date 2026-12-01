// Home's For you, stacked by kind: the first item (the most urgent) stays a
// full card; after it, the texts and emails waiting on you sit in one short
// stack per kind, one line each (components/briefing/ForYouStack.tsx).
// Anything else stays a full card where it was. Layout only: what each row's
// Skip and Do it do is what its own card's buttons do. Pure, so it is tested
// without a page (scripts/forYouStacks.test.mjs).

export type StackKind = "text" | "email";

/** A stack's heading and the page that lists all of that kind. */
export const STACK_WORDS: Record<StackKind, { title: string; open: string; href: string }> = {
  text: { title: "Texts", open: "Open Texts", href: "/texts" },
  email: { title: "Email", open: "Open Email", href: "/delegate#as-you" },
};

export type Stacked<T> =
  | { type: "item"; item: T }
  | { type: "stack"; kind: StackKind; items: T[] };

/** The queue as For you lays it out. A stack stands where its first item
 *  was; a kind with only one item after the first card stays a full card,
 *  since a stack of one saves nothing. Order within a stack is the queue's. */
export function stackByKind<T extends { stack?: StackKind | "" | null }>(queue: T[]): Stacked<T>[] {
  if (queue.length === 0) return [];
  const [first, ...rest] = queue;
  const byKind = new Map<StackKind, T[]>();
  for (const item of rest) {
    if (!item.stack) continue;
    byKind.set(item.stack, [...(byKind.get(item.stack) ?? []), item]);
  }
  const out: Stacked<T>[] = [{ type: "item", item: first }];
  const placed = new Set<StackKind>();
  for (const item of rest) {
    const kind = item.stack || null;
    const group = kind ? byKind.get(kind) ?? [] : [];
    if (!kind || group.length < 2) {
      out.push({ type: "item", item });
    } else if (!placed.has(kind)) {
      placed.add(kind);
      out.push({ type: "stack", kind, items: group });
    }
  }
  return out;
}

/** The heading's count: "(3)". */
export function stackCount(n: number): string {
  return `(${n})`;
}

/** The line under a held text's or email's row: the words it would send. */
export function saysLine(says: string): string {
  const s = says.trim();
  return s ? `I'll send: ${s}` : "";
}
