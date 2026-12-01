"use client";

// A person's card on their page: one line per fact (who they are to you,
// role, company, email, phone and the rest), each changed where it is with
// its pencil. What the Executive filled in shows under the line it changed,
// with Undo. Who may change what is the page's to say (`canEdit`,
// `reachLocked`, `showsRelationship`, `showsDetails`); the API decides all
// the same.

import { type FormEvent, type ReactNode, useState } from "react";

import Icon from "@/components/Icon";
import Button from "@/components/ui/Button";
import {
  decideContactChange,
  updatePerson,
  type ContactChange,
  type ContactDetail,
  type DetailKind,
  type Person,
  type PersonPatch,
} from "@/lib/api";
import { addedByLine, changeReason, DETAIL_LABELS, detailHref, detailText, fieldChange } from "@/lib/contactChanges";

const INPUT_CLS =
  "w-full h-11 px-3 rounded-xl bg-surface-input/60 border border-line text-[15px] text-fg placeholder-fg-subtle focus:outline-none focus:border-accent";

// The ones a card offers to add, in this order.
const ADDABLE: DetailKind[] = ["mobile", "phone", "website", "linkedin", "social", "address"];

const PLACEHOLDERS: Record<DetailKind, string> = {
  phone: "+1 555 010 0100",
  mobile: "+1 555 010 0100",
  website: "example.com",
  linkedin: "linkedin.com/in/name",
  social: "x.com/name",
  address: "100 Main St, Springfield",
};

// A few to tap; anything can be typed.
const RELATIONSHIPS = ["Spouse", "Son", "Daughter", "Parent", "Friend", "Client", "Vendor", "Investor", "Advisor", "Accountant"];

export const CHANNELS = [
  { value: "any", label: "Where they last talked" },
  { value: "email", label: "Email" },
  { value: "slack", label: "Slack" },
  { value: "discord", label: "Discord" },
  { value: "telegram", label: "Telegram" },
];

function shortDate(iso: string): string {
  const when = new Date(iso);
  return Number.isNaN(when.getTime()) ? "" : when.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

type Editing =
  | { kind: "text"; field: "relationship" | "role" | "company" }
  | { kind: "email" }
  | { kind: "detail"; detail: DetailKind; index: number | null }
  | { kind: "reach" };

export default function PersonCard({
  person,
  canEdit,
  reachLocked = false,
  showsRelationship = false,
  showsDetails = true,
  changes,
  reach,
  reachExtra,
  onSaved,
  onChangesChanged,
  children,
}: {
  person: Person;
  // Whether the viewer may change this person at all.
  canEdit: boolean;
  // Their sign-in address and other addresses stay as they are here.
  reachLocked?: boolean;
  // Who they are to the principal: the API shows it to the principal only,
  // so anyone else sees "" and must not be offered to "Add" over it.
  showsRelationship?: boolean;
  // Whether the viewer sees their phone, website and the rest. When the API
  // hides them, a detail saved here would replace the ones it hid.
  showsDetails?: boolean;
  // What the Executive changed about them (empty when the viewer doesn't see it).
  changes: ContactChange[];
  // How messages reach them, in a sentence.
  reach: string;
  // Under the reach line (a link to Settings, say).
  reachExtra?: ReactNode;
  onSaved: (p: Person) => void;
  // After an Undo: the person and the changes to load again.
  onChangesChanged: () => void;
  // More lines at the end of the card (reply habits, say).
  children?: ReactNode;
}) {
  const [editing, setEditing] = useState<Editing | null>(null);
  const [draft, setDraft] = useState("");
  const [draft2, setDraft2] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [historyOf, setHistoryOf] = useState<string | null>(null);
  const details = person.details ?? [];
  const aliases = person.email_aliases ?? [];
  const contact = person.kind === "contact";

  function open(next: Editing, value: string, value2 = "") {
    setEditing(next);
    setDraft(value);
    setDraft2(value2);
    setError(null);
  }

  function close() {
    setEditing(null);
    setError(null);
  }

  async function save(patch: PersonPatch) {
    setBusy(true);
    setError(null);
    try {
      onSaved(await updatePerson(person.id, patch));
      setEditing(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Couldn't save");
    } finally {
      setBusy(false);
    }
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    if (!editing || busy) return;
    const value = draft.trim();
    if (editing.kind === "text") {
      void save({ [editing.field]: value });
    } else if (editing.kind === "email") {
      void save({
        email: value || null,
        email_aliases: draft2.split(/[\s,;]+/).map((a) => a.trim()).filter(Boolean),
      });
    } else if (editing.kind === "detail") {
      const next: ContactDetail[] = [...details];
      if (editing.index === null) {
        if (value) next.push({ kind: editing.detail, value });
      } else if (value) {
        next[editing.index] = { kind: editing.detail, value };
      } else {
        next.splice(editing.index, 1);
      }
      void save({ details: next });
    } else {
      void save({ preferred_channel: draft });
    }
  }

  async function undo(id: number) {
    setBusy(true);
    try {
      await decideContactChange(id, "undo");
    } catch {
      // Already undone or gone: loading again shows how it stands.
    } finally {
      setBusy(false);
      onChangesChanged();
    }
  }

  // Under a line: what I set there and why, with Undo, and the older ones.
  function madeBy(field: ContactChange["field"], value?: string, key: string = field) {
    const made = fieldChange(changes, field, value);
    if (!made) return null;
    const older = changes
      .filter(
        (c) =>
          c.action === "update" &&
          c.field === field &&
          c.id !== made.latest.id &&
          c.status === "applied" &&
          // A detail line (its own key) has its own history: the changes to
          // or from its value, not another number of the same kind.
          (key === field || value === undefined || c.new_value === value || c.old_value === value),
      )
      .sort((a, b) => b.created_at.localeCompare(a.created_at));
    return (
      <div className="text-[13px] text-fg-subtle mt-0.5">
        {changeReason(made.latest).replace(/\.$/, "")}
        {shortDate(made.latest.created_at) ? `, ${shortDate(made.latest.created_at)}` : ""}
        {/* Not while a line is open: an Undo reloads the lines under it. */}
        {canEdit && !editing && (
          <>
            {" · "}
            <button type="button" disabled={busy} onClick={() => void undo(made.latest.id)} className="font-semibold text-accent hover:underline">
              Undo
            </button>
          </>
        )}
        {older.length > 0 && (
          <>
            {" · "}
            <button
              type="button"
              aria-expanded={historyOf === key}
              onClick={() => setHistoryOf(historyOf === key ? null : key)}
              className="font-semibold text-accent hover:underline"
            >
              History ({older.length + 1})
            </button>
          </>
        )}
        {historyOf === key && (
          <ul className="mt-1 space-y-0.5">
            {older.map((c) => (
              <li key={c.id}>
                {shortDate(c.created_at)}: {c.old_value ? `"${c.old_value}" to ` : ""}&quot;{c.new_value}&quot;. {changeReason(c)}
              </li>
            ))}
          </ul>
        )}
      </div>
    );
  }

  function pencil(label: string, onClick: () => void) {
    if (!canEdit) return null;
    return (
      <button
        type="button"
        onClick={onClick}
        aria-label={label}
        className="shrink-0 -mr-2 h-9 w-9 flex items-center justify-center rounded-lg text-fg-subtle hover:text-accent hover:bg-surface-overlay"
      >
        <Icon name="pencil" size="w-4 h-4" />
      </button>
    );
  }

  function editor(label: string, field: ReactNode, extra?: ReactNode) {
    return (
      <form onSubmit={submit} className="flex-1 min-w-0 space-y-2" aria-label={`Change ${label}`}>
        {field}
        {extra}
        {error && <p className="text-sm text-rose-500">{error}</p>}
        <div className="flex gap-2">
          <Button type="submit" variant="primary" size="sm" disabled={busy}>
            {busy ? "Saving…" : "Save"}
          </Button>
          <Button type="button" size="sm" disabled={busy} onClick={close}>
            Cancel
          </Button>
        </div>
      </form>
    );
  }

  function textInput(label: string, placeholder = "", maxLength = 200) {
    return (
      <input
        autoFocus
        value={draft}
        aria-label={label}
        maxLength={maxLength}
        placeholder={placeholder}
        onChange={(e) => setDraft(e.target.value)}
        onKeyDown={(e) => e.key === "Escape" && close()}
        className={INPUT_CLS}
      />
    );
  }

  function row(key: string, label: string, body: ReactNode, edit: ReactNode) {
    return (
      <li key={key} className="flex flex-col sm:flex-row sm:items-start gap-x-4 gap-y-0.5 py-3">
        <span className="sm:w-28 shrink-0 text-[13px] text-fg-subtle sm:pt-0.5">{label}</span>
        <div className="flex-1 min-w-0 flex items-start gap-2">{body}{edit}</div>
      </li>
    );
  }

  function textRow(field: "relationship" | "role" | "company", label: string, placeholder: string) {
    const value = (person[field] ?? "").trim();
    const isEditing = editing?.kind === "text" && editing.field === field;
    if (isEditing) {
      return row(
        field,
        label,
        editor(
          label,
          textInput(label, placeholder, field === "relationship" ? 80 : 200),
          field === "relationship" ? (
            <div className="flex flex-wrap gap-1.5" aria-label="Pick one">
              {RELATIONSHIPS.map((r) => (
                <button
                  key={r}
                  type="button"
                  onClick={() => setDraft(r)}
                  className={`h-8 px-3 rounded-full border text-sm ${draft === r ? "border-accent bg-accent/10 text-fg" : "border-line text-fg-muted hover:text-fg"}`}
                >
                  {r}
                </button>
              ))}
            </div>
          ) : null,
        ),
        null,
      );
    }
    if (!value && !canEdit) return null;
    return row(
      field,
      label,
      <div className="flex-1 min-w-0">
        {value ? (
          <p className="text-[15px] text-fg break-words">{value}</p>
        ) : (
          <button type="button" onClick={() => open({ kind: "text", field }, "")} className="text-[15px] text-fg-subtle hover:text-accent">
            Add
          </button>
        )}
        {value && field !== "company" && madeBy(field, value)}
      </div>,
      pencil(`Change ${label.toLowerCase()}`, () => open({ kind: "text", field }, value)),
    );
  }

  const missing = ADDABLE.filter((k) => !details.some((d) => d.kind === k));
  const added = addedByLine(changes, shortDate);
  const addChange = changes.find((c) => c.action === "add" && c.status === "applied" && c.reason !== "asked");

  return (
    <section className="rounded-2xl border border-line bg-surface-elevated px-5" aria-label="Details">
      <ul className="divide-y divide-line">
        {showsRelationship && !person.is_principal && textRow("relationship", "Relationship", "Wife, son, accountant…")}
        {textRow("role", "Role", contact ? "CFO" : "Head of Marketing")}
        {textRow("company", "Company", "Acme Corp")}

        {editing?.kind === "email"
          ? row(
              "email",
              "Email",
              editor(
                "email",
                <input
                  autoFocus
                  type="email"
                  value={draft}
                  aria-label="Email"
                  onChange={(e) => setDraft(e.target.value)}
                  onKeyDown={(e) => e.key === "Escape" && close()}
                  className={INPUT_CLS}
                />,
                <label className="text-sm text-fg-muted flex flex-col gap-1.5">
                  Other addresses, one a line
                  <textarea
                    value={draft2}
                    rows={2}
                    onChange={(e) => setDraft2(e.target.value)}
                    className={`${INPUT_CLS} h-auto py-2.5`}
                  />
                  <span className="text-[13px] text-fg-subtle">Mail from these reaches them. Only the first address signs in.</span>
                </label>,
              ),
              null,
            )
          : (person.email || aliases.length > 0 || (canEdit && !reachLocked)) &&
            row(
              "email",
              "Email",
              <div className="flex-1 min-w-0">
                {person.email ? (
                  <a href={`mailto:${person.email}`} className="text-[15px] text-fg break-words hover:text-accent">
                    {person.email}
                  </a>
                ) : canEdit && !reachLocked ? (
                  <button type="button" onClick={() => open({ kind: "email" }, "", aliases.join("\n"))} className="text-[15px] text-fg-subtle hover:text-accent">
                    Add
                  </button>
                ) : (
                  <p className="text-[15px] text-fg-subtle">No email</p>
                )}
                {aliases.map((a) => (
                  <div key={a}>
                    <p className="text-sm text-fg-muted break-words">{a}</p>
                    {/* Each address I added has its own Undo. */}
                    {madeBy("email_alias", a.toLowerCase(), `alias-${a}`)}
                  </div>
                ))}
              </div>,
              reachLocked ? null : pencil("Change email", () => open({ kind: "email" }, person.email ?? "", aliases.join("\n"))),
            )}

        {details.map((d, i) => {
          const label = DETAIL_LABELS[d.kind];
          if (editing?.kind === "detail" && editing.index === i) {
            return row(`d${i}`, label, editor(label, textInput(label, PLACEHOLDERS[d.kind], 300), <p className="text-[13px] text-fg-subtle">Clear it and save to take it off.</p>), null);
          }
          const href = detailHref(d);
          return row(
            `d${i}`,
            label,
            <div className="flex-1 min-w-0">
              {href ? (
                <a
                  href={href}
                  className="text-[15px] text-accent hover:underline break-words"
                  {...(href.startsWith("https:") ? { target: "_blank", rel: "noopener noreferrer" } : {})}
                >
                  {detailText(d)}
                </a>
              ) : (
                <p className="text-[15px] text-fg break-words">{detailText(d)}</p>
              )}
              {madeBy(d.kind, d.value, `d${i}`)}
            </div>,
            pencil(`Change ${label.toLowerCase()}`, () => open({ kind: "detail", detail: d.kind, index: i }, d.value)),
          );
        })}
        {editing?.kind === "detail" && editing.index === null &&
          row("new", DETAIL_LABELS[editing.detail], editor(DETAIL_LABELS[editing.detail], textInput(DETAIL_LABELS[editing.detail], PLACEHOLDERS[editing.detail], 300)), null)}

        {editing?.kind === "reach"
          ? row(
              "reach",
              "Reach them",
              editor(
                "how to reach them",
                <select
                  autoFocus
                  value={draft}
                  aria-label="Send to them"
                  onChange={(e) => setDraft(e.target.value)}
                  className={INPUT_CLS}
                >
                  {CHANNELS.map((c) => (
                    <option key={c.value} value={c.value}>
                      {c.label}
                    </option>
                  ))}
                </select>,
              ),
              null,
            )
          : row(
              "reach",
              "Reach them",
              <div className="flex-1 min-w-0">
                <p className="text-[15px] text-fg break-words">{reach}</p>
                {reachExtra}
              </div>,
              pencil("Change how to reach them", () => open({ kind: "reach" }, person.preferred_channel || "any")),
            )}

        {canEdit && showsDetails && missing.length > 0 && !editing && (
          <li className="py-3 flex flex-col sm:flex-row gap-x-4">
            <span className="sm:w-28 shrink-0" />
            <div className="flex flex-wrap gap-1.5" aria-label="Add a detail">
              {missing.map((k) => (
                <button
                  key={k}
                  type="button"
                  onClick={() => open({ kind: "detail", detail: k, index: null }, "")}
                  className="h-8 px-3 rounded-full border border-dashed border-line text-sm font-medium text-accent hover:border-accent"
                >
                  + {DETAIL_LABELS[k]}
                </button>
              ))}
            </div>
          </li>
        )}
        {added && addChange && (
          <li className="py-3 text-[13px] text-fg-subtle">
            {added}
            {canEdit && !editing && (
              <>
                {" "}
                <button type="button" disabled={busy} onClick={() => void undo(addChange.id)} className="font-semibold text-accent hover:underline">
                  Undo
                </button>
              </>
            )}
          </li>
        )}
      </ul>
      {children}
    </section>
  );
}
