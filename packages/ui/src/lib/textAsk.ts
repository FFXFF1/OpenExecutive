// The Texts page's "Text someone", as the person's own ask to the
// Executive (app/texts/page.tsx): handled like one typed in chat, so the
// Executive writes the text and Approvals decide. A text for later names its
// time with the person's own UTC offset, so the Executive books it
// (orchestrator/text_tools.py, send_text's `at`) for the moment they meant.

/** The UTC offset of `d` in this browser, as "+05:30" / "-05:00". */
export function offsetWords(d: Date): string {
  const minutes = -d.getTimezoneOffset();
  const sign = minutes >= 0 ? "+" : "-";
  const abs = Math.abs(minutes);
  return `${sign}${String(Math.floor(abs / 60)).padStart(2, "0")}:${String(abs % 60).padStart(2, "0")}`;
}

/** A Date as the value of a datetime-local input, in this browser's zone. */
export function localInput(d: Date): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/** What the Executive is asked. `at` null means now. */
export function textAsk(input: { who: string; number: string; what: string; at: Date | null }): string {
  const who = input.who.replace(/\s+/g, " ").trim();
  const number = input.number.replace(/\s+/g, " ").trim();
  const to = [who, number ? `(${number})` : ""].filter(Boolean).join(" ");
  const what = input.what.trim();
  if (!input.at) return `Text ${to}: ${what}`;
  const day = input.at.toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" });
  const time = input.at.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
  return `Text ${to} on ${day} at ${time} (my time, UTC${offsetWords(input.at)}): ${what}`;
}
