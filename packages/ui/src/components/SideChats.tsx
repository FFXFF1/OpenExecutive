"use client";

// A person's main chat with the Executive and the side chats it starts
// there (memory/side_chats.py): the small line a side chat leaves in the main
// chat, the bar at the top of a side chat, and "Where things stand" (the
// open work and the summary of older talk the Executive keeps in view).

import { useState } from "react";
import {
  saveMainChatSoFar,
  type MainChat,
  type SideChat,
  type SideChatState,
  type SideChatStatus,
} from "@/lib/api";
import { leadNameOf, lineAfterTitle, showsAsCard } from "@/lib/sideChatLines";

const STATUS_LABEL: Record<SideChatStatus, string> = {
  working: "Working",
  needs_you: "Needs you",
  done: "Done",
};

const STATUS_CHIP: Record<SideChatStatus, string> = {
  working: "bg-accent/10 text-accent",
  needs_you: "bg-amber-500/15 text-amber-700 dark:text-amber-300",
  done: "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300",
};

/** The round badge of who has the work: the specialist's initial, or the
 *  Executive's for a regular side chat. */
export function LeadBadge({ leadName, executive, className = "" }: { leadName: string; executive: string; className?: string }) {
  const name = leadName || executive || "Executive";
  return (
    <span
      aria-hidden
      className={`inline-flex h-6 w-6 flex-shrink-0 items-center justify-center rounded-full text-[11px] font-bold ${
        leadName ? "bg-surface-overlay text-fg" : "bg-accent text-white"
      } ${className}`}
    >
      {name.slice(0, 1).toUpperCase()}
    </span>
  );
}

export function StatusChip({ status }: { status: SideChatStatus }) {
  return (
    <span className={`inline-flex flex-shrink-0 items-center rounded-full px-2 py-0.5 text-xs font-semibold ${STATUS_CHIP[status]}`}>
      {STATUS_LABEL[status]}
    </span>
  );
}

/** A line in the main chat about one of its side chats. "Started" and
 *  "Passed to" lines are one row; a side chat that is done or needs the
 *  person comes back as a small card with its title, where it stands, what
 *  it found and the way into it. */
export function SideChatLine({
  text,
  status,
  lead,
  chat,
  latest,
  executive,
  onOpen,
}: {
  text: string;
  status: SideChatStatus;
  /** The note's lead (registry name), "" for the Executive. */
  lead?: string;
  /** The side chat it is about, when the main chat still lists it. */
  chat?: SideChat;
  /** The newest line about that side chat: its card shows the full report. */
  latest?: boolean;
  executive: string;
  onOpen?: () => void;
}) {
  const leadName = chat?.lead_name ?? leadNameOf(lead);
  if (!chat || !showsAsCard({ status, text }, chat, Boolean(latest))) {
    return (
      <div className="mb-4 flex items-center gap-3 rounded-xl border border-line bg-surface-elevated px-3 py-2.5 text-sm sm:ml-11">
        <LeadBadge leadName={leadName} executive={executive} />
        <span className="min-w-0 flex-1 text-fg-muted">{text}</span>
        {onOpen && (
          <button type="button" onClick={onOpen} className="flex-shrink-0 text-sm font-semibold text-accent hover:underline">
            {status === "needs_you" && latest ? "Answer" : "Open"}
          </button>
        )}
      </div>
    );
  }
  const said = lineAfterTitle(text, chat);
  const report = chat.report;
  return (
    <div className="mb-4 rounded-2xl border border-line bg-surface-elevated px-4 py-3 text-sm sm:ml-11">
      <div className="flex items-center gap-2">
        <LeadBadge leadName={chat.lead_name} executive={executive} />
        <span className="min-w-0 truncate font-semibold text-fg">
          {chat.lead_name ? `${chat.lead_name}: ${chat.title}` : chat.title}
        </span>
        <StatusChip status={status} />
      </div>
      <ul className="mt-2 list-disc space-y-1 pl-9 text-fg">
        <li>{said}</li>
        {report && report !== said && <li className="text-fg-muted">{report}</li>}
      </ul>
      {onOpen && (
        <button
          type="button"
          onClick={onOpen}
          className={`mt-3 ml-8 min-h-[2rem] rounded-lg px-3 text-sm font-semibold ${
            status === "needs_you" ? "bg-accent text-white hover:bg-accent/90" : "border border-line text-fg hover:bg-surface-hover"
          }`}
        >
          {status === "needs_you" ? "Answer" : `See ${chat.lead_name ? `${chat.lead_name}'s` : "the"} chat`}
        </button>
      )}
    </div>
  );
}

/** What an empty main chat says: how it works, and asks to try. */
export const MAIN_CHAT_EXAMPLES = [
  "Get three quotes for moving our office next month and tell me which fits our budget",
  "Call my top customer to confirm Thursday's meeting and tell me what they say",
  "Find flights to Denver on the 12th, morning only, and give me two options",
];

export function MainChatIntro({ executive, onTry }: { executive: string; onTry: (text: string) => void }) {
  const name = executive || "the Executive";
  return (
    <div className="mb-8 w-full max-w-lg rounded-2xl border border-line bg-surface-elevated px-5 py-4 text-left text-sm">
      <h3 className="font-semibold text-fg">How your main chat works</h3>
      <p className="mt-1 text-fg-muted">
        Ask {name} anything here. Quick questions get answered here. Bigger work, like calls, quotes or bookings,
        gets its own side chat: a line here says who has it, and the result comes back here for you to decide.
      </p>
      <p className="mt-3 text-xs font-semibold uppercase tracking-wider text-fg-subtle">Try one</p>
      <ul className="mt-2 space-y-2">
        {MAIN_CHAT_EXAMPLES.map((ask) => (
          <li key={ask}>
            <button
              type="button"
              onClick={() => onTry(ask)}
              className="w-full rounded-xl border border-line px-3 py-2 text-left text-fg-muted hover:bg-surface-hover hover:text-fg"
            >
              {ask}
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** The top of a side chat: who leads it, where it stands, and the way back. */
export function SideChatBar({
  side,
  executive,
  onBack,
}: {
  side: SideChatState;
  executive: string;
  onBack?: () => void;
}) {
  return (
    <div className="mb-6 flex flex-wrap items-center gap-x-3 gap-y-2 rounded-2xl border border-line bg-surface-elevated px-4 py-2.5 text-sm">
      <LeadBadge leadName={side.lead_name} executive={executive} />
      <span className="min-w-0 flex-1 text-fg-muted">
        {side.lead_name ? (
          <>
            <b className="font-semibold text-fg">{side.lead_name}</b> leads this chat and reports back to your main chat.
          </>
        ) : (
          <>Started from your main chat. Updates go back there.</>
        )}
      </span>
      <StatusChip status={side.status} />
      {onBack && side.main_session_id && (
        <button type="button" onClick={onBack} className="flex-shrink-0 font-semibold text-accent hover:underline">
          ← Back to {executive || "your main chat"}
        </button>
      )}
    </div>
  );
}

function OpenWorkRow({ chat, executive, onOpen }: { chat: SideChat; executive: string; onOpen?: () => void }) {
  return (
    <li className="flex items-start gap-2.5">
      <LeadBadge leadName={chat.lead_name} executive={executive} className="mt-0.5" />
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2">
          {onOpen ? (
            <button type="button" onClick={onOpen} className="min-w-0 truncate text-left font-semibold text-fg hover:underline">
              {chat.title}
            </button>
          ) : (
            <span className="min-w-0 truncate font-semibold text-fg">{chat.title}</span>
          )}
          <StatusChip status={chat.status} />
        </div>
        <div className="text-xs text-fg-muted">
          {chat.lead_name || executive}
          {chat.line ? ` · ${chat.line}` : ""}
        </div>
      </div>
    </li>
  );
}

/** "Where things stand" in the main chat: the open work and the summary of
 *  older talk, which the Executive reads every turn. The summary can be
 *  corrected in the person's own words. */
export function WhereThingsStand({
  main,
  onSaved,
  executive,
  onOpenChat,
}: {
  /** The main chat as last read (Chat reads it again as the chat changes). */
  main: MainChat | null;
  onSaved: (main: MainChat) => void;
  executive: string;
  onOpenChat?: (id: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const work = main?.side_chats ?? [];
  const waiting = work.filter((c) => c.status === "needs_you").length;
  const going = work.filter((c) => c.status === "working").length;
  const summary =
    [going ? `${going} working` : "", waiting ? `${waiting} need${waiting === 1 ? "s" : ""} you` : ""]
      .filter(Boolean)
      .join(" · ") || "Nothing open";

  async function save() {
    if (editing === null) return;
    setSaving(true);
    setError(null);
    try {
      onSaved(await saveMainChatSoFar(editing));
      setEditing(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't save that");
    } finally {
      setSaving(false);
    }
  }

  return (
    <section aria-label="Where things stand" className="sticky top-0 z-[5] mb-6 rounded-2xl border border-line bg-surface-elevated text-sm shadow-sm">
      <button
        type="button"
        aria-expanded={open}
        aria-label="Where things stand"
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center gap-3 px-4 py-2.5 text-left"
      >
        <LeadBadge leadName="" executive={executive} className="h-8 w-8 text-sm" />
        <span className="min-w-0 flex-1">
          <span className="block font-semibold text-fg">{main?.title || executive || "Your main chat"}</span>
          <span className="block truncate text-xs text-fg-muted">
            Your main chat · <span className="sm:hidden">{summary}</span>
            <span className="hidden sm:inline">
              {going ? `${going} working` : work.length ? `${work.length} side chat${work.length === 1 ? "" : "s"}` : summary}
            </span>
          </span>
        </span>
        {waiting > 0 && (
          <span className="hidden flex-shrink-0 rounded-full bg-amber-500/15 px-2 py-0.5 sm:inline text-xs font-semibold text-amber-700 dark:text-amber-300">
            {waiting} need{waiting === 1 ? "s" : ""} you
          </span>
        )}
        <span className="flex-shrink-0 rounded-full border border-accent/40 px-2.5 py-0.5 text-xs font-semibold text-accent">
          <span className="hidden sm:inline">Where things stand </span>
          <span className="sm:hidden">Status </span>
          {open ? "▴" : "▾"}
        </span>
      </button>
      {open && (
        <div className="max-h-[60vh] space-y-4 overflow-y-auto border-t border-line px-4 py-3">
          <div>
            <h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-fg-subtle">Open work</h3>
            {work.length === 0 ? (
              <p className="text-fg-muted">
                Nothing yet. Ask for something bigger and {executive || "the Executive"} gives it its own chat here.
              </p>
            ) : (
              <ul className="space-y-2.5">
                {work.map((c) => (
                  <OpenWorkRow
                    key={c.session_id}
                    chat={c}
                    executive={executive}
                    onOpen={onOpenChat ? () => onOpenChat(c.session_id) : undefined}
                  />
                ))}
              </ul>
            )}
          </div>
          <div>
            <h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-fg-subtle">So far</h3>
            {editing !== null ? (
              <div className="space-y-2">
                <label htmlFor="so-far-edit" className="sr-only">
                  So far
                </label>
                <textarea
                  id="so-far-edit"
                  value={editing}
                  maxLength={2000}
                  rows={4}
                  onChange={(e) => setEditing(e.target.value)}
                  className="w-full rounded-xl border border-line bg-surface px-3 py-2 text-fg focus:border-accent/60 focus:outline-none focus:ring-2 focus:ring-accent/20"
                />
                {error && <p className="text-xs text-red-500">{error}</p>}
                <div className="flex gap-2">
                  <button
                    type="button"
                    onClick={() => void save()}
                    disabled={saving}
                    className="min-h-[2rem] rounded-lg bg-accent px-3 font-semibold text-white disabled:opacity-50"
                  >
                    {saving ? "Saving…" : "Save"}
                  </button>
                  <button type="button" onClick={() => setEditing(null)} className="min-h-[2rem] rounded-lg px-3 text-fg-muted hover:text-fg">
                    Cancel
                  </button>
                </div>
              </div>
            ) : (
              <>
                <p className="whitespace-pre-wrap text-fg">
                  {main?.so_far || "Nothing yet. Once this chat gets long, the earlier talk is kept here in short."}
                </p>
                <button
                  type="button"
                  onClick={() => setEditing(main?.so_far ?? "")}
                  className="mt-1 text-xs font-semibold text-accent hover:underline"
                >
                  Correct this
                </button>
              </>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
