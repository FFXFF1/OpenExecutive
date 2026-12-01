"use client";

// Contacts the Executive keeps up to date (people/contact_keeper.py): the
// "Keep my contacts up to date" switch on People (what it changed is under
// Needs a look, components/people/PeopleNeeds.tsx), and on a person's own
// page what it filled in and what it remembers. The principal's alone.

import { useState } from "react";

import Button from "@/components/ui/Button";
import {
  decideContactChange,
  editContactNote,
  removeContactNote,
  setContactKeeperMode,
  type ContactChange,
  type ContactChanges as ContactChangesData,
  type ContactKeeperMode,
  type ContactNote,
} from "@/lib/api";
import {
  addedByLine,
  changeReason,
  contactActivityLines,
  fieldLabel,
  keeperBlocked,
} from "@/lib/contactChanges";

const MODES: { id: ContactKeeperMode; label: string }[] = [
  { id: "on", label: "On" },
  { id: "ask", label: "Ask me first" },
  { id: "off", label: "Off" },
];

export function ContactKeeperSwitch({
  data,
  onChanged,
}: {
  data: ContactChangesData;
  onChanged: (next?: ContactChangesData) => void;
}) {
  const waiting = data.mode !== "off" ? keeperBlocked(data.status) : null;
  return (
    <section className="rounded-2xl border border-line bg-surface-elevated p-5 mb-4">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="min-w-0">
          <h2 className="text-[15px] font-semibold text-fg">Keep my contacts up to date</h2>
          <p className="text-sm text-fg-muted mt-0.5">
            I add people you email or meet, and fill in names and roles from their own emails.
          </p>
          {waiting && <p className="text-sm text-amber-500 mt-1">{waiting}</p>}
        </div>
        <div role="radiogroup" aria-label="Keep my contacts up to date" className="flex shrink-0 self-start rounded-xl border border-line overflow-hidden">
          {MODES.map((m) => (
            <button
              key={m.id}
              type="button"
              role="radio"
              aria-checked={data.mode === m.id}
              onClick={() => data.mode !== m.id && setContactKeeperMode(m.id).then(onChanged, () => onChanged())}
              className={`px-3 py-2 text-sm ${data.mode === m.id ? "bg-accent/15 text-fg font-semibold" : "text-fg-muted hover:text-fg"}`}
            >
              {m.label}
            </button>
          ))}
        </div>
      </div>
    </section>
  );
}

function shortDate(iso: string): string {
  const when = new Date(iso);
  return Number.isNaN(when.getTime()) ? "" : when.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

/** On a contact's own page: how they were added and what was filled in,
 * each with an Undo. Nothing when the Executive changed nothing. */
export function PersonContactChanges({
  changes,
  onChanged,
}: {
  changes: ContactChange[];
  onChanged: () => void;
}) {
  const standing = changes.filter((c) => c.status === "applied");
  const added = addedByLine(standing, shortDate);
  const add = standing.find((c) => c.action === "add" && c.reason !== "asked");
  const updates = standing.filter((c) => c.action === "update");
  if (!added && updates.length === 0) return null;
  const undo = (id: number) => decideContactChange(id, "undo").then(onChanged, onChanged);
  return (
    <section className="rounded-2xl border border-line bg-surface-elevated px-5 py-1 mb-4" aria-label="Changes I made">
      {added && add && (
        <p className="py-3 text-sm text-fg-muted">
          <span className="font-semibold text-fg">{added.split(". ")[0]}.</span> {added.split(". ").slice(1).join(". ")}{" "}
          <button type="button" onClick={() => undo(add.id)} className="font-semibold text-accent hover:underline">
            Undo
          </button>
        </p>
      )}
      {updates.map((c) => (
        <div key={c.id} className="flex items-start justify-between gap-3 py-3 border-t border-line first:border-t-0">
          <div className="min-w-0">
            <div className="text-[12px] font-bold uppercase tracking-wide text-fg-subtle">
              {fieldLabel(c.field)}
            </div>
            <div className="text-[15px] text-fg mt-0.5 break-words">{c.new_value}</div>
            <div className="text-[13px] text-fg-subtle mt-0.5">
              {c.old_value ? `Was "${c.old_value}". ` : ""}
              {changeReason(c)}
            </div>
          </div>
          <button type="button" onClick={() => undo(c.id)} className="shrink-0 text-sm font-semibold text-accent hover:underline">
            Undo
          </button>
        </div>
      ))}
    </section>
  );
}

/** On a person's own page (contact or teammate, for the principal only):
 * what the Executive remembers about them, from
 * your own mail and meetings. Nothing when it knows nothing yet. */
export function PersonContactNote({
  note,
  personId,
  onChange,
  compact = false,
}: {
  note: ContactNote | null;
  personId?: number;
  onChange?: (note: ContactNote | null) => void;
  // Under the person's card: two lines with More, three topics, one line of
  // when you were last in touch.
  compact?: boolean;
}) {
  const [editing, setEditing] = useState(false);
  const [more, setMore] = useState(false);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const canEdit = personId !== undefined && onChange !== undefined;
  const lines = note ? contactActivityLines(note, shortDate) : [];
  const empty = !note || (!note.note && note.topics.length === 0 && lines.length === 0);
  if (empty && !editing && !canEdit) return null;

  const save = async () => {
    if (personId === undefined || !onChange) return;
    setBusy(true);
    setError("");
    try {
      onChange(await editContactNote(personId, draft));
      setEditing(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't save the note");
    } finally {
      setBusy(false);
    }
  };
  const remove = async () => {
    if (personId === undefined || !onChange || !note) return;
    setBusy(true);
    setError("");
    try {
      await removeContactNote(personId);
      onChange({ ...note, note: "", topics: [], edited_by_you: false });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't remove the note");
    } finally {
      setBusy(false);
    }
  };

  if (empty && !editing) {
    return (
      <div className="mb-4">
        <button
          onClick={() => {
            setDraft("");
            setEditing(true);
          }}
          className="min-h-touch text-sm font-medium text-accent hover:underline"
        >
          Add a note about them
        </button>
      </div>
    );
  }

  return (
    <section className="rounded-2xl border border-line bg-surface-elevated px-5 py-4 mb-4" aria-label="What I remember">
      <div className="flex items-center justify-between gap-3">
        <div className="text-[12px] font-bold uppercase tracking-wide text-fg-subtle">What I remember</div>
        {canEdit && !editing && (
          <div className="flex gap-3">
            <button
              onClick={() => {
                setDraft(note?.note ?? "");
                setEditing(true);
              }}
              className="min-h-touch text-sm font-medium text-accent hover:underline"
            >
              Edit
            </button>
            {note?.note && (
              <button
                onClick={() => void remove()}
                disabled={busy}
                className="min-h-touch text-sm text-fg-muted hover:text-fg"
              >
                Remove
              </button>
            )}
          </div>
        )}
      </div>
      {editing ? (
        <div className="mt-2 space-y-2">
          <textarea
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            rows={3}
            maxLength={400}
            aria-label="What to remember about them"
            className="w-full rounded-md border border-line bg-surface px-3 py-2 text-[15px] text-fg"
          />
          <div className="flex gap-2">
            <Button variant="primary" size="sm" className="!h-10" disabled={busy || !draft.trim()} onClick={() => void save()}>
              {busy ? "Saving…" : "Save"}
            </Button>
            <Button variant="secondary" size="sm" className="!h-10" disabled={busy} onClick={() => setEditing(false)}>
              Cancel
            </Button>
          </div>
        </div>
      ) : (
        note?.note && (
          <p className={`text-[15px] text-fg mt-1.5 break-words ${compact && !more ? "line-clamp-2" : ""}`}>{note.note}</p>
        )
      )}
      {error && <p className="mt-2 text-sm text-fg-muted">{error}</p>}
      {!editing && note && note.topics.length > 0 && (
        <ul className="flex flex-wrap items-center gap-1.5 mt-2.5" aria-label="Good to ask about">
          {compact && <li className="text-[13px] text-fg-subtle">Ask about</li>}
          {(compact && !more ? note.topics.slice(0, 3) : note.topics).map((t) => (
            <li key={t} className="rounded-full border border-line px-2.5 py-0.5 text-[13px] text-fg-muted">
              {t}
            </li>
          ))}
        </ul>
      )}
      {!editing && lines.length > 0 && compact && !more && (
        <p className="mt-2.5 text-[13px] text-fg-subtle">{lines[0]}</p>
      )}
      {!editing && lines.length > 0 && (!compact || more) && (
        <ul className="mt-2.5 space-y-0.5 text-[13px] text-fg-subtle">
          {lines.map((l) => (
            <li key={l}>{l}</li>
          ))}
        </ul>
      )}
      {/* Two lines hold about 60 characters on a phone. Also with no note written: the rest of the topics and lines. */}
      {!editing && compact && note && (note.note.length > 60 || note.topics.length > 3 || lines.length > 1) && (
        <button type="button" onClick={() => setMore((m) => !m)} className="mt-1 text-sm font-medium text-accent hover:underline">
          {more ? "Less" : "More"}
        </button>
      )}
      <p className="mt-2.5 text-[12px] text-fg-subtle">
        {compact
          ? "Only you see this."
          : note?.edited_by_you
          ? "Your words. It keeps them as you wrote them. Only you see this."
          : "From your own emails and meetings. Only you see this."}
      </p>
    </section>
  );
}
