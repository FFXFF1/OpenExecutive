// Asks started from a page's own form (Text someone on Texts): the page hands
// the ask to the Executive as a chat answered on the server
// (POST /chat/background), so the person stays on the page, and shows the
// ask as a row there until it is done (components/lists/PageAsks.tsx). This
// is the part kept apart from the React so it can be tested: which asks a
// page remembers, and what the chat's messages say about where one stands.
// Nothing here decides anything: the turn's own chips say whether a step
// ran or waits on a card (orchestrator/action_chips.py). The asks hold the
// person's own words, so they live in this tab's sessionStorage, as a
// first question does (lib/firstRun.ts), each with who asked it: a page
// shows only the signed-in person's own, so someone signing in after them
// in the same tab never sees them.

import type { ActionTaken, ChatMessage } from "./api";

export interface PageAsk {
  // Who asked (the signed-in email, "" without sign-in): only they see it.
  owner: string;
  // The chat the ask runs in.
  session: string;
  // Which page's form started it ("texts", "calls").
  page: string;
  // Who it is to, as typed, for the row's bold start.
  who: string;
  // What was asked, as typed.
  what: string;
  // When it was asked (ISO), or last answered from the row.
  at: string;
  // How many messages the chat had when it was last answered from the row
  // (askStage's `before`), so a reload mid-answer still waits for the reply.
  before?: number;
  // That answer, as sent: a turn still answering in Open chat when it went in
  // saves its own rows after `before` first, so the row finds its ask by this.
  answer?: string;
}

const KEY = "oe.pageAsks";
// How long a page keeps an ask's row, and how many it keeps.
export const KEEP_MS = 24 * 60 * 60 * 1000;
export const MAX_ASKS = 20;
// A turn not answered in this long is shown as stuck, with its chat to open.
// Well past the longest a background turn runs (its stream deadline,
// chat_stream_timeout_s, 600 s by default, plus wrapping up and saving), and
// the row keeps looking even then, so a late reply still shows.
export const STUCK_MS = 20 * 60 * 1000;
// A text on its way that hasn't said how it went in this long never will
// (Texts turned off, or the send dropped at start): the row reads as not sure
// and stops looking. Past the two hours a send can take (texts.SEND_WITHIN,
// twice for one taken and never answered).
export const OUTCOME_MS = 3 * 60 * 60 * 1000;

function isAsk(v: unknown): v is PageAsk {
  if (!v || typeof v !== "object") return false;
  const a = v as Record<string, unknown>;
  if (a.before !== undefined && !(typeof a.before === "number" && Number.isInteger(a.before) && a.before >= 0)) {
    return false;
  }
  if (a.answer !== undefined && typeof a.answer !== "string") return false;
  return ["owner", "session", "page", "who", "what", "at"].every((k) => typeof a[k] === "string") && Boolean(a.session);
}

/** The asks kept in `raw` (what storage held), newest first, the old and
 * malformed ones dropped. */
export function parseAsks(raw: string | null, now: number = Date.now()): PageAsk[] {
  if (!raw) return [];
  let list: unknown;
  try {
    list = JSON.parse(raw);
  } catch {
    return [];
  }
  if (!Array.isArray(list)) return [];
  return list
    .filter(isAsk)
    .filter((a) => {
      const t = Date.parse(a.at);
      return Number.isFinite(t) && now - t < KEEP_MS;
    })
    .sort((a, b) => b.at.localeCompare(a.at))
    .slice(0, MAX_ASKS);
}

function read(): PageAsk[] {
  try {
    return parseAsks(window.sessionStorage.getItem(KEY));
  } catch {
    return [];
  }
}

function write(asks: PageAsk[]): void {
  try {
    window.sessionStorage.setItem(KEY, JSON.stringify(asks.slice(0, MAX_ASKS)));
  } catch {
    /* storage refused: the row lasts as long as the page */
  }
}

/** This page's asks by `owner`, newest first. */
export function loadAsks(page: string, owner: string): PageAsk[] {
  return read().filter((a) => a.page === page && a.owner === owner);
}

/** Keep `ask` (newest first); an ask already kept for its chat is replaced. */
export function keepAsk(ask: PageAsk): void {
  write([ask, ...read().filter((a) => a.session !== ask.session)]);
}

/** Stop showing the ask in `session`. */
export function dropAsk(session: string): void {
  write(read().filter((a) => a.session !== session));
}

export type AskStage =
  // The turn is still going.
  | { stage: "working" }
  // A step waits on the person's OK: these cards, shown in the row. `own`
  // are the ones held for the page's own step (send_text on Texts): only
  // those, once approved, mean it did what was asked.
  | { stage: "waiting"; cards: number[]; own: number[]; reply: string; shown?: number[] }
  // It did what was asked (a chip from one of the page's tools): what, in
  // the chips' words. `unsure` when every such chip says it may not have
  // happened (a text the browser couldn't confirm); `pending` while every
  // one is on its way and how it went isn't in yet; `failed` when one
  // didn't go; `booked` when every one is booked for later.
  | {
      stage: "done";
      did: string[];
      unsure: boolean;
      pending: boolean;
      failed: boolean;
      booked: boolean;
      reply: string;
      shown?: number[];
    }
  // It answered without doing what was asked (it may have done something
  // else on the way): most often a question back.
  | { stage: "asked"; reply: string; shown?: number[] }
  // The reply was stopped before it ended, or the turn never answered.
  | { stage: "stuck"; reply: string };

/** `shown` for a stage: the ids oldest first, left out when there are none. */
function shownOf(ids: number[]): { shown?: number[] } {
  return ids.length ? { shown: [...ids].sort((a, b) => a - b) } : {};
}

function chipsOf(message: ChatMessage): ActionTaken[] {
  return Array.isArray(message.actions) ? message.actions : [];
}

function ownChips(message: ChatMessage, doneTools: readonly string[]): ActionTaken[] {
  return chipsOf(message).filter((c) => doneTools.includes(c.tool) && (c.summary || "").trim());
}

/** Where an ask stands, from its chat's messages (GET /sessions/{id}/messages).
 * `asked` is when the latest message was sent, for telling a slow turn from
 * one that never answered. `before` is how many messages the chat had when
 * it was sent: a turn saves the ask and its reply together when it ends, so
 * until the chat has the ask after that, the reply on show is the earlier
 * one. The turn's reply is the first assistant message after the row's
 * own ask (the first after `before`); a line in the chat saying how its
 * step went (a text that was on its way, texts._tell), matched by the
 * chips' send_id, tells how that ended. */
export function askStage(
  messages: ChatMessage[],
  asked: number,
  now: number = Date.now(),
  before = 0,
  doneTools: readonly string[] = [],
  sentAnswer?: string,
): AskStage {
  const recent = messages.slice(before);
  // The row's own ask: the first one after `before` (a new chat's first), or
  // the answer sent from the row, found by its words. Asks typed later in
  // Open chat are other turns, and don't change what the row says.
  const sent = sentAnswer?.trim();
  const ownAsk = recent.findIndex((m) => m.role === "user" && (!sent || (m.content || "").trim() === sent));
  const at = ownAsk < 0 ? -1 : recent.findIndex((m, i) => i > ownAsk && m.role === "assistant");
  if (at < 0) {
    return now - asked > STUCK_MS ? { stage: "stuck", reply: "" } : { stage: "working" };
  }
  const answer = recent[at];
  const reply = (answer.content || "").trim();
  // The saved ids of what the row shows (`shown`), so a page can mark just
  // those read on Chats: the reply, and any line saying how its step went.
  const replyIds = typeof answer.id === "number" ? [answer.id] : [];
  if (answer.stopped) return { stage: "stuck", reply };
  const held = chipsOf(answer).filter(
    (c): c is ActionTaken & { decision_id: number } => typeof c.decision_id === "number" && Number.isInteger(c.decision_id),
  );
  if (held.length > 0) {
    const cards = [...new Set(held.map((c) => c.decision_id))];
    const own = [...new Set(held.filter((c) => doneTools.includes(c.tool)).map((c) => c.decision_id))];
    return { stage: "waiting", cards, own, reply, ...shownOf(replyIds) };
  }
  // Done only by the page's own step (send_text on Texts): a contact saved
  // or a follow-up set on the way doesn't mean the text went.
  const own = ownChips(answer, doneTools);
  if (own.length === 0) {
    // A question back answered in Open chat: a later turn there that did the
    // page's step (or holds it on a card) moves the row on. A turn about
    // something else leaves the question as it was.
    for (let j = at + 1; j < recent.length; j++) {
      if (recent[j].role !== "user") continue;
      const next = askStage(messages, asked, now, before + j, doneTools);
      if (next.stage === "done" || (next.stage === "waiting" && next.own.length > 0)) return next;
    }
    return { stage: "asked", reply, ...shownOf(replyIds) };
  }
  const summary = (c: ActionTaken) => (c.summary || "").trim();
  // A step on its way is told how it went by a line in the chat with a chip
  // of the same send_id (texts._tell). It can be saved before or after this
  // turn's rows, so look for it anywhere but the reply. A step that settled
  // in the reply itself is its own outcome.
  const waitingOn = new Set(
    own.flatMap((c) => (c.pending === true && typeof c.send_id === "number" ? [c.send_id] : [])),
  );
  const told = new Map<number, { chip: ActionTaken; words: string; id?: number }>();
  if (waitingOn.size > 0) {
    recent.forEach((m, i) => {
      if (i === at || m.role !== "assistant") return;
      for (const c of ownChips(m, doneTools)) {
        if (typeof c.send_id === "number" && waitingOn.has(c.send_id) && c.pending !== true && !told.has(c.send_id)) {
          told.set(c.send_id, { chip: c, words: (m.content || "").trim(), id: m.id });
        }
      }
    });
  }
  const outcome = own.map((c) =>
    c.pending === true && typeof c.send_id === "number" ? (told.get(c.send_id)?.chip ?? c) : c,
  );
  const stillPending = outcome.some((c) => c.pending === true);
  const late = stillPending && now - asked > OUTCOME_MS;
  const went = outcome.filter((c) => !c.failed);
  const lines = [...new Set([...told.values()].map((t) => t.words).filter(Boolean))];
  return {
    stage: "done",
    did: (stillPending ? own : went).map(summary),
    failed: outcome.some((c) => c.failed === true),
    // Says no more than any one chip confirmed; one on its way too long is a
    // doubt too.
    unsure: late || went.some((c) => c.unsure === true),
    pending: stillPending && !late,
    // Every one booked for later (Text later): not gone yet.
    booked: outcome.every((c) => c.booked === true),
    reply: stillPending || lines.length === 0 ? reply : lines.join("\n"),
    ...shownOf([...replyIds, ...[...told.values()].flatMap((t) => (typeof t.id === "number" ? [t.id] : []))]),
  };
}

/** The reply as plain text for a row: Markdown marks taken out, cut to `max`. */
export function plainReply(reply: string, max = 600): string {
  const text = reply
    .replace(/```[\s\S]*?```/g, "")
    .replace(/!\[[^\]]*\]\([^)]*\)/g, "")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/^#{1,6}\s+/gm, "")
    .replace(/(\*\*|__)(.+?)\1/g, "$2")
    .replace(/(^|[^*])\*(?!\s)([^*\n]+)\*/g, "$1$2")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
  return text.length > max ? `${text.slice(0, max - 1).trimEnd()}…` : text;
}
