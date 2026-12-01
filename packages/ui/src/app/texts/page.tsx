"use client";

import Link from "next/link";
import { useCallback, useEffect, useState, type FormEvent } from "react";

import TextsCard from "@/components/delegate/TextsCard";
import FoldList from "@/components/lists/FoldList";
import PageAsks, { askInBackground } from "@/components/lists/PageAsks";
import SettingsCard from "@/components/settings/SettingsCard";
import { PageSpinner } from "@/components/ui/Spinner";
import { BetaTag } from "@/components/ui/BetaTag";
import {
  cancelBookedText,
  getBookedTexts,
  getTexts,
  getTextThreads,
  moveBookedText,
  TEXTS_CHANGED_EVENT,
  type BookedText,
  type TextThread,
  type TextThreads,
} from "@/lib/api";
import type { FoldEntry, FoldTone } from "@/lib/foldList";
import { localInput, textAsk } from "@/lib/textAsk";
import { groupOf } from "@/lib/textGroups";

// Texts: the person's own texts the Executive read and sent for them,
// through Google Messages in their browser (delegation/texts.py). Shown like
// Chats (components/lists/FoldList.tsx): a text that didn't go, or may not
// have, stays open under Needs a look (lib/textGroups.ts); the rest fold by
// day or by person, one line per conversation that opens to the Executive's
// own line on what it did, and what was said. Nobody else's
// texts show here. "Text someone" hands the ask to the Executive in a chat
// answered on the server, as if typed there, so Approvals decide like any
// other send; the person stays here and the ask shows as a row under Now
// (components/lists/PageAsks.tsx) until it is done. One for Later is booked:
// it sits under Coming up, where they change its time or cancel it, and goes
// from their phone then. The menu shows Texts only while it is on for this
// person (AppSidebar).

const RECHECK_MS = 15_000;
// The step that does what Text someone asks: an ask is done once it ran.
const TEXT_TOOLS = ["send_text"] as const;
// Keep the ask short; leave room for "Text <who> (<number>): ".
const MAX_WORDS = 1600;
const MAX_WHO = 120;
// Where Texts is set later, with the rest of what the Executive does as you.
const SETTINGS_HREF = "/delegate#texts";

const STATUS: Record<TextThread["status"], { words: string; tone: FoldTone }> = {
  sent: { words: "Sent as you", tone: "good" },
  sending: { words: "On its way", tone: "accent" },
  unsure: { words: "Not sure it went", tone: "warn" },
  failed: { words: "Didn't go", tone: "bad" },
  read: { words: "Read for you", tone: "plain" },
};

type TextEntry = FoldEntry & { thread: TextThread };

/** One conversation as a line of the list. */
function textEntry(thread: TextThread): TextEntry {
  const status = STATUS[thread.status] ?? STATUS.read;
  const last = thread.texts[thread.texts.length - 1];
  return {
    id: thread.id,
    who: thread.who,
    gist: thread.note || last?.text || "",
    at: thread.at,
    tone: status.tone,
    tag: status.words,
    needs: groupOf(thread.status) === "look",
    words: [thread.number, ...thread.texts.map((t) => t.text)].join("\n"),
    thread,
  };
}

function when(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleString(undefined, { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
}

function BookedItem({ text, onChanged }: { text: BookedText; onChanged: () => void }) {
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState(() => localInput(new Date(text.at)));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const showNumber = text.number && text.number !== text.who;

  const run = async (work: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    try {
      await work();
      setEditing(false);
      onChanged();
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "That didn't work.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <li className="px-4 sm:px-5 py-4">
      <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-1">
        <div className="min-w-0">
          <p className="text-[15px] font-semibold text-fg">{text.who || text.number || "Someone"}</p>
          <p className="text-sm text-fg-muted">
            {showNumber ? `${text.number} · ` : ""}
            {when(text.at)}
          </p>
        </div>
        <span className="whitespace-nowrap rounded-full bg-accent/15 px-2.5 py-0.5 text-xs font-semibold text-accent">Booked</span>
      </div>
      <p className="mt-2 text-[15px] leading-relaxed text-fg whitespace-pre-line break-words">{text.text}</p>
      {editing ? (
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <input
            type="datetime-local"
            value={value}
            min={localInput(new Date())}
            onChange={(e) => setValue(e.target.value)}
            aria-label="New time"
            className="rounded-lg border border-line bg-surface px-3 py-2 text-[15px] text-fg"
          />
          <button
            type="button"
            disabled={busy || !value}
            onClick={() => void run(() => moveBookedText(text.id, new Date(value)))}
            className="rounded-lg bg-accent px-3 py-2 text-sm font-semibold text-white disabled:opacity-50"
          >
            Save
          </button>
          <button type="button" onClick={() => setEditing(false)} className="px-2 py-2 text-sm text-fg-muted hover:underline">
            Keep it
          </button>
        </div>
      ) : (
        <div className="mt-2 flex gap-4">
          <button type="button" onClick={() => setEditing(true)} className="text-sm font-medium text-accent hover:underline">
            Change time
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => void run(() => cancelBookedText(text.id))}
            className="text-sm font-medium text-rose-600 hover:underline disabled:opacity-50 dark:text-rose-400"
          >
            Cancel text
          </button>
        </div>
      )}
      {error ? <p className="mt-2 text-sm text-rose-500">{error}</p> : null}
    </li>
  );
}

function TextSomeone() {
  const [who, setWho] = useState("");
  const [number, setNumber] = useState("");
  const [what, setWhat] = useState("");
  const [later, setLater] = useState(false);
  const [at, setAt] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const ready = (who.trim() || number.trim()) && what.trim() && (!later || at);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!ready || busy) return;
    setBusy(true);
    setError(null);
    try {
      // Worked on in the background; its row shows under Now.
      const ask = textAsk({ who, number, what, at: later && at ? new Date(at) : null });
      await askInBackground("texts", who.trim() || number.trim(), what, ask);
      setWho("");
      setNumber("");
      setWhat("");
      setLater(false);
      setAt("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't start that. Try again.");
    } finally {
      setBusy(false);
    }
  };

  const field = "w-full rounded-lg border border-line bg-surface px-3 py-2 text-[15px] text-fg placeholder:text-fg-muted";
  return (
    <SettingsCard>
      <form onSubmit={submit} className="space-y-3">
        <p className="text-[17px] font-semibold text-fg">Text someone</p>
        <div className="grid gap-3 sm:grid-cols-2">
          <input value={who} onChange={(e) => setWho(e.target.value)} placeholder="Who (e.g. Dana Ruiz)" aria-label="Who to text" maxLength={MAX_WHO} className={field} />
          <input value={number} onChange={(e) => setNumber(e.target.value)} placeholder="Number, if you have it" aria-label="Their number" inputMode="tel" maxLength={40} className={field} />
        </div>
        <textarea
          value={what}
          onChange={(e) => setWhat(e.target.value)}
          rows={2}
          placeholder="What to say, e.g. tell Dana I'm 10 minutes late and ask if 4:15 still works"
          aria-label="What to say"
          maxLength={MAX_WORDS}
          className={field}
        />
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-[15px] text-fg">
          <label className="flex items-center gap-2">
            <input type="radio" name="text-when" checked={!later} onChange={() => setLater(false)} /> Now
          </label>
          <label className="flex items-center gap-2">
            <input type="radio" name="text-when" checked={later} onChange={() => setLater(true)} /> Later
          </label>
          {later ? (
            <input
              type="datetime-local"
              value={at}
              min={localInput(new Date())}
              onChange={(e) => setAt(e.target.value)}
              aria-label="When to text"
              className="rounded-lg border border-line bg-surface px-3 py-2 text-[15px] text-fg"
            />
          ) : null}
        </div>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="text-sm text-fg-muted">The Executive asks first if your Approvals say to. You&apos;ll see it below.</p>
          <button
            type="submit"
            disabled={!ready || busy}
            className="rounded-lg bg-accent px-4 py-2 text-sm font-semibold text-white disabled:opacity-50"
          >
            {busy ? "Starting…" : later ? "Book the text" : "Text"}
          </button>
        </div>
        {error ? <p className="text-sm text-rose-500">{error}</p> : null}
      </form>
    </SettingsCard>
  );
}

function ThreadDetail({ thread }: { thread: TextThread }) {
  const [open, setOpen] = useState(false);
  const showNumber = thread.number && thread.number !== thread.who;
  return (
    <div className="space-y-2">
      <p className="text-sm text-fg-muted">
        {showNumber ? `${thread.number} · ` : ""}
        {when(thread.at)}
        {thread.is_group ? " · Group" : ""}
      </p>
      {thread.note ? <p className="text-[15px] leading-relaxed text-fg">{thread.note}</p> : null}
      {thread.texts.length > 0 ? (
        <div>
          <button
            type="button"
            onClick={() => setOpen((v) => !v)}
            aria-expanded={open}
            className="text-sm font-medium text-accent hover:underline"
          >
            {open ? "Hide what was said" : "What was said"}
          </button>
          {open ? (
            <ol className="mt-2 space-y-1.5 rounded-xl bg-surface-elevated p-3 text-[15px]">
              {thread.texts.map((t, i) => (
                <li key={i} className="leading-relaxed">
                  <span className="font-semibold text-fg">{t.outgoing ? "You" : t.sender || thread.who}: </span>
                  <span className="text-fg-muted whitespace-pre-wrap">{t.text}</span>
                </li>
              ))}
            </ol>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

export default function TextsPage() {
  const [data, setData] = useState<TextThreads | null | undefined>(undefined);
  const [booked, setBooked] = useState<BookedText[]>([]);
  // A booked text was moved or cancelled here: look again now.
  const [edits, setEdits] = useState(0);
  const onEdited = useCallback(() => setEdits((n) => n + 1), []);
  const [error, setError] = useState<string | null>(null);
  // Whether this company has Texts at all (an admin's switch), so the page
  // walks the person through setup only where there is something to set up.
  const [available, setAvailable] = useState<boolean | undefined>(undefined);
  const [flips, setFlips] = useState(0);
  // An ask from the form did its step: look at the list again now.
  const [settled, setSettled] = useState(0);
  const onSettled = useCallback(() => setSettled((n) => n + 1), []);

  useEffect(() => {
    const onFlip = () => setFlips((n) => n + 1);
    window.addEventListener(TEXTS_CHANGED_EVENT, onFlip);
    return () => window.removeEventListener(TEXTS_CHANGED_EVENT, onFlip);
  }, []);

  useEffect(() => {
    const ctrl = new AbortController();
    getTexts(ctrl.signal)
      .then((t) => setAvailable(Boolean(t?.available)))
      // A failed look isn't "off": the setup card says what went wrong itself.
      .catch(() => {
        if (!ctrl.signal.aborted) setAvailable(true);
      });
    return () => ctrl.abort();
  }, [flips]);

  useEffect(() => {
    const ctrl = new AbortController();
    const look = () => {
      getBookedTexts(ctrl.signal).then(setBooked, () => {
        /* Coming up keeps what it last showed */
      });
      return getTextThreads(ctrl.signal).then(
        (next) => {
          setData(next);
          setError(null);
        },
        (e: unknown) => {
          if (ctrl.signal.aborted) return;
          setError(e instanceof Error ? e.message : "Couldn't load your texts.");
          setData((now) => (now === undefined ? null : now));
        },
      );
    };
    void look();
    const timer = window.setInterval(() => void look(), RECHECK_MS);
    return () => {
      ctrl.abort();
      window.clearInterval(timer);
    };
  }, [flips, settled, edits]);

  const all = data?.conversations ?? [];

  return (
    <main className="flex-1 min-w-0 min-h-0 overflow-y-auto">
      <div className="max-w-3xl mx-auto px-4 sm:px-6 pt-6 sm:pt-8 pb-16 space-y-4">
        <div>
          <h1 className="text-2xl sm:text-3xl tracking-tight font-semibold flex items-center gap-2">
            Texts
            <BetaTag />
          </h1>
          <p className="mt-1 text-[15px] text-fg-muted">
            Texts your Executive read and sent for you from your own number, through Google Messages in Chrome.
            Only you see them, and they&apos;re kept for 30 days. Change how it works in{" "}
            <Link href={SETTINGS_HREF} className="text-accent hover:underline">
              Handled → Your texts
            </Link>
            .
          </p>
        </div>
        {data === undefined || available === undefined ? (
          <PageSpinner label="Loading your texts" />
        ) : !data?.enabled && !available && !error ? (
          <SettingsCard>
            <p className="text-[15px] text-fg">Texts aren&apos;t turned on here yet.</p>
          </SettingsCard>
        ) : (
          <>
            {/* One card for setup, kept mounted as Texts turns on. */}
            {available ? <TextsCard setupOnly /> : null}
            {/* A failed first load still leaves the walkthrough above it. */}
            {error && !data?.enabled ? (
              <SettingsCard>
                <p className="text-[15px] text-rose-500">{error}</p>
              </SettingsCard>
            ) : null}
            {data?.enabled ? (
              <>
                <TextSomeone />
                <PageAsks page="texts" doneWords="Sent" doneTools={TEXT_TOOLS} onSettled={onSettled} />
                {booked.length > 0 ? (
                  <section aria-label="Coming up" className="space-y-2">
                    <h2 className="px-1 text-xs font-semibold uppercase tracking-wide text-fg-muted">Coming up</h2>
                    <ul className="rounded-2xl border border-line bg-surface-elevated overflow-hidden divide-y divide-line">
                      {booked.map((b) => (
                        <BookedItem key={`${b.id}:${b.at}`} text={b} onChanged={onEdited} />
                      ))}
                    </ul>
                  </section>
                ) : null}
                {error ? <p className="text-sm text-rose-500">{error}</p> : null}
                {all.length === 0 ? (
                  <SettingsCard>
                    <p className="text-[15px] text-fg-muted">
                      No texts yet. New ones show here as they come in on your phone, with what the Executive did about each.
                    </p>
                  </SettingsCard>
                ) : (
                  <FoldList
                    items={all.map(textEntry)}
                    detail={(e) => <ThreadDetail thread={e.thread} />}
                    storageKey="oe.texts.groupBy"
                    searchLabel="Search texts"
                    needsTitle="Needs a look"
                  />
                )}
              </>
            ) : null}
          </>
        )}
      </div>
    </main>
  );
}
