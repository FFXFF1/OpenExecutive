"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import Icon from "@/components/Icon";
import Button from "@/components/ui/Button";
import { createFocusArea, listFocusAreas, type ChatTopic } from "@/lib/api";

const MAX_NAME = 40;

/** One soft color per focus area, picked from its id so it stays put. */
export function focusAreaDot(id: number): string {
  const dots = ["bg-teal-500", "bg-violet-500", "bg-orange-500", "bg-sky-500", "bg-rose-500", "bg-lime-600"];
  return dots[id % dots.length];
}

// The caller's focus areas, on top of Chats: one card each, opening its
// page, and New focus area. With none yet, a line says what one is for.
export default function FocusAreaList({ version = 0 }: { version?: number }) {
  const router = useRouter();
  const [areas, setAreas] = useState<ChatTopic[] | null>(null);
  const [making, setMaking] = useState(false);
  const [name, setName] = useState("");
  const [notes, setNotes] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    listFocusAreas()
      .then((list) => {
        if (live) setAreas(list);
      })
      .catch(() => {
        // The section stays out of the way when the list can't load.
        if (live) setAreas([]);
      });
    return () => {
      live = false;
    };
  }, [version]);

  const make = async () => {
    const trimmed = name.trim();
    if (!trimmed) return;
    setBusy(true);
    setError(null);
    try {
      const area = await createFocusArea(trimmed.slice(0, MAX_NAME), notes.trim());
      router.push(`/chats/area/${area.id}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't make this focus area.");
      setBusy(false);
    }
  };

  if (areas === null) return null;

  return (
    <section aria-labelledby="focus-areas" className="mb-6">
      <div className="mb-2 flex items-center justify-between gap-3 px-1">
        <h2 id="focus-areas" className="text-sm font-semibold text-fg-muted">
          Focus areas {areas.length > 0 && <span className="font-normal text-fg-subtle">{areas.length}</span>}
        </h2>
        {!making && (
          <button
            type="button"
            onClick={() => setMaking(true)}
            className="inline-flex min-h-[32px] items-center gap-1 rounded-lg px-2 text-sm font-medium text-accent hover:bg-accent/10 cursor-pointer"
          >
            <Icon name="plus" size="w-4 h-4" />
            New focus area
          </button>
        )}
      </div>

      {making && (
        <form
          className="mb-3 space-y-2 rounded-2xl border border-line bg-surface-elevated p-4"
          onSubmit={(e) => {
            e.preventDefault();
            void make();
          }}
        >
          <label htmlFor="focus-area-name" className="block text-sm font-medium text-fg">
            Name
          </label>
          <input
            id="focus-area-name"
            autoFocus
            value={name}
            maxLength={MAX_NAME}
            onChange={(e) => setName(e.target.value)}
            placeholder="Lakeview property sale"
            className="w-full h-10 rounded-lg border border-line bg-surface px-3 text-[15px] text-fg placeholder:text-fg-subtle focus:outline-none focus:border-accent/60"
          />
          <label htmlFor="focus-area-notes" className="block pt-1 text-sm font-medium text-fg">
            Notes for the Executive <span className="font-normal text-fg-subtle">(optional)</span>
          </label>
          <textarea
            id="focus-area-notes"
            value={notes}
            onChange={(e) => setNotes(e.target.value)}
            rows={3}
            placeholder="Who's involved, what matters, what to avoid."
            className="w-full rounded-lg border border-line bg-surface px-3 py-2 text-[15px] text-fg placeholder:text-fg-subtle focus:outline-none focus:border-accent/60"
          />
          {error && <p className="text-sm text-red-500">{error}</p>}
          <div className="flex gap-2 pt-1">
            <Button type="submit" variant="primary" disabled={busy || !name.trim()}>
              {busy ? "Making…" : "Make focus area"}
            </Button>
            <Button
              type="button"
              variant="secondary"
              onClick={() => {
                setMaking(false);
                setName("");
                setNotes("");
                setError(null);
              }}
            >
              Cancel
            </Button>
          </div>
        </form>
      )}

      {areas.length === 0 && !making ? (
        <p className="px-1 text-sm text-fg-subtle">
          Keep a project or topic in one place. The Executive keeps its notes, files and people in mind in every chat
          there.
        </p>
      ) : (
        <div className="grid gap-2 sm:grid-cols-2">
          {areas.map((a) => (
            <Link
              key={a.id}
              href={`/chats/area/${a.id}`}
              className="flex items-center gap-3 rounded-xl border border-line bg-surface-elevated px-4 py-3 hover:border-accent/40 hover:bg-surface-overlay"
            >
              <span aria-hidden className={`h-2.5 w-2.5 flex-shrink-0 rounded-sm ${focusAreaDot(a.id)}`} />
              <span className="min-w-0 flex-1 truncate text-[15px] font-medium text-fg">{a.name}</span>
              <span className="flex-shrink-0 text-xs text-fg-subtle">
                {a.chat_count} chat{a.chat_count === 1 ? "" : "s"}
              </span>
            </Link>
          ))}
        </div>
      )}
    </section>
  );
}
