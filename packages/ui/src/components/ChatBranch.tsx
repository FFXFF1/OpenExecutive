"use client";

// Moving a chat on into a new chat when the talk changed topic: the note
// left where messages moved out, and the background a moved chat carried
// over (memory/chat_branch.py).

import type { CarriedFrom, MovedOut } from "@/lib/api";

const ARROW = "↗";

export function MovedNote({
  moved,
  busy,
  onOpen,
  onUndo,
}: {
  moved: MovedOut;
  busy: boolean;
  onOpen: () => void;
  /** Whoever made the move; absent for someone the chat is shared with. */
  onUndo?: () => void;
}) {
  const count = moved.message_count;
  return (
    <div className="mb-8 flex items-center gap-3 rounded-2xl border border-dashed border-line bg-surface-elevated px-4 py-3 text-sm sm:ml-11">
      <span aria-hidden className="flex h-8 w-8 flex-shrink-0 items-center justify-center rounded-lg bg-accent/10 text-accent">
        {ARROW}
      </span>
      <div className="min-w-0 flex-1">
        <div className="truncate font-semibold text-fg">Moved to “{moved.title}”</div>
        <div className="text-xs text-fg-muted">
          {count} message{count === 1 ? "" : "s"}
          {onUndo && (
            <>
              {" · "}
              <button type="button" onClick={onUndo} disabled={busy} className="underline hover:text-fg disabled:opacity-50">
                Undo
              </button>
            </>
          )}
        </div>
      </div>
      <button type="button" onClick={onOpen} className="flex-shrink-0 text-sm font-semibold text-accent hover:underline">
        Open →
      </button>
    </div>
  );
}

export function CarriedCard({
  carried,
  onOpen,
}: {
  carried: CarriedFrom;
  onOpen?: () => void;
}) {
  const lines = carried.summary
    .split("\n")
    .map((l) => l.replace(/^\s*-\s*/, "").trim())
    .filter(Boolean);
  return (
    <details open className="mb-8 rounded-2xl border border-line bg-surface-elevated px-4 py-3 text-sm text-fg-muted">
      <summary className="flex cursor-pointer list-none items-center gap-2 text-xs">
        <span aria-hidden>↖</span>
        <span>
          Carried over from{" "}
          {carried.title && onOpen ? (
            <button type="button" onClick={onOpen} className="font-semibold text-accent hover:underline">
              {carried.title}
            </button>
          ) : (
            <span className="font-semibold text-fg">{carried.title ?? "an earlier chat"}</span>
          )}
        </span>
      </summary>
      {lines.length > 0 && (
        <>
          <ul className="mt-2 list-disc space-y-1 pl-5 text-fg">
            {lines.map((l, i) => (
              <li key={i}>{l}</li>
            ))}
          </ul>
          <p className="mt-2 text-xs">I&apos;ll use this as background. The rest stays in that chat.</p>
        </>
      )}
    </details>
  );
}
