// The words on a card's buttons, the same on every card. Yes is the step's
// own verb where it has a plain one ("Send", "Call", "Open it"), else
// "Do it"; no is always "Skip". "Got it" is only for a card that is just to
// know, and "Snooze" is the only one that comes back. The server says a
// held step's yes word (`yes` on its served payload,
// orchestrator/card_details.py `yes_word`).

export const YES = "Do it";
export const NO = "Skip";

/** A held step's yes word as the server said it, else "Do it". */
export function yesWord(value: unknown): string {
  return typeof value === "string" && value.trim() ? value.trim() : YES;
}

/** The yes button of a card holding `n` picked things: "Do it", "Do all 3". */
export function yesFor(n: number, all = true): string {
  if (n <= 1) return YES;
  return all ? `Do all ${n}` : `Do ${n}`;
}
