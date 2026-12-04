"use client";

// A waiting text's words on its card, the way an email draft's show: what
// they wrote (and anything newer), who it goes to, the reply as a text
// bubble with the sentences a change just wrote lightly marked, and "Edit
// the words myself". The card's own talk (tone taps, "Tell me what to
// change…", Undo) and buttons sit under it (StepTalk).

import { useState } from "react";

import { putStepSaid } from "@/lib/api";
import { highlightPieces } from "@/lib/replyCards";
import type { CardDetail } from "@/lib/cardDetails";
import { changedSentences, textParts } from "@/lib/textDraft";

/** What a change said on a text card did, for the card: the sentences it
 * wrote (marked), and Undo, which puts the words back as they read before
 * it (PUT /decisions/{id}/said). `before()` is called as words are said; it
 * returns what to call with the words once the card has loaded again, so a
 * change that left them as they were leaves nothing behind. */
export function useTextChanges(
  decisionId: number | null | undefined,
  message: string,
  said: Record<string, string>,
  reload: () => Promise<unknown>,
) {
  const [changed, setChanged] = useState<string[]>([]);
  const [undoTo, setUndoTo] = useState<Record<string, string> | null>(null);
  return {
    changed,
    before: () => {
      const was = { message, said };
      return (after: string | null) => {
        if (after == null || after === was.message) return;
        setChanged(changedSentences(was.message, after));
        setUndoTo(was.said);
      };
    },
    undo:
      undoTo && decisionId != null
        ? async () => {
            // What the card has now, so a change made elsewhere since is
            // not put back over.
            await putStepSaid(decisionId, undoTo, said);
            setUndoTo(null);
            setChanged([]);
            await reload();
          }
        : null,
  };
}

export default function TextDraft({
  details,
  changed = [],
  canEdit,
  disabled = false,
  onEdit,
}: {
  details: readonly CardDetail[];
  // Sentences the last change wrote.
  changed?: readonly string[];
  canEdit: boolean;
  disabled?: boolean;
  onEdit: () => void;
}) {
  const { quotes, to, message, rest } = textParts(details);
  const pieces = changed.length > 0 ? highlightPieces(message, [...changed]) : [{ text: message, changed: false }];
  return (
    <div className="mt-3">
      {quotes.map((q) => (
        <div key={q.field} className="mb-2">
          <div className="mb-0.5 text-xs font-semibold uppercase tracking-wide text-fg-subtle">{q.field}</div>
          <p className="whitespace-pre-wrap break-words border-l-[3px] border-line pl-3 text-[15px] leading-snug text-fg-muted">
            {q.value}
          </p>
        </div>
      ))}
      <div className="mb-0.5 text-xs font-semibold uppercase tracking-wide text-fg-subtle">Your reply</div>
      <p className="text-sm text-fg-muted break-words">
        To <span className="font-semibold text-fg">{to || "this conversation"}</span> · from your phone
      </p>
      {rest.map((d) => (
        <p key={d.field} className="text-sm text-fg-muted break-words">
          {d.field}: <span className="text-fg">{d.value}</span>
        </p>
      ))}
      <div className="mt-2 flex justify-end">
        <p className="max-w-[88%] whitespace-pre-wrap break-words rounded-2xl rounded-br-md bg-accent-strong px-3.5 py-2.5 text-[15px] leading-snug text-white">
          {pieces.map((p, i) =>
            p.changed ? (
              <mark key={i} className="rounded bg-white/25 px-0.5 text-white">
                {p.text}
              </mark>
            ) : (
              <span key={i}>{p.text}</span>
            ),
          )}
        </p>
      </div>
      {canEdit && (
        <div className="mt-1 flex justify-end">
          <button
            type="button"
            disabled={disabled}
            onClick={onEdit}
            className="text-sm text-accent hover:underline disabled:opacity-50"
          >
            Edit the words myself
          </button>
        </div>
      )}
    </div>
  );
}
