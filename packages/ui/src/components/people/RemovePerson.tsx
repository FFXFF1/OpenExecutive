"use client";

import { useEffect, useMemo, useState } from "react";

import Button from "@/components/ui/Button";
import { Spinner } from "@/components/ui/Spinner";
import {
  archivePerson,
  getLikelySame,
  listPeople,
  mergePerson,
  type LikelySame,
  type Person,
} from "@/lib/api";

// Delete a wrong entry on People, or fold it into the right one ("q117",
// kept from Quinton's address, merged into Quinton). Shown at the foot of
// the card to whoever may edit it. When the server thinks the entry is
// someone else on People, it asks at the top first.

export function deleteLine(name: string): string {
  return `Delete ${name}? They come off People and I won't add them again. Past chats stay.`;
}

export function mergeLine(from: string, into: string): string {
  return `Merge ${from} into ${into}? ${into} gets ${from}'s email and contact details, and ${from} is deleted.`;
}

// "Not the same" is kept per pair in this browser, so the question doesn't
// come back on every visit.
const NOT_SAME_KEY = "people.notSame";

function notSame(): string[] {
  try {
    const raw = JSON.parse(localStorage.getItem(NOT_SAME_KEY) ?? "[]");
    return Array.isArray(raw) ? raw.filter((k): k is string => typeof k === "string") : [];
  } catch {
    return [];
  }
}

function rememberNotSame(a: number, b: number): void {
  try {
    const keys = [...new Set([...notSame(), `${a}:${b}`])].slice(-200);
    localStorage.setItem(NOT_SAME_KEY, JSON.stringify(keys));
  } catch {
    // Private window or storage off: it is hidden until the page reloads.
  }
}

/** "Is this the same person as Quinton?" with Merge, when the server
 *  finds a likely duplicate. */
export function SamePersonNotice({ person, onMerged }: { person: Person; onMerged: (into: Person) => void }) {
  // Kept with the id they are for, so another person's card never shows them.
  const [likely, setLikely] = useState<{ id: number; rows: LikelySame[] } | null>(null);
  const [hiddenFor, setHiddenFor] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    void getLikelySame(person.id).then((rows) => {
      if (live) setLikely({ id: person.id, rows });
    });
    return () => {
      live = false;
    };
  }, [person.id]);

  const top = likely?.id === person.id ? likely.rows.find((r) => !notSame().includes(`${person.id}:${r.id}`)) : undefined;
  if (!top || hiddenFor === person.id) return null;
  const same = top;

  async function merge() {
    if (!window.confirm(mergeLine(person.full_name, same.full_name))) return;
    setBusy(true);
    setErr(null);
    try {
      onMerged(await mergePerson(person.id, same.id));
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Couldn't merge them");
      setBusy(false);
    }
  }

  return (
    <div className="mb-4 p-4 rounded-xl border border-amber-500/30 bg-amber-500/10 text-[15px] text-fg">
      <p>Is this the same person as {top.full_name}?</p>
      <div className="mt-3 flex flex-wrap gap-2">
        <Button size="sm" variant="primary" disabled={busy} onClick={() => void merge()}>
          {busy ? "Merging…" : `Merge into ${top.full_name}`}
        </Button>
        <Button size="sm" variant="ghost" disabled={busy} onClick={() => {
            rememberNotSame(person.id, same.id);
            setHiddenFor(person.id);
          }}>
          Not the same
        </Button>
      </div>
      {err && <p className="mt-2 text-sm text-rose-500">{err}</p>}
    </div>
  );
}

/** "Wrong person?" with Merge into… and Delete, at the foot of the card. */
export default function RemovePerson({
  person,
  onDeleted,
  onMerged,
}: {
  person: Person;
  onDeleted: () => void;
  onMerged: (into: Person) => void;
}) {
  const [picking, setPicking] = useState(false);
  const [people, setPeople] = useState<Person[] | null>(null);
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    if (!picking || people) return;
    listPeople({ includeContacts: true })
      .then(setPeople)
      .catch(() => setPeople([]));
  }, [picking, people]);

  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (people ?? [])
      .filter((p) => p.id !== person.id && !p.archived && !p.is_principal)
      .filter((p) => !q || p.full_name.toLowerCase().includes(q) || (p.email ?? "").toLowerCase().includes(q))
      .slice(0, 8);
  }, [people, query, person.id]);

  async function remove() {
    if (!window.confirm(deleteLine(person.full_name))) return;
    setBusy(true);
    setErr(null);
    try {
      await archivePerson(person.id);
      onDeleted();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Couldn't delete them");
      setBusy(false);
    }
  }

  async function merge(into: Person) {
    if (!window.confirm(mergeLine(person.full_name, into.full_name))) return;
    setBusy(true);
    setErr(null);
    try {
      onMerged(await mergePerson(person.id, into.id));
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Couldn't merge them");
      setBusy(false);
    }
  }

  return (
    <section className="mt-6 pt-4 border-t border-line" aria-label="Remove this person">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-[15px] text-fg-muted mr-auto">Wrong person, or here twice?</span>
        <Button size="sm" disabled={busy} onClick={() => setPicking((v) => !v)} aria-expanded={picking}>
          Merge into…
        </Button>
        <Button size="sm" variant="danger" disabled={busy} onClick={() => void remove()}>
          {busy && !picking ? "Deleting…" : "Delete"}
        </Button>
      </div>
      {picking && (
        <div className="mt-3 rounded-xl border border-line bg-surface-elevated p-3">
          <input
            autoFocus
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Who is it really?"
            aria-label="Find the right person"
            className="w-full h-10 px-3 rounded-lg bg-surface-input/60 border border-line text-[15px] text-fg placeholder-fg-subtle focus:outline-none focus:border-accent"
          />
          {people === null ? (
            <div className="mt-2"><Spinner /></div>
          ) : shown.length === 0 ? (
            <p className="mt-2 text-sm text-fg-muted">No one by that name.</p>
          ) : (
            <ul className="mt-2 flex flex-col">
              {shown.map((p) => (
                <li key={p.id}>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void merge(p)}
                    className="w-full text-left px-2 py-2 rounded-lg hover:bg-surface-hover text-[15px] text-fg disabled:opacity-50"
                  >
                    {p.full_name}
                    {p.email && <span className="ml-2 text-sm text-fg-muted">{p.email}</span>}
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
      {err && <p className="mt-2 text-sm text-rose-500">{err}</p>}
    </section>
  );
}
