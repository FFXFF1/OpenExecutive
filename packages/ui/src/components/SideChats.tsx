"use client";

// A person's main chat with the Executive and the side chats it starts
// there (memory/side_chats.py): the small line a side chat leaves in the main
// chat, the bar at the top of a side chat, and "Where things stand" (the
// open work and the summary of older talk the Executive keeps in view).

import { useEffect, useState } from "react";
import {
  getMainChat,
  saveMainChatSoFar,
  type MainChat,
  type SideChat,
  type SideChatState,
  type SideChatStatus,
} from "@/lib/api";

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

const LINE_ICON: Record<SideChatStatus, string> = { working: "→", needs_you: "!", done: "✓" };

/** A line in the main chat about one of its side chats. */
export function SideChatLine({
  text,
  status,
  onOpen,
}: {
  text: string;
  status: SideChatStatus;
  onOpen?: () => void;
}) {
  return (
    <div className="mb-4 flex items-center gap-3 rounded-xl border border-line bg-surface-elevated px-3 py-2 text-sm sm:ml-11">
      <span
        aria-hidden
        className={`flex h-6 w-6 flex-shrink-0 items-center justify-center rounded-full text-xs font-bold ${STATUS_CHIP[status]}`}
      >
        {LINE_ICON[status]}
      </span>
      <span className="min-w-0 flex-1 text-fg-muted">{text}</span>
      {onOpen && (
        <button type="button" onClick={onOpen} className="flex-shrink-0 text-sm font-semibold text-accent hover:underline">
          {status === "needs_you" ? "Answer" : "Open"}
        </button>
      )}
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
  version,
  executive,
  onOpenChat,
}: {
  /** Changes when the chat does, to read it again. */
  version: number;
  executive: string;
  onOpenChat?: (id: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [main, setMain] = useState<MainChat | null>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    getMainChat()
      .then((m) => {
        if (live) setMain(m);
      })
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [version]);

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
      setMain(await saveMainChatSoFar(editing));
      setEditing(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't save that");
    } finally {
      setSaving(false);
    }
  }

  return (
    <section aria-label="Where things stand" className="mb-6 rounded-2xl border border-line bg-surface-elevated text-sm">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center gap-3 px-4 py-2.5 text-left"
      >
        <span className="font-semibold text-fg">Where things stand</span>
        <span className="min-w-0 flex-1 truncate text-fg-muted">{summary}</span>
        <span aria-hidden className="text-fg-subtle">{open ? "▴" : "▾"}</span>
      </button>
      {open && (
        <div className="space-y-4 border-t border-line px-4 py-3">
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
