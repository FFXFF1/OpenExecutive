"use client";

// The part every Needs you card shares (briefing/card_view.py): what I'll
// do, the options to pick from before anything happens (the first is the
// Executive's own pick), what was said on the card, and "Or tell me…". What
// the person says goes to POST /alerts/{id}/say, which takes it the card's
// own way (an answer, a new plan, a correction to a watch, or a go) and
// hands back the card as it reads now. While that runs, their words show on
// the card with "On it…"; when it started the work, the card follows it to
// the end.
//
// A question or an ask on the card ("send me the link", "why is it a
// miss?") is answered by a real Executive turn in the card's own chat: the
// card shows the last exchange, and "See all" opens the whole conversation in
// a panel beside it (a sheet on a small screen) with the card's options and
// Skip at the bottom. While the Executive is answering, the card follows it
// (getCard) until the answer is in.

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { loadsInline } from "@/lib/markdownImages";

import {
  type CardFind,
  type CardLine,
  type CardOption,
  type CardView,
  type ProposalItem,
  type SayResult,
  getAlertApproval,
  getCard,
  sayOnCard,
} from "@/lib/api";
import { APPROVAL_POLL_MAX_MS, APPROVAL_POLL_MS, type AlertApproval, chatHref } from "@/lib/approvals";
import { isImeComposing } from "@/lib/imeComposing";
import { buttonClass } from "@/components/ui/Button";

const FIELD =
  "min-w-0 flex-1 resize-none [field-sizing:content] max-h-40 bg-transparent px-1 py-1 text-[15px] leading-snug text-fg placeholder:text-fg-subtle focus:outline-none disabled:opacity-50";

export function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="mt-3">
      <div className="mb-0.5 text-xs font-semibold uppercase tracking-wide text-fg-subtle">{title}</div>
      <div className="text-[15px] leading-snug text-fg whitespace-pre-wrap break-words">{children}</div>
    </div>
  );
}

// "Or tell me…": a line said on a card. ``say`` takes it where it goes and
// throws with a message to show when it couldn't.
export function SayBox({
  id,
  disabled = false,
  autoFocus = false,
  onSending,
  say,
  onFailed,
  placeholder = "Or tell me…",
  suggestions = [],
}: {
  id: string;
  disabled?: boolean;
  autoFocus?: boolean;
  onSending?: (text: string) => void;
  say: (text: string) => Promise<void>;
  onFailed?: () => void;
  placeholder?: string;
  // Things to say, one tap each, shown above the box.
  suggestions?: string[];
}) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const fieldId = `card-say-${id}`;

  const send = async (given?: string) => {
    const value = (given ?? text).trim();
    if (!value || busy) return;
    setBusy(true);
    setError(null);
    onSending?.(value);
    try {
      await say(value);
      setText("");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Couldn't send that. Try again.");
      onFailed?.();
    } finally {
      setBusy(false);
    }
  };

  return (
    <form
      className="mt-3"
      onSubmit={(e) => {
        e.preventDefault();
        void send();
      }}
    >
      {suggestions.length > 0 && (
        <div className="mb-2 flex flex-wrap gap-2" role="group" aria-label="Ask">
          {suggestions.map((a) => (
            <button
              key={a}
              type="button"
              disabled={busy || disabled}
              onClick={() => void send(a)}
              className="rounded-full border border-line px-3 py-1 text-sm text-fg hover:bg-surface disabled:opacity-40"
            >
              {a}
            </button>
          ))}
        </div>
      )}
      <label htmlFor={fieldId} className="sr-only">
        Or tell me
      </label>
      <div className="flex items-end gap-2 rounded-xl border border-line bg-surface px-2.5 py-2 focus-within:ring-2 focus-within:ring-accent/40">
        <textarea
          id={fieldId}
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !isImeComposing(e) && !e.shiftKey) {
              e.preventDefault();
              void send();
            }
          }}
          rows={1}
          maxLength={500}
          autoFocus={autoFocus}
          disabled={busy || disabled}
          placeholder={placeholder}
          className={FIELD}
        />
        <button
          type="submit"
          disabled={busy || disabled || !text.trim()}
          aria-label="Send"
          className="flex h-8 w-8 flex-shrink-0 items-center justify-center rounded-lg bg-accent text-white disabled:opacity-40"
        >
          {busy ? (
            <span aria-hidden="true" className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-white/40 border-t-white" />
          ) : (
            <span aria-hidden="true">↑</span>
          )}
        </button>
      </div>
      {error && (
        <p role="alert" className="mt-1 text-sm text-red-500">
          {error}
        </p>
      )}
    </form>
  );
}

// "Or tell me…" on a Needs you card (POST /alerts/{id}/say). Also the whole
// of a watch row's "Correct it" (AwarenessPanels).
export function TellMe({
  alertId,
  seenPlan = "",
  disabled = false,
  autoFocus = false,
  onSending,
  onSaid,
  onFailed,
  placeholder,
  suggestions,
  boxId,
}: {
  alertId: number;
  // The plan the card shows as they speak.
  seenPlan?: string;
  disabled?: boolean;
  autoFocus?: boolean;
  onSending?: (text: string) => void;
  onSaid: (result: SayResult, said: string) => void;
  onFailed?: () => void;
  placeholder?: string;
  suggestions?: string[];
  // Two boxes for one card (on the card and in its panel) need their own ids.
  boxId?: string;
}) {
  return (
    <SayBox
      id={boxId ?? String(alertId)}
      disabled={disabled}
      autoFocus={autoFocus}
      onSending={onSending}
      onFailed={onFailed}
      placeholder={placeholder}
      suggestions={suggestions}
      say={async (text) => onSaid(await sayOnCard(alertId, text, seenPlan), text)}
    />
  );
}

// What was said on a card, and what the Executive said back; their words
// just sent show with "On it…" until the answer comes.
export function Turns({
  turns,
  sending = null,
  children,
}: {
  turns: { who: "you" | "me"; text: string }[];
  sending?: string | null;
  children?: React.ReactNode;
}) {
  if (turns.length === 0 && !sending && !children) return null;
  return (
    <div className="mt-3 space-y-2 border-t border-line/60 pt-3" aria-live="polite">
      {turns.map((t, i) =>
        t.who === "you" ? (
          <div key={i} className="ml-8 rounded-xl bg-accent/10 px-3 py-2 text-[15px] leading-snug text-fg break-words">
            {t.text}
          </div>
        ) : (
          <p key={i} className="text-[15px] leading-snug text-fg break-words">
            {t.text}
          </p>
        ),
      )}
      {sending && (
        <>
          <div className="ml-8 rounded-xl bg-accent/10 px-3 py-2 text-[15px] leading-snug text-fg break-words">{sending}</div>
          <p className="text-[15px] text-fg-muted">On it…</p>
        </>
      )}
      {children}
    </div>
  );
}

// Follows work started from the card until it ends, and says how it went.
function Working({ approval }: { approval: AlertApproval }) {
  const [now, setNow] = useState(approval);
  useEffect(() => {
    if (now.status !== "running") return;
    const started = Date.now();
    const timer = setInterval(() => {
      if (Date.now() - started > APPROVAL_POLL_MAX_MS) {
        clearInterval(timer);
        return;
      }
      getAlertApproval(approval.id)
        .then((a) => {
          setNow(a);
          if (a.status !== "running") clearInterval(timer);
        })
        .catch(() => { /* try again on the next tick */ });
    }, APPROVAL_POLL_MS);
    return () => clearInterval(timer);
  }, [approval.id, now.status]);
  const href = chatHref(now.session_id);
  const text =
    now.status === "running" ? "Working on it…" : now.status === "done" ? `Done. ${now.outcome === "Done." ? "" : now.outcome}`.trim() : `It didn't finish. ${now.outcome}`.trim();
  return (
    <p className={`text-[15px] leading-snug ${now.status === "failed" ? "text-red-500" : "text-fg"}`} aria-live="polite">
      {now.status === "running" && (
        <span aria-hidden="true" className="mr-2 inline-block h-3 w-3 animate-spin rounded-full border-2 border-fg-subtle/40 border-t-fg-subtle align-[-1px]" />
      )}
      {text}
      {href && (
        <Link href={href} className="ml-2 text-sm text-accent hover:underline">
          {now.status === "running" ? "Watch it" : "See what I did"}
        </Link>
      )}
    </p>
  );
}

// How long a card follows the Executive's answer before it stops asking: a
// little past the 30 minutes after which the server reads a line still
// working as failed (card_talk.TALK_STALE_S), so the card always settles.
const TALK_POLL_MS = 2500;
const TALK_POLL_MAX_MS = 31 * 60 * 1000;
// What the card shows of the conversation; the panel shows all of it.
const ON_CARD = 2;

// What a watch found for the card, each with its link.
function Finds({ finds }: { finds: CardFind[] }) {
  if (finds.length === 0) return null;
  return (
    <div className="mt-3">
      <div className="mb-1 text-xs font-semibold uppercase tracking-wide text-fg-subtle">What I found</div>
      <ul className="divide-y divide-line/60 rounded-xl border border-line bg-surface/40">
        {finds.map((f, i) => (
          <li key={`${i}-${f.title}`} className="flex items-start gap-3 px-3 py-2 text-[15px] leading-snug text-fg">
            <span className="min-w-0 flex-1 break-words">{f.title}</span>
            {f.url && (
              <a
                href={f.url}
                target="_blank"
                rel="noopener noreferrer nofollow"
                className="flex-shrink-0 text-sm font-semibold text-accent hover:underline"
              >
                Open ↗
              </a>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}

// The Executive's answer: its own words with links that open in a new tab.
function Answer({ text }: { text: string }) {
  return (
    <div className="text-[15px] leading-snug text-fg break-words [&_a]:font-semibold [&_a]:text-accent [&_a:hover]:underline [&_ol]:list-decimal [&_ol]:pl-5 [&_p+p]:mt-2 [&_ul]:list-disc [&_ul]:pl-5">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          a: ({ href, children }) => (
            <a href={href} target="_blank" rel="noopener noreferrer nofollow">
              {children}
            </a>
          ),
          // An image from another site never loads by itself: its URL could
          // carry what the answer quotes (see loadsInline).
          img: ({ src, alt }) =>
            loadsInline(src) ? (
              // eslint-disable-next-line @next/next/no-img-element
              <img src={src as string} alt={alt ?? ""} />
            ) : typeof src === "string" && src ? (
              <a href={src} target="_blank" rel="noopener noreferrer nofollow">
                {alt || "Image"}
              </a>
            ) : null,
        }}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}

// The conversation on a card: their lines on the right, the Executive's
// answers (or "Working on it…" while it answers) on the left.
function TalkLines({ lines, sending }: { lines: CardLine[]; sending: string | null }) {
  return (
    <div className="space-y-2" aria-live="polite">
      {lines.map((t, i) =>
        t.who === "you" ? (
          <div key={i} className="ml-8 rounded-xl bg-accent/10 px-3 py-2 text-[15px] leading-snug text-fg break-words">
            {t.text}
          </div>
        ) : t.state === "working" ? (
          <p key={i} className="text-[15px] text-fg-muted">
            <span aria-hidden="true" className="mr-2 inline-block h-3 w-3 animate-spin rounded-full border-2 border-fg-subtle/40 border-t-fg-subtle align-[-1px]" />
            Working on it…
            {chatHref(t.session_id ?? null) && (
              <Link href={chatHref(t.session_id ?? null) as string} className="ml-2 text-sm text-accent hover:underline">
                Watch it
              </Link>
            )}
          </p>
        ) : (
          <div key={i} className={`mr-8 rounded-xl bg-surface px-3 py-2 ${t.state === "failed" ? "text-red-500" : ""}`}>
            <Answer text={t.text} />
            {t.state !== "failed" && chatHref(t.session_id ?? null) && (
              <Link href={chatHref(t.session_id ?? null) as string} className="mt-1 inline-block text-xs text-fg-subtle hover:underline">
                See what I did
              </Link>
            )}
          </div>
        ),
      )}
      {sending && (
        <>
          <div className="ml-8 rounded-xl bg-accent/10 px-3 py-2 text-[15px] leading-snug text-fg break-words">{sending}</div>
          <p className="text-[15px] text-fg-muted">On it…</p>
        </>
      )}
    </div>
  );
}

// Suggestions under the conversation on a watch's card.
const WATCH_ASKS = ["Send me the links", "Why did you raise this?", "Look for more"];

export default function CardTalk({
  proposal,
  view,
  disabled = false,
  onPick,
  onSaid,
  onSkip,
}: {
  proposal: ProposalItem;
  view: CardView;
  disabled?: boolean;
  // A tap on an option: Approve with its plan, or send it as the answer.
  onPick?: (option: CardOption) => void;
  // What was said on the card was taken: the card as it reads now.
  onSaid?: (result: SayResult) => void;
  // The card's Skip, offered again at the bottom of the panel.
  onSkip?: { label: string; onSelect: () => void };
}) {
  // What they just said, shown with "On it…" until the card comes back.
  const [sending, setSending] = useState<string | null>(null);
  const [approval, setApproval] = useState<AlertApproval | null>(null);
  // What was said when it closed the card: no card comes back to carry it.
  const [last, setLast] = useState<{ you: string; me: string } | null>(null);
  const [open, setOpen] = useState(false);
  const turns: CardLine[] = [
    ...(view.turns ?? []),
    ...(last ? [{ who: "you" as const, text: last.you }, { who: "me" as const, text: last.me }] : []),
  ];
  const options = view.options ?? [];
  const finds = view.finds ?? [];
  const going = approval !== null;
  const working = turns.some((t) => t.state === "working");

  // Follow the Executive's answer until it is in.
  const onSaidRef = useRef(onSaid);
  useEffect(() => {
    onSaidRef.current = onSaid;
  }, [onSaid]);
  useEffect(() => {
    if (!working) return;
    const started = Date.now();
    const timer = setInterval(() => {
      if (Date.now() - started > TALK_POLL_MAX_MS) {
        clearInterval(timer);
        return;
      }
      getCard(proposal.alert_id)
        .then((card) => {
          if (card === null || !(card.view?.turns ?? []).some((t) => t.state === "working")) clearInterval(timer);
          onSaidRef.current?.({ reply: "", card, approval: null });
        })
        .catch(() => { /* try again on the next tick */ });
    }, TALK_POLL_MS);
    return () => clearInterval(timer);
  }, [working, proposal.alert_id]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  const said = (boxId: string, placeholder: string, autoFocus = false, suggestions: string[] = []) =>
    view.tell_me && !going ? (
      <TellMe
        alertId={proposal.alert_id}
        boxId={boxId}
        seenPlan={view.plan_title && view.plan ? view.plan : ""}
        disabled={disabled || working}
        autoFocus={autoFocus}
        placeholder={placeholder}
        suggestions={suggestions}
        onSending={setSending}
        onFailed={() => setSending(null)}
        onSaid={(r, words) => {
          if (r.card === null) setLast({ you: words, me: r.reply });
          setSending(null);
          if (r.approval) setApproval(r.approval);
          onSaid?.(r);
        }}
      />
    ) : null;

  const optionButtons = (where: string) =>
    options.length > 0 && onPick && !going ? (
      <div className="mt-3 flex flex-col gap-2" role="group" aria-label="Options">
        {options.map((o, i) => (
          <button
            key={`${where}-${i}-${o.label}`}
            type="button"
            disabled={disabled || sending !== null || working}
            onClick={() => onPick(o)}
            className={`${buttonClass(i === 0 ? "primary" : "secondary", "md")} h-auto w-full flex-col items-start justify-start py-2 text-left`}
          >
            <span>{o.label}</span>
            {/* What another option does, in full: the first one's is
                under What I'll do. */}
            {o.action === "approve" && i > 0 && o.plan && (
              <span className="mt-0.5 whitespace-pre-wrap break-words text-sm font-normal opacity-80">{o.plan}</span>
            )}
          </button>
        ))}
      </div>
    ) : null;

  const shown = turns.slice(-ON_CARD);
  const more = turns.length > ON_CARD;

  return (
    <div>
      <Finds finds={finds} />
      {view.plan && view.plan_title && <Section title={view.plan_title}>{view.plan}</Section>}

      {(turns.length > 0 || sending || approval) && (
        <div className="mt-3 border-t border-line/60 pt-3">
          <TalkLines lines={shown} sending={open ? null : sending} />
          {approval && <div className="mt-2"><Working approval={approval} /></div>}
          {turns.length > 0 && (
            <button
              type="button"
              onClick={() => setOpen(true)}
              className="mt-2 text-sm font-semibold text-accent hover:underline"
            >
              {more ? `See all ${turns.length} messages` : "Open the conversation"}
            </button>
          )}
        </div>
      )}

      {optionButtons("card")}
      {said(String(proposal.alert_id), turns.length > 0 ? "Reply…" : "Or tell me…")}

      {open && (
        <>
          <div className="fixed inset-0 z-40 bg-black/30" aria-hidden="true" onClick={() => setOpen(false)} />
          <div
            role="dialog"
            aria-modal="true"
            aria-label={`Talking about: ${proposal.headline}`}
            className="fixed inset-x-0 bottom-0 z-50 flex max-h-[88vh] flex-col rounded-t-2xl bg-surface-elevated shadow-2xl sm:inset-y-0 sm:left-auto sm:right-0 sm:max-h-none sm:w-[440px] sm:rounded-none sm:border-l sm:border-line"
          >
            <div className="flex items-start gap-3 border-b border-line/60 px-4 py-3">
              <div className="min-w-0 flex-1">
                <div className="truncate text-base font-semibold text-fg">{proposal.headline}</div>
                {view.noticed && <div className="truncate text-xs text-fg-muted">{view.noticed}</div>}
              </div>
              <button
                type="button"
                onClick={() => setOpen(false)}
                aria-label="Close"
                className="flex h-8 w-8 flex-shrink-0 items-center justify-center rounded-lg text-xl text-fg-muted hover:bg-surface"
              >
                ×
              </button>
            </div>
            <div className="min-h-0 flex-1 overflow-y-auto px-4 py-3">
              <Finds finds={finds} />
              <div className="mt-3">
                <TalkLines lines={turns} sending={sending} />
                {approval && <div className="mt-2"><Working approval={approval} /></div>}
              </div>
            </div>
            <div className="border-t border-line/60 px-4 pb-4 pt-1">
              {said(`panel-${proposal.alert_id}`, "Reply…", true, finds.length > 0 ? WATCH_ASKS : [])}
              {optionButtons("panel")}
              {onSkip && (
                <button
                  type="button"
                  onClick={() => {
                    setOpen(false);
                    onSkip.onSelect();
                  }}
                  disabled={disabled}
                  className={`${buttonClass("secondary", "md")} mt-2 w-full`}
                >
                  {onSkip.label}
                </button>
              )}
            </div>
          </div>
        </>
      )}
    </div>
  );
}
