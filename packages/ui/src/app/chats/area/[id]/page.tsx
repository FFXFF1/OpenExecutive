"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { useParams, useRouter } from "next/navigation";
import Link from "next/link";
import Icon from "@/components/Icon";
import Button, { buttonClass } from "@/components/ui/Button";
import OverflowMenu from "@/components/ui/OverflowMenu";
import { ChatRow } from "@/components/sessions/ChatHistory";
import { focusAreaDot } from "@/components/sessions/FocusAreaList";
import { useSessions } from "@/components/sessions/SessionsContext";
import { PageSpinner } from "@/components/ui/Spinner";
import { usePageCrumb } from "@/components/shell/PageCrumb";
import {
  getFocusArea,
  listChatTopics,
  listDocuments,
  listPeople,
  ungroupChatTopic,
  updateFocusArea,
  type ChatTopic,
  type CompanyDoc,
  type FocusArea,
  type Person,
} from "@/lib/api";

const MAX_NOTES = 4000;

type Loaded = { id: number; area: FocusArea } | { id: number; error: string };

// One focus area: its chats, and what the Executive keeps in mind in them
// (the person's notes, company documents and people). New chat here starts a
// chat filed under it, so its first answer already knows all of that.
export default function FocusAreaPage() {
  const params = useParams();
  const id = Number(typeof params.id === "string" ? params.id : NaN);
  const router = useRouter();
  const { sessions, refresh, remove } = useSessions();
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [topics, setTopics] = useState<ChatTopic[]>([]);
  const [version, setVersion] = useState(0);

  useEffect(() => {
    refresh();
  }, [refresh]);

  useEffect(() => {
    if (!Number.isFinite(id)) return;
    let live = true;
    getFocusArea(id)
      .then((area) => {
        if (live) setLoaded({ id, area });
      })
      .catch((err: unknown) => {
        if (live) setLoaded({ id, error: err instanceof Error ? err.message : "Couldn't open this focus area." });
      });
    listChatTopics()
      .then((res) => {
        if (live) setTopics(res.topics);
      })
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [id, version]);

  const current = loaded && loaded.id === id ? loaded : null;
  const area = current && "area" in current ? current.area : null;
  usePageCrumb(area?.name ?? null);

  const chats = useMemo(() => sessions.filter((s) => s.topic_id === id), [sessions, id]);
  const changed = useCallback(() => {
    refresh();
    setVersion((v) => v + 1);
  }, [refresh]);

  const save = useCallback(
    async (patch: Parameters<typeof updateFocusArea>[1]) => {
      const next = await updateFocusArea(id, patch);
      setLoaded({ id: next.id, area: next });
      if (next.id !== id) router.replace(`/chats/area/${next.id}`);
      return next;
    },
    [id, router],
  );

  if (!current) return <PageSpinner label="Loading focus area" />;
  if (!area) {
    return (
      <div className="px-4 sm:px-6 py-8 max-w-3xl mx-auto">
        <Link href="/chats" className="text-sm text-fg-muted hover:text-fg">
          ← Chats
        </Link>
        <p className="mt-4 text-[15px] text-fg-muted">{"error" in current ? current.error : ""}</p>
      </div>
    );
  }

  return (
    <div className="flex flex-col h-full bg-surface text-fg">
      <main className="flex-1 overflow-y-auto px-4 sm:px-6 py-6">
        <div className="max-w-5xl mx-auto">
          <Link href="/chats" className="text-sm text-fg-muted hover:text-fg">
            ← Chats
          </Link>
          <Header area={area} onSave={save} onChanged={changed} />

          <div className="mt-5 grid gap-5 lg:grid-cols-[minmax(0,1fr)_300px] lg:items-start">
            <section aria-labelledby="area-chats" className="min-w-0 order-2 lg:order-1">
              <h2 id="area-chats" className="px-1 mb-2 text-sm font-semibold text-fg-muted">
                Chats <span className="font-normal text-fg-subtle">{chats.length}</span>
              </h2>
              {chats.length === 0 ? (
                <p className="rounded-2xl border border-dashed border-line px-4 py-6 text-[15px] text-fg-muted">
                  No chats here yet. Start one with New chat here, or move a chat in from its ⋯ menu.
                </p>
              ) : (
                <div className="space-y-2">
                  {chats.map((s) => (
                    <ChatRow
                      key={s.session_id}
                      session={s}
                      topics={topics}
                      onSelect={(sid) => router.push(`/?session=${encodeURIComponent(sid)}`)}
                      onDelete={remove}
                      onChanged={changed}
                    />
                  ))}
                </div>
              )}
            </section>
            <KnowsPanel area={area} onSave={save} />
          </div>
        </div>
      </main>
    </div>
  );
}

function Header({
  area,
  onSave,
  onChanged,
}: {
  area: FocusArea;
  onSave: (patch: Parameters<typeof updateFocusArea>[1]) => Promise<FocusArea>;
  onChanged: () => void;
}) {
  const router = useRouter();
  const [renaming, setRenaming] = useState(false);
  const [name, setName] = useState(area.name);
  const [error, setError] = useState<string | null>(null);

  // An area with no chat has nothing left once it stops being one, so the
  // menu deletes it instead of leaving notes nobody can reach.
  const remove = async () => {
    setError(null);
    try {
      await ungroupChatTopic(area.id);
      router.push("/chats");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't delete this focus area.");
    }
  };

  const run = async (patch: Parameters<typeof updateFocusArea>[1]) => {
    setError(null);
    try {
      await onSave(patch);
      setRenaming(false);
      onChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't save this focus area.");
    }
  };

  return (
    <div className="mt-2">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <div className="flex min-w-0 flex-[1_1_16rem] items-center gap-3">
          <span aria-hidden className={`h-3 w-3 flex-shrink-0 rounded-sm ${focusAreaDot(area.id)}`} />
          {renaming ? (
            <form
              className="flex min-w-0 flex-1 items-center gap-2"
              onSubmit={(e) => {
                e.preventDefault();
                if (name.trim()) void run({ name: name.trim().slice(0, 40) });
              }}
            >
              <input
                aria-label="Focus area name"
                autoFocus
                value={name}
                maxLength={40}
                onChange={(e) => setName(e.target.value)}
                className="h-10 min-w-0 flex-1 rounded-lg border border-line bg-surface px-3 text-lg font-semibold text-fg focus:outline-none focus:border-accent/60"
              />
              <Button type="submit" size="sm" variant="primary">
                Save
              </Button>
              <Button type="button" size="sm" onClick={() => setRenaming(false)}>
                Cancel
              </Button>
            </form>
          ) : (
            <h1 className="min-w-0 flex-1 truncate text-2xl sm:text-3xl font-bold tracking-tight text-fg">{area.name}</h1>
          )}
        </div>
        {!renaming && (
          <div className="flex items-center gap-2">
            {area.focus && (
              <Link
                href={`/?new=1&area=${area.id}`}
                className={buttonClass("primary", "md", "flex-shrink-0")}
              >
                <Icon name="plus" size="w-4 h-4" />
                New chat here
              </Link>
            )}
            <OverflowMenu
              label={`More actions for ${area.name}`}
              items={[
                {
                  label: "Rename",
                  onSelect: () => {
                    setName(area.name);
                    setRenaming(true);
                  },
                },
                !area.focus
                  ? { label: "Make it a focus area", onSelect: () => void run({ focus: true }) }
                  : area.chat_count === 0
                    ? { label: "Delete focus area", onSelect: () => void remove() }
                    : { label: "Stop being a focus area", onSelect: () => void run({ focus: false }) },
              ]}
            />
          </div>
        )}
      </div>
      <p className="mt-1 text-[15px] text-fg-muted">
        {area.focus
          ? "Only you see this. Every chat here starts with these notes, documents and people in mind."
          : "This is a plain topic now. Its notes, documents and people are kept but no chat reads them."}
      </p>
      {error && <p className="mt-2 text-sm text-red-500">{error}</p>}
    </div>
  );
}

// What the Executive keeps in mind in this area's chats.
function KnowsPanel({
  area,
  onSave,
}: {
  area: FocusArea;
  onSave: (patch: Parameters<typeof updateFocusArea>[1]) => Promise<FocusArea>;
}) {
  const [notes, setNotes] = useState(area.notes);
  const [savedNotes, setSavedNotes] = useState(area.notes);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [docs, setDocs] = useState<CompanyDoc[] | null>(null);
  const [people, setPeople] = useState<Person[] | null>(null);

  useEffect(() => {
    let live = true;
    listDocuments()
      .then((d) => {
        if (live) setDocs(d);
      })
      .catch(() => {
        if (live) setDocs([]);
      });
    listPeople({ includeContacts: true })
      .then((p) => {
        if (live) setPeople(p);
      })
      .catch(() => {
        if (live) setPeople([]);
      });
    return () => {
      live = false;
    };
  }, []);

  const run = async (patch: Parameters<typeof updateFocusArea>[1]) => {
    setBusy(true);
    setError(null);
    try {
      const next = await onSave(patch);
      setSavedNotes(next.notes);
      // Only a notes save resets the box: adding a document keeps what they typed.
      if (patch.notes !== undefined) setNotes(next.notes);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't save this focus area.");
    } finally {
      setBusy(false);
    }
  };

  const fileNames = area.files.map((f) => f.filename);
  const personIds = area.people.map((p) => p.id);
  const addableDocs = (docs ?? []).filter((d) => !fileNames.includes(d.filename));
  const addablePeople = (people ?? []).filter((p) => !personIds.includes(p.id));

  return (
    <aside
      aria-label="What the Executive keeps in mind here"
      className="order-1 lg:order-2 space-y-5 rounded-2xl border border-line bg-surface-elevated p-4"
    >
      <div>
        <label htmlFor="area-notes" className="text-xs font-semibold uppercase tracking-wide text-fg-subtle">
          Notes for the Executive
        </label>
        <textarea
          id="area-notes"
          value={notes}
          maxLength={Math.max(MAX_NOTES, area.notes.length)}
          rows={5}
          onChange={(e) => setNotes(e.target.value)}
          placeholder="Who's involved, what matters, what to avoid."
          className="mt-1 w-full rounded-lg border border-line bg-surface px-3 py-2 text-sm text-fg placeholder:text-fg-subtle focus:outline-none focus:border-accent/60"
        />
        {notes !== savedNotes && (
          <div className="mt-1 flex gap-2">
            <Button size="sm" variant="primary" disabled={busy} onClick={() => void run({ notes })}>
              {busy ? "Saving…" : "Save notes"}
            </Button>
            <Button size="sm" disabled={busy} onClick={() => setNotes(savedNotes)}>
              Cancel
            </Button>
          </div>
        )}
      </div>

      <div>
        <h3 className="text-xs font-semibold uppercase tracking-wide text-fg-subtle">Documents</h3>
        {area.files.length === 0 && <p className="mt-1 text-sm text-fg-subtle">None yet.</p>}
        <ul className="mt-1 space-y-1">
          {area.files.map((f) => (
            <li key={f.filename} className="flex items-center gap-2 text-sm">
              <Icon name="doc" size="w-4 h-4" className="flex-shrink-0 text-fg-subtle" />
              <span className={`min-w-0 flex-1 truncate ${f.missing ? "text-fg-subtle line-through" : "text-fg"}`}>
                {f.filename}
              </span>
              {f.missing && <span className="text-xs text-fg-subtle">Removed from Knowledge</span>}
              <button
                type="button"
                aria-label={`Take ${f.filename} off`}
                disabled={busy}
                onClick={() => void run({ files: fileNames.filter((n) => n !== f.filename) })}
                className="rounded p-1 text-fg-subtle hover:text-fg hover:bg-surface-overlay cursor-pointer"
              >
                <Icon name="close" size="w-3.5 h-3.5" />
              </button>
            </li>
          ))}
        </ul>
        {addableDocs.length > 0 ? (
          <select
            aria-label="Add a document"
            value=""
            disabled={busy}
            onChange={(e) => {
              if (e.target.value) void run({ files: [...fileNames, e.target.value] });
            }}
            className="mt-2 w-full h-9 rounded-lg border border-line bg-surface px-2 text-sm text-fg"
          >
            <option value="">Add a document…</option>
            {addableDocs.map((d) => (
              <option key={d.filename} value={d.filename}>
                {d.filename}
              </option>
            ))}
          </select>
        ) : (
          docs !== null &&
          area.files.length === 0 && (
            <p className="mt-1 text-sm text-fg-subtle">
              Upload files on <Link href="/knowledge" className="text-accent hover:underline">Knowledge</Link> to
              add them here.
            </p>
          )
        )}
      </div>

      <div>
        <h3 className="text-xs font-semibold uppercase tracking-wide text-fg-subtle">People</h3>
        {area.people.length === 0 && <p className="mt-1 text-sm text-fg-subtle">None yet.</p>}
        <ul className="mt-1 flex flex-wrap gap-1.5">
          {area.people.map((p) => (
            <li
              key={p.id}
              className="inline-flex items-center gap-1 rounded-full bg-surface-overlay pl-3 pr-1 py-0.5 text-sm text-fg"
              title={p.role || undefined}
            >
              {p.name}
              <button
                type="button"
                aria-label={`Take ${p.name} off`}
                disabled={busy}
                onClick={() => void run({ people: personIds.filter((pid) => pid !== p.id) })}
                className="rounded-full p-1 text-fg-subtle hover:text-fg cursor-pointer"
              >
                <Icon name="close" size="w-3 h-3" />
              </button>
            </li>
          ))}
        </ul>
        {addablePeople.length > 0 && (
          <select
            aria-label="Add a person"
            value=""
            disabled={busy}
            onChange={(e) => {
              if (e.target.value) void run({ people: [...personIds, Number(e.target.value)] });
            }}
            className="mt-2 w-full h-9 rounded-lg border border-line bg-surface px-2 text-sm text-fg"
          >
            <option value="">Add a person…</option>
            {addablePeople.map((p) => (
              <option key={p.id} value={p.id}>
                {p.full_name}
                {p.role ? ` · ${p.role}` : ""}
              </option>
            ))}
          </select>
        )}
      </div>
      {error && <p className="text-sm text-red-500">{error}</p>}
    </aside>
  );
}
