// A text from the person's own phone, waiting on its card: the card reads
// like an email draft's (what they wrote, the reply as a text bubble with
// who it goes to, Edit the words myself, a tap to change its tone, "Tell me
// what to change…", the changed words marked with Undo, and Send).
import type { CardDetail } from "@/lib/cardDetails";

// The step a text card holds (take_the_lead._OWN_DEVICE_TOOLS).
export const TEXT_TOOL = "send_text";
// Its words' field (take_the_lead._EDITABLE).
export const TEXT_FIELD = "text";

// One tap each, said on the card as "Tell me what to change…" would be.
export const TEXT_TONES = ["Shorter", "Softer", "Warmer", "More direct", "More professional"];

// What came in from them, shown above the reply (card_details.THEY_WROTE,
// SINCE_THEN).
const QUOTED = new Set(["They wrote", "Since then"]);

export interface TextParts {
  // What they wrote, and anything newer, in the card's order.
  quotes: CardDetail[];
  // Who it reaches ("Curt Floener").
  to: string;
  // The words that go.
  message: string;
  // Anything else the step says (when it goes, why it waited), shown as is.
  rest: CardDetail[];
}

/** A text card's details split the way it shows them. */
export function textParts(details: readonly CardDetail[]): TextParts {
  const isTo = (d: CardDetail) => /^(\d+\. )?To$/.test(d.field);
  const isMessage = (d: CardDetail) => /^(\d+\. )?Message$/.test(d.field);
  const quotes = details.filter((d) => QUOTED.has(d.field));
  const to = details.find(isTo)?.value ?? "";
  const message = details.find(isMessage)?.value ?? "";
  const rest = details.filter((d) => !QUOTED.has(d.field) && !isTo(d) && !isMessage(d));
  return { quotes, to, message, rest };
}

/** Whether a card's details are one text's (a card of several shows each
 * step numbered, "1. To", and reads as a list, never as one draft). */
export function oneText(details: readonly CardDetail[]): boolean {
  return details.length > 0 && !details.some((d) => /^\d+\. /.test(d.field));
}

function sentences(text: string): string[] {
  return text
    .split(/(?<=[.!?])\s+|\n+/)
    .map((s) => s.trim())
    .filter(Boolean);
}

/** The sentences of `after` that `before` didn't have: what a change wrote,
 * for the card to mark lightly. */
export function changedSentences(before: string, after: string): string[] {
  if (before === after) return [];
  const had = new Set(sentences(before));
  return sentences(after).filter((s) => !had.has(s));
}
