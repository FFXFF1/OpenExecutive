"use client";

import { useEffect, useState } from "react";

import Button from "@/components/ui/Button";
import { PageSpinner } from "@/components/ui/Spinner";
import {
  bringBackLearnedSkill,
  editLearnedSkill,
  forgetLearnedSkill,
  getLearnedSkill,
  listLearnedSkills,
  undoLearnedSkill,
  type LearnedSkill,
} from "@/lib/api";
import { changeLine, linesOf, shortWhen, skillBadge, skillUseLine } from "@/lib/skillLines";

import { EmptyState } from "./shared";

/** The longest step, watch-out or check line the server keeps. */
const LINE_MAX = 240;

// Memory → How I do things: the jobs the Executive worked out how to do for
// the signed-in person (memory.learned_skills), each with its steps, what to
// watch out for, how it checks it worked, and what changed in it. Theirs
// alone; each can be edited, its latest change undone, or removed. Removing
// asks on the row itself, not in a browser dialog. The ones I stopped using
// (the jobs that followed them kept going wrong) are listed apart, each with
// Bring back.

const NOTHING_YET =
  "Nothing here yet. When I finish a job that takes a few steps, I keep how I did it here, so the next time goes quicker.";

const SHOWN_CHANGES = 3;

export default function SkillsTab() {
  // undefined while loading; null when this viewer keeps none.
  const [skills, setSkills] = useState<LearnedSkill[] | null | undefined>(undefined);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let cancelled = false;
    listLearnedSkills()
      .then((rows) => {
        if (!cancelled) setSkills(rows);
      })
      .catch(() => {
        if (cancelled) return;
        setFailed(true);
        setSkills([]);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  if (skills === undefined) return <PageSpinner />;
  if (failed && (skills === null || skills.length === 0)) {
    return <EmptyState message="Couldn't load how I do things. Try again in a moment." />;
  }
  if (skills === null) {
    return <EmptyState message="This is kept for people on the People list, once they're signed in." />;
  }
  if (skills.length === 0) return <EmptyState message={NOTHING_YET} />;

  const row = (s: LearnedSkill) => (
    <SkillRow
      key={s.id}
      skill={s}
      onChanged={(next) => setSkills((rows) => (rows ?? []).map((r) => (r.id === next.id ? next : r)))}
      onRemoved={() => setSkills((rows) => (rows ?? []).filter((r) => r.id !== s.id))}
    />
  );
  const inUse = skills.filter((s) => !s.retired_at);
  const setAside = skills.filter((s) => s.retired_at);

  return (
    <div>
      {inUse.length > 0 ? (
        <div className="divide-y divide-line">{inUse.map(row)}</div>
      ) : (
        <EmptyState message={setAside.length > 0 ? "None in use right now." : NOTHING_YET} />
      )}
      {setAside.length > 0 && (
        <div className="mt-6">
          <h3 className="text-sm font-semibold text-fg-muted">Stopped using</h3>
          <p className="text-sm text-fg-muted mt-0.5">
            The jobs that followed these kept going wrong, so I don&apos;t use them now. Bring one back to use it again.
          </p>
          <div className="divide-y divide-line">{setAside.map(row)}</div>
        </div>
      )}
    </div>
  );
}

function Badge({ text }: { text: string }) {
  return (
    <span className="ml-2 inline-block rounded-full border border-line px-2 py-0.5 text-xs font-medium text-fg-muted align-middle">
      {text}
    </span>
  );
}

function SkillRow({
  skill,
  onChanged,
  onRemoved,
}: {
  skill: LearnedSkill;
  onChanged: (s: LearnedSkill) => void;
  onRemoved: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [full, setFull] = useState<LearnedSkill | null>(null);
  const [editing, setEditing] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [allChanges, setAllChanges] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const shown = full ?? skill;
  const badge = shown.retired_at ? null : skillBadge(shown);

  const run = async (what: () => Promise<void>, fallback: string) => {
    setBusy(true);
    setError(null);
    try {
      await what();
    } catch (err) {
      setError(err instanceof Error ? err.message : fallback);
    } finally {
      setBusy(false);
    }
  };

  const toggle = () => {
    const next = !open;
    setOpen(next);
    if (next && !full) {
      void run(async () => setFull(await getLearnedSkill(skill.id)), "Couldn't load it.");
    }
  };

  const changed = (next: LearnedSkill) => {
    setFull(next);
    onChanged(next);
  };

  const undo = (expected: number) =>
    run(async () => {
      try {
        const { removed, skill: next } = await undoLearnedSkill(skill.id, { expected });
        if (removed || !next) onRemoved();
        else changed(next);
      } catch (err) {
        // A newer change came in: show it, so they see what Undo would take back.
        setFull(await getLearnedSkill(skill.id).catch(() => full));
        throw err;
      }
    }, "Couldn't undo it.");

  const bringBack = () =>
    run(async () => changed(await bringBackLearnedSkill(skill.id)), "Couldn't bring it back.");

  const remove = () =>
    run(async () => {
      await forgetLearnedSkill(skill.id);
      onRemoved();
    }, "Couldn't remove it.");

  if (editing) {
    return (
      <SkillEditor
        skill={shown}
        onSaved={(next) => {
          changed(next);
          setEditing(false);
        }}
        onCancel={() => setEditing(false)}
      />
    );
  }

  const changes = shown.changes ?? [];
  const visibleChanges = allChanges ? changes : changes.slice(0, SHOWN_CHANGES);

  return (
    <div className="py-3.5">
      <button type="button" className="w-full text-left min-h-10" aria-expanded={open} onClick={toggle}>
        <div className="text-[15px] font-semibold text-fg break-words">
          {shown.name}
          {badge && <Badge text={badge} />}
        </div>
        <div className="text-sm text-fg-muted mt-0.5 break-words">{shown.when_to_use}</div>
        <div className="text-sm text-fg-muted mt-0.5">
          {shown.retired_at ? `Stopped using it ${shortWhen(shown.retired_at)}` : skillUseLine(shown)}
        </div>
      </button>

      {open && (
        <div className="mt-3 space-y-4">
          {shown.steps.length > 0 && (
            <div>
              <h4 className="text-sm font-semibold text-fg-muted">Steps</h4>
              <ol className="mt-1 list-decimal pl-5 space-y-1 text-[15px] text-fg">
                {shown.steps.map((step, i) => (
                  <li key={i} className="break-words">
                    {step}
                  </li>
                ))}
              </ol>
            </div>
          )}
          {shown.watch_out.length > 0 && (
            <div>
              <h4 className="text-sm font-semibold text-fg-muted">Watch out for</h4>
              <ul className="mt-1 list-disc pl-5 space-y-1 text-[15px] text-fg">
                {shown.watch_out.map((w, i) => (
                  <li key={i} className="break-words">
                    {w}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {shown.check && (
            <div>
              <h4 className="text-sm font-semibold text-fg-muted">How I check it worked</h4>
              <p className="mt-1 text-[15px] text-fg break-words">{shown.check}</p>
            </div>
          )}
          {changes.length > 0 && (
            <div>
              <h4 className="text-sm font-semibold text-fg-muted">Changes</h4>
              <ul className="mt-1 space-y-1">
                {visibleChanges.map((c, i) => (
                  <li key={c.id} className="flex items-start justify-between gap-3 text-sm text-fg">
                    <span className="break-words">
                      <span className="text-fg-muted">{shortWhen(c.at)} · </span>
                      {changeLine(c)}
                    </span>
                    {i === 0 && (
                      <button
                        type="button"
                        className="shrink-0 text-sm text-fg-muted underline underline-offset-2 min-h-10 disabled:opacity-50"
                        disabled={busy}
                        onClick={() => void undo(c.id)}
                      >
                        Undo
                      </button>
                    )}
                  </li>
                ))}
              </ul>
              {changes.length > SHOWN_CHANGES && (
                <button
                  type="button"
                  className="text-sm text-fg-muted underline underline-offset-2 min-h-10"
                  onClick={() => setAllChanges((v) => !v)}
                >
                  {allChanges ? "Show fewer changes" : "Show all changes"}
                </button>
              )}
            </div>
          )}
          {error && <p className="text-sm text-fg-muted">{error}</p>}
          <div className="flex gap-2">
            {confirming ? (
              <>
                <Button variant="danger" size="sm" className="!h-10" disabled={busy} onClick={() => void remove()}>
                  {busy ? "Removing…" : "Remove it"}
                </Button>
                <Button variant="secondary" size="sm" className="!h-10" disabled={busy} onClick={() => setConfirming(false)}>
                  Keep
                </Button>
              </>
            ) : (
              <>
                {shown.retired_at && (
                  <Button variant="primary" size="sm" className="!h-10" disabled={busy} onClick={() => void bringBack()}>
                    Bring back
                  </Button>
                )}
                <Button variant="secondary" size="sm" className="!h-10" disabled={busy || !full} onClick={() => setEditing(true)}>
                  Edit
                </Button>
                <Button variant="secondary" size="sm" className="!h-10" disabled={busy} onClick={() => setConfirming(true)}>
                  Remove
                </Button>
              </>
            )}
          </div>
        </div>
      )}
      {!open && error && <p className="text-sm text-fg-muted mt-1">{error}</p>}
    </div>
  );
}

const FIELD = "w-full rounded-md border border-line bg-surface px-3 py-2 text-[15px] text-fg";

function SkillEditor({
  skill,
  onSaved,
  onCancel,
}: {
  skill: LearnedSkill;
  onSaved: (s: LearnedSkill) => void;
  onCancel: () => void;
}) {
  const [name, setName] = useState(skill.name);
  const [when, setWhen] = useState(skill.when_to_use);
  const [steps, setSteps] = useState(skill.steps.join("\n"));
  const [watch, setWatch] = useState(skill.watch_out.join("\n"));
  const [check, setCheck] = useState(skill.check);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const save = async () => {
    if ([...linesOf(steps), ...linesOf(watch), check.trim()].some((line) => line.length > LINE_MAX)) {
      setError(`Keep each line to ${LINE_MAX} characters or fewer.`);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      onSaved(
        await editLearnedSkill(skill.id, {
          name: name.trim(),
          when_to_use: when.trim(),
          steps: linesOf(steps),
          watch_out: linesOf(watch),
          check: check.trim(),
        }, skill.changes[0]?.id),
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't save that change.");
      setBusy(false);
    }
  };

  return (
    <div className="py-3.5 space-y-2">
      <label className="block text-sm text-fg-muted">
        Name
        <input value={name} onChange={(e) => setName(e.target.value)} maxLength={80} className={`${FIELD} h-10 mt-1`} />
      </label>
      <label className="block text-sm text-fg-muted">
        When I use it
        <input value={when} onChange={(e) => setWhen(e.target.value)} maxLength={200} className={`${FIELD} h-10 mt-1`} />
      </label>
      <label className="block text-sm text-fg-muted">
        Steps, one per line
        <textarea value={steps} onChange={(e) => setSteps(e.target.value)} rows={6} className={`${FIELD} mt-1`} />
      </label>
      <label className="block text-sm text-fg-muted">
        Watch out for, one per line
        <textarea value={watch} onChange={(e) => setWatch(e.target.value)} rows={3} className={`${FIELD} mt-1`} />
      </label>
      <label className="block text-sm text-fg-muted">
        How I check it worked
        <input value={check} onChange={(e) => setCheck(e.target.value)} maxLength={LINE_MAX} className={`${FIELD} h-10 mt-1`} />
      </label>
      {error && <p className="text-sm text-fg-muted">{error}</p>}
      <div className="flex gap-2">
        <Button
          variant="primary"
          size="sm"
          className="!h-10"
          disabled={busy || !name.trim() || !when.trim() || linesOf(steps).length === 0}
          onClick={() => void save()}
        >
          {busy ? "Saving…" : "Save"}
        </Button>
        <Button variant="secondary" size="sm" className="!h-10" disabled={busy} onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </div>
  );
}
