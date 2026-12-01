// Side chat lines in the main chat. The plain names of the specialists that can lead a side chat, by registry
// key. Mirrors LEADS in packages/core/openexecutive/memory/side_chats.py
// (scripts/sideChatLines.test.mjs keeps the two the same), so a line in the
// main chat shows the right lead before the main chat's state has loaded.
export const LEAD_NAMES: Record<string, string> = {
  cfo: "Finance",
  gc: "Legal",
  chro: "People",
  coo: "Operations",
  cmo: "Marketing",
  cpo: "Product",
  sales: "Sales",
  cso: "Strategy",
  board_comms: "Board",
};

/** The plain name of a side chat's lead, or "" for the Executive. */
export function leadNameOf(lead: string | undefined): string {
  return lead && Object.hasOwn(LEAD_NAMES, lead) ? LEAD_NAMES[lead] : "";
}

/** What a side chat's line says after the "Lead: Title: " (or "Title: ")
 *  it starts with, when it does. */
export function lineAfterTitle(text: string, chat?: { lead_name: string; title: string }): string {
  if (!chat) return text;
  const heads = chat.lead_name ? [`${chat.lead_name}: ${chat.title}: `, `${chat.title}: `] : [`${chat.title}: `];
  for (const head of heads) {
    if (text.startsWith(head)) return text.slice(head.length);
  }
  return text;
}

/** For each side chat, the index of the newest report it left in the chat
 *  (a line that starts with its title). Notices about it, such as "Passed
 *  to …" or "Not passed to …", don't count: whether the side chat moved on is
 *  read from its status, not from them. */
export function newestLines(
  messages: readonly { content: string; note?: { side_chat: string } }[],
  chats: ReadonlyMap<string, { lead_name: string; title: string }>,
): Map<string, number> {
  const newest = new Map<string, number>();
  messages.forEach((m, i) => {
    const chat = m.note ? chats.get(m.note.side_chat) : undefined;
    if (m.note && chat && lineAfterTitle(m.content, chat) !== m.content) newest.set(m.note.side_chat, i);
  });
  return newest;
}

/** Whether a side chat's line shows as a card: only the side chat's own
 *  report (a line that starts with its title), the newest line about it, and
 *  only while the side chat is still where that line says, done or needing
 *  the person. Older lines were answered or moved on, and notices such as
 *  "Not passed to …" are not reports, so those stay a row. */
export function showsAsCard(
  line: { status: string; text: string },
  chat: { status: string; lead_name: string; title: string } | undefined,
  newest: boolean,
): boolean {
  return (
    line.status !== "working" &&
    chat !== undefined &&
    newest &&
    chat.status === line.status &&
    lineAfterTitle(line.text, chat) !== line.text
  );
}
