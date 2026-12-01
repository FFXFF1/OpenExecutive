// What the chat's last turn allows: Try again on the last reply, Edit on the
// last message the user sent. Both take the turn back on the server
// (POST /sessions/{id}/rewind) and send the words again. Kept apart from the
// component so `npm test` can check it (see scripts/chatTurns.test.mjs).

import type { ChatMessage } from "@/lib/api";

export interface LastTurn {
  /** Index of the last message when it is a saved assistant reply. */
  replyIndex: number | null;
  /** Index of the last user message before that reply. */
  userIndex: number | null;
  /** The reply's row id, which the rewind names. */
  replyId: number | null;
  /** Whether Try again / Edit may be offered at all. */
  canRedo: boolean;
  /** The reply already acted (sent, booked, filed...), so redoing could repeat it. */
  didSomething: boolean;
}

/** Slack, Telegram, Discord and Google Chat chats have ids like
 * "slack:dm:..."; the reply also lives in that app and can't be taken back. */
function isChannelSession(sessionId: string): boolean {
  return sessionId.includes(":");
}

/** The index of the chat's last message that isn't a side chat's line
 * (`note`): those are posted on their own, after a reply, and never end a
 * turn. -1 when there is none. */
export function lastMessageIndex(messages: ChatMessage[]): number {
  let i = messages.length - 1;
  while (i >= 0 && messages[i].note) i--;
  return i;
}

export function lastTurn(messages: ChatMessage[], sessionId: string | null | undefined): LastTurn {
  const last = lastMessageIndex(messages);
  const reply = last >= 0 ? messages[last] : undefined;
  const replyIndex = reply && reply.role === "assistant" && typeof reply.id === "number" ? last : null;
  let userIndex: number | null = null;
  if (replyIndex !== null) {
    for (let i = replyIndex - 1; i >= 0; i--) {
      if (messages[i].note) continue;
      if (messages[i].role === "user") {
        userIndex = i;
        break;
      }
      // Another reply first: this one answered nothing the user typed.
      if (messages[i].role === "assistant") break;
    }
  }
  const replyId = replyIndex !== null ? (reply?.id ?? null) : null;
  return {
    replyIndex,
    userIndex,
    replyId,
    canRedo: !!sessionId && !isChannelSession(sessionId) && replyId !== null,
    // A chip marked failed is a step that didn't happen (a text that didn't go).
    didSomething: replyIndex !== null && (reply?.actions ?? []).some((a) => !a.failed),
  };
}

/** The messages without the last turn: the last reply and the user messages
 * it answered (everything after the reply before it). */
export function dropLastTurn(messages: ChatMessage[]): ChatMessage[] {
  // Skip the trailing reply (if the list ends on one), then the user
  // messages before it, stopping at the previous reply. A side chat's line
  // (`note`) among them stays where it is.
  const drop = new Set<number>();
  let i = messages.length - 1;
  while (i >= 0 && messages[i].note) i--;
  if (i >= 0 && messages[i].role === "assistant") drop.add(i--);
  for (; i >= 0; i--) {
    if (messages[i].note) continue;
    if (messages[i].role !== "user") break;
    drop.add(i);
  }
  return messages.filter((_, j) => !drop.has(j));
}

/** What the person wrote in the last turn, oldest first, for Edit. */
export function lastTurnWords(messages: ChatMessage[]): string[] {
  const kept = new Set(dropLastTurn(messages));
  return messages.filter((m) => !kept.has(m) && m.role === "user").map((m) => m.content);
}

/** The question asked before redoing a reply that already did something. */
export function confirmRedoText(actions: { summary: string; failed?: boolean }[] | undefined): string {
  const first = actions?.find((a) => !a.failed && a.summary.trim())?.summary.trim();
  const what = first ? `("${first}")` : "(sent a message, booked a meeting or filed a card)";
  return `That answer already did something ${what}. Doing it again could repeat it. Go ahead?`;
}

/** The reply a Move to a new chat on the user message at `index` names:
 * the first saved reply after it. Null when there is none yet, when the
 * message is in the chat's first turn (moving it would take the whole chat),
 * or when it isn't the first message of its turn (the move starts at the
 * turn, so an earlier unanswered message would go too). */
export function moveFrom(messages: ChatMessage[], index: number): number | null {
  if (messages[index]?.role !== "user") return null;
  if (messages[index - 1]?.role === "user") return null;
  if (!messages.slice(0, index).some((m) => m.role === "assistant")) return null;
  for (let i = index + 1; i < messages.length; i++) {
    const m = messages[i];
    if (m.role === "assistant") return typeof m.id === "number" ? m.id : null;
  }
  return null;
}

/** The reply a Moved to note shows under: the one the moved messages
 * followed, or, once that reply is gone (taken back with Try again), the
 * nearest earlier one; 0 for the top of the chat. */
export function movedAnchor(messages: ChatMessage[], afterId: number): number {
  let anchor = 0;
  for (const m of messages) {
    if (m.role === "assistant" && typeof m.id === "number" && m.id <= afterId && m.id > anchor) anchor = m.id;
  }
  return anchor;
}
