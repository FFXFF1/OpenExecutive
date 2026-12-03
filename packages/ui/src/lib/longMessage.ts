// When a message someone sent (a pasted contract, a log, a long email) is
// long enough to fold in the chat: it shows its first few lines and a "Show
// all" that opens it in place. Display only: the whole text is what was sent,
// and Edit and copy still use all of it. No imports, so `npm test` can load it.

/** More lines than this folds the message. */
export const FOLD_LINES = 12;
/** More characters than this folds it too (one long paragraph with no breaks). */
export const FOLD_CHARS = 1200;

export interface LongMessage {
  /** Whether to fold it. */
  folds: boolean;
  /** Its line count, for "Show all 80 lines". */
  lines: number;
}

export function longMessage(text: string): LongMessage {
  const trimmed = text.trimEnd();
  const lines = trimmed ? trimmed.split(/\r\n|\r|\n/).length : 0;
  return { folds: lines > FOLD_LINES || trimmed.length > FOLD_CHARS, lines };
}

/** The button's words: the line count when the lines are what made it long. */
export function showAllLabel(m: LongMessage): string {
  return m.lines > FOLD_LINES ? `Show all ${m.lines.toLocaleString("en-US")} lines` : "Show all";
}
