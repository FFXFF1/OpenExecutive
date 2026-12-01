"use client";

// Asks started from a page's own form (Text someone on Texts), shown as rows
// at the top of that page while the Executive works on them in a chat
// answered on the server (POST /chat/background), so the person never has to
// go to the chat. Each row says where its ask stands (lib/pageAsks.ts):
// working on it, a step waiting on their OK (the same card as in Needs you,
// answered here), done, or a question back with a box to answer it in. The
// chat stays one tap away. Nothing here decides whether a step runs: the
// turn's own Approvals did (orchestrator/levels.py), and this only shows it.

import { getSession, useSession } from "next-auth/react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import ChatHeldActionCard from "@/components/ChatHeldActionCard";
import { FOLD_TAG } from "@/components/lists/FoldList";
import { Spinner } from "@/components/ui/Spinner";
import { getDecision, getSessionMessages, startBackgroundChat } from "@/lib/api";
import type { FoldTone } from "@/lib/foldList";
import { askStage, dropAsk, keepAsk, loadAsks, plainReply, type AskStage, type PageAsk } from "@/lib/pageAsks";

// Tells every PageAsks on the page that an ask was kept or dropped.
const ASKS_CHANGED = "oe:page-asks";
// How often a row looks again: often while the turn runs, then slower.
const WORKING_MS = 3_000;
const WAITING_MS = 15_000;
const DONE_STATUSES = new Set(["approved_unchanged", "approved_with_edit", "executed"]);
// Failed looks in a row before the row stops saying it is working.
const MISSES_TO_STUCK = 3;
// A card this person can't load (gone, or not theirs to see).
const GONE = "gone";

/** Hand `message` to the Executive in the background and keep a row for it
 * on `page`. Resolves once the server has taken it; throws its refusal. */
export async function askInBackground(page: string, who: string, what: string, message: string): Promise<void> {
  const session = await startBackgroundChat(message);
  const owner = (await getSession().catch(() => null))?.user?.email ?? "";
  keepAsk({ owner, session, page, who: who.trim(), what: what.trim(), at: new Date().toISOString() });
  window.dispatchEvent(new Event(ASKS_CHANGED));
}

function forget(session: string): void {
  dropAsk(session);
  window.dispatchEvent(new Event(ASKS_CHANGED));
}

function chatHref(session: string): string {
  return `/?session=${encodeURIComponent(session)}`;
}

interface Shown {
  stage: AskStage;
  // The held cards' statuses, by id, once known.
  cards: Record<number, string>;
}

/** Whether every held card has been answered (or can't be loaded). */
function allDecided(shown: Shown): boolean {
  const s = shown.stage;
  if (s.stage !== "waiting") return false;
  return s.cards.every((id) => shown.cards[id] !== undefined && shown.cards[id] !== "proposed");
}

function tagOf(shown: Shown, noun: { done: string; notDone: string }): { words: string; tone: FoldTone } {
  const s = shown.stage;
  if (s.stage === "working") return { words: "Working on it", tone: "accent" };
  if (s.stage === "stuck") return s.reply ? { words: "Didn't finish", tone: "bad" } : { words: "Taking long", tone: "warn" };
  if (s.stage === "asked") return { words: "Needs your answer", tone: "warn" };
  if (s.stage === "done") {
    if (s.failed) return { words: "Didn't go", tone: "bad" };
    if (s.unsure) return { words: "Not sure it went", tone: "warn" };
    // Handed over but not confirmed yet: never says more than the chip.
    if (s.pending) return { words: "On its way", tone: "good" };
    if (s.booked) return { words: "Booked", tone: "good" };
    return { words: noun.done, tone: "good" };
  }
  if (allDecided(shown)) {
    // Done only by an approved card of the page's own step: an approved
    // meeting on the way to a text isn't the text.
    // The row stops looking once the card is answered, so it says only that.
    if (s.own.some((id) => DONE_STATUSES.has(shown.cards[id]))) return { words: "Approved", tone: "good" };
    const own = s.own.map((id) => shown.cards[id]);
    if (own.length > 0 && own.every((st) => st !== GONE)) return { words: noun.notDone, tone: "plain" };
    return { words: "See the chat", tone: "plain" };
  }
  return { words: "Waiting on your OK", tone: "warn" };
}

function AskRow({
  ask,
  doneWords,
  notDoneWords,
  doneTools,
  onSettled,
}: {
  ask: PageAsk;
  doneWords: string;
  notDoneWords: string;
  doneTools: readonly string[];
  onSettled?: () => void;
}) {
  const [shown, setShown] = useState<Shown>({ stage: { stage: "working" }, cards: {} });
  const [asked, setAsked] = useState(() => Date.parse(ask.at));
  // How many messages the chat had when the latest ask went in (askStage).
  const [before, setBefore] = useState(() => ask.before ?? 0);
  // The answer sent from the row, if any (askStage's `sentAnswer`).
  const [sentAnswer, setSentAnswer] = useState(() => ask.answer);
  const count = useRef(0);
  // The replies the row has marked read.
  const readReplies = useRef<Set<number>>(new Set());
  const marking = useRef<Set<number>>(new Set());
  // Looks in a row that couldn't read the chat (gone, or no longer theirs).
  const misses = useRef(0);
  // Failed looks at each held card in a row: a passing blip retries, and only
  // a card that keeps failing (not this person's, or gone) is let go.
  const cardMisses = useRef<Record<number, number>>({});
  const [answer, setAnswer] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);

  const look = useCallback(
    async (signal: AbortSignal): Promise<Shown | null> => {
      let messages;
      try {
        messages = await getSessionMessages(ask.session, { peek: true });
      } catch {
        if (signal.aborted) return null;
        // A blip: the next look tries again. A chat that keeps failing is
        // shown as stuck (and keeps being looked at, slowly), so it can be
        // cleared and opened rather than read as still working.
        misses.current += 1;
        if (misses.current < MISSES_TO_STUCK) return null;
        const gone: Shown = { stage: { stage: "stuck", reply: "" }, cards: {} };
        setShown(gone);
        return gone;
      }
      if (signal.aborted) return null;
      misses.current = 0;
      count.current = messages.length;
      const stage = askStage(messages, asked, Date.now(), before, doneTools, sentAnswer);
      // The row now shows its reply (and how its step went), so those aren't
      // new on Chats: mark them, and only them, read, oldest first (the rest
      // of the chat stays as it was).
      if ("shown" in stage && stage.shown) {
        // Kept as marked only once the mark went, so a failed one is tried
        // again on the next look.
        const fresh = stage.shown.filter((id) => !readReplies.current.has(id) && !marking.current.has(id));
        if (fresh.length) {
          fresh.forEach((id) => marking.current.add(id));
          void (async () => {
            for (const id of fresh) {
              await getSessionMessages(ask.session, { reply: id });
              readReplies.current.add(id);
            }
          })()
            .catch(() => {})
            .finally(() => fresh.forEach((id) => marking.current.delete(id)));
        }
      }
      const cards: Record<number, string> = {};
      if (stage.stage === "waiting") {
        await Promise.all(
          stage.cards.map((id) =>
            getDecision(id, signal).then(
              (d) => {
                cardMisses.current[id] = 0;
                cards[id] = d.status;
              },
              () => {
                const missed = (cardMisses.current[id] ?? 0) + 1;
                cardMisses.current[id] = missed;
                // Not this person's, or gone: nothing more to wait for here.
                if (missed >= MISSES_TO_STUCK) cards[id] = GONE;
              },
            ),
          ),
        );
      }
      if (!signal.aborted) setShown({ stage, cards });
      return { stage, cards };
    },
    [ask.session, asked, before, doneTools, sentAnswer],
  );

  useEffect(() => {
    const ctrl = new AbortController();
    let timer: number | undefined;
    // The last settled state the page was told of: told again once a step
    // on its way has gone (or didn't), so its list looks again.
    let told = "";
    const run = async () => {
      const seen = await look(ctrl.signal);
      if (ctrl.signal.aborted) return;
      const stage = seen?.stage;
      if (stage && (stage.stage === "done" || stage.stage === "waiting")) {
        const key = stage.stage === "done" ? `done:${stage.pending}` : "waiting";
        if (key !== told) {
          told = key;
          onSettled?.();
        }
      }
      // A finished ask only changes again through its card, or not at all.
      // One stuck without a reply may still answer late, a step on its way
      // is told how it went, and a question back may be answered in the
      // chat itself: keep looking at those, slowly.
      if (stage?.stage === "done" && !stage.pending) return;
      if (seen && stage?.stage === "waiting" && allDecided(seen)) return;
      if (stage?.stage === "stuck" && stage.reply) return;
      const slow = stage !== undefined && stage.stage !== "working";
      timer = window.setTimeout(run, slow ? WAITING_MS : WORKING_MS);
    };
    void run();
    return () => {
      ctrl.abort();
      window.clearTimeout(timer);
    };
  }, [look, tick, onSettled]);

  const reply = async (e: FormEvent) => {
    e.preventDefault();
    const text = answer.trim();
    if (!text || sending) return;
    setSending(true);
    setError(null);
    try {
      // How far the chat has got right now (it may have moved on in Open chat).
      try {
        count.current = (await getSessionMessages(ask.session, { peek: true })).length;
      } catch {
        /* keep the last look's count */
      }
      const session = await startBackgroundChat(text, ask.session);
      if (session !== ask.session) {
        // Not the chat it was (gone, or no longer theirs): the row follows the new one.
        keepAsk({ ...ask, session, at: new Date().toISOString(), before: 0, answer: undefined });
        dropAsk(ask.session);
        window.dispatchEvent(new Event(ASKS_CHANGED));
        return;
      }
      // Kept on the ask too, so a reload before the reply still waits for it.
      const now = Date.now();
      keepAsk({ ...ask, at: new Date(now).toISOString(), before: count.current, answer: text });
      setAnswer("");
      setBefore(count.current);
      setSentAnswer(text);
      setAsked(now);
      setShown({ stage: { stage: "working" }, cards: {} });
      setTick((n) => n + 1);
    } catch (err) {
      setError(err instanceof Error ? err.message : "That didn't go through.");
    } finally {
      setSending(false);
    }
  };

  const s = shown.stage;
  const tag = tagOf(shown, { done: doneWords, notDone: notDoneWords });
  const words = s.stage === "working" ? "" : plainReply(s.reply);
  return (
    <li className="px-4 sm:px-5 py-4 space-y-2">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="text-[15px] font-semibold text-fg">{ask.who || "Someone"}</span>
        <span className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-semibold ${FOLD_TAG[tag.tone]}`}>
          {s.stage === "working" ? <Spinner label="Working on it" size="sm" /> : null}
          {tag.words}
        </span>
        <span className="ml-auto flex items-center gap-3 text-sm">
          <Link href={chatHref(ask.session)} className="text-accent hover:underline">
            Open chat
          </Link>
          {/* Clearing only hides the row; the work goes on and lands in its chat. */}
          <button type="button" onClick={() => forget(ask.session)} className="text-fg-muted hover:text-fg" aria-label="Clear this row">
            Clear
          </button>
        </span>
      </div>
      <p className="text-sm text-fg-muted break-words">You asked: {ask.what}</p>
      {s.stage === "done" ? <p className="text-[15px] text-fg break-words">{s.did.join(" · ")}</p> : null}
      {words ? <p className="text-[15px] leading-relaxed text-fg whitespace-pre-line break-words">{words}</p> : null}
      {s.stage === "stuck" && !words ? (
        <p className="text-[15px] text-fg">It&apos;s taking much longer than it should. Open the chat to see where it got to.</p>
      ) : null}
      {s.stage === "waiting" ? s.cards.map((id) => <ChatHeldActionCard key={id} id={id} />) : null}
      {s.stage === "asked" || (s.stage === "stuck" && s.reply) ? (
        <form onSubmit={reply} className="flex flex-wrap gap-2 pt-1">
          <input
            value={answer}
            onChange={(e) => setAnswer(e.target.value)}
            placeholder="Answer here"
            aria-label={`Answer about ${ask.who || "this"}`}
            maxLength={2000}
            className="min-w-0 flex-1 rounded-lg border border-line bg-surface px-3 py-2 text-[15px] text-fg placeholder:text-fg-muted"
          />
          <button
            type="submit"
            disabled={!answer.trim() || sending}
            className="rounded-lg bg-accent px-4 py-2 text-sm font-semibold text-white disabled:opacity-50"
          >
            {sending ? "Sending…" : "Send"}
          </button>
        </form>
      ) : null}
      {error ? <p className="text-sm text-rose-500">{error}</p> : null}
    </li>
  );
}

/** The rows for `page`'s asks, newest first; nothing when there are none.
 * `doneTools` are the steps that do what the page asks (["send_text"]), and
 * `doneWords` names an ask one of them did ("Sent"), and `notDoneWords` one
 * whose card for that step was skipped ("Not sent"); `onSettled` is told
 * when one has done its step or waits on a card, so the page can look again. */
export default function PageAsks({
  page,
  doneWords,
  notDoneWords = "Not sent",
  doneTools,
  onSettled,
}: {
  page: string;
  doneWords: string;
  notDoneWords?: string;
  doneTools: readonly string[];
  onSettled?: () => void;
}) {
  const [asks, setAsks] = useState<PageAsk[]>([]);
  // Only the signed-in person's own asks (not yet known while loading).
  const { data, status } = useSession();
  const owner = status === "loading" ? null : (data?.user?.email ?? "");

  useEffect(() => {
    const reload = () => setAsks(owner === null ? [] : loadAsks(page, owner));
    reload();
    window.addEventListener(ASKS_CHANGED, reload);
    return () => window.removeEventListener(ASKS_CHANGED, reload);
  }, [page, owner]);

  if (asks.length === 0) return null;
  return (
    <section aria-label="Asked from here" className="space-y-2">
      <h2 className="px-1 text-xs font-semibold uppercase tracking-wide text-fg-muted">Now</h2>
      <ul className="rounded-2xl border border-line bg-surface-elevated overflow-hidden divide-y divide-line">
        {asks.map((ask) => (
          <AskRow
            key={ask.session}
            ask={ask}
            doneWords={doneWords}
            notDoneWords={notDoneWords}
            doneTools={doneTools}
            onSettled={onSettled}
          />
        ))}
      </ul>
    </section>
  );
}
