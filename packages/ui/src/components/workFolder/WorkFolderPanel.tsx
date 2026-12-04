"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import {
  WorkFile,
  WorkFolderScope,
  addWorkFiles,
  listWorkFolder,
  removeWorkFile,
  workFileUrl,
} from "@/lib/api";
import Button, { buttonClass } from "@/components/ui/Button";
import { formatRelativeTime } from "@/lib/relativeTime";
import { PageSpinner } from "@/components/ui/Spinner";

const INTRO: Record<WorkFolderScope, string> = {
  yours:
    "Files the Executive keeps while it works for you, in chats, workflows and background work, so the next job can pick them up. Only you can see them.",
  company:
    "Files the whole team shares, kept by people or by the Executive's work. Everyone on the team can see them.",
};

export function sizeLabel(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(bytes < 10 * 1024 * 1024 ? 1 : 0)} MB`;
}

function extLabel(name: string): string {
  const dot = name.lastIndexOf(".");
  return dot > 0 ? name.slice(dot + 1, dot + 5).toUpperCase() : "FILE";
}

function made(file: WorkFile): string {
  const when = formatRelativeTime(file.made_at);
  if (file.made_by === "you") return `Added by you · ${when}`;
  if (file.made_by === "teammate") return `Added by a teammate · ${when}`;
  if (file.made_by === "workflow") return file.made_in ? `Made by workflow “${file.made_in}” · ${when}` : `Made by a workflow · ${when}`;
  if (file.made_by === "background work") return `Made by background work${file.made_in ? ` “${file.made_in}”` : ""} · ${when}`;
  return `Made in a chat · ${when}`;
}

function used(file: WorkFile): string | null {
  if (!file.used_at) return null;
  const when = formatRelativeTime(file.used_at);
  if (file.used_by === "workflow") return file.used_in ? `used by workflow “${file.used_in}” ${when}` : `used by a workflow ${when}`;
  if (file.used_by === "background work") return `used by background work ${when}`;
  return `used in a chat ${when}`;
}

export default function WorkFolderPanel() {
  const [scope, setScope] = useState<WorkFolderScope>("yours");
  const [files, setFiles] = useState<Record<WorkFolderScope, WorkFile[]> | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const picker = useRef<HTMLInputElement>(null);

  const load = useCallback(async () => {
    try {
      setFiles(await listWorkFolder());
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  useEffect(() => {
    let live = true;
    listWorkFolder()
      .then((f) => live && setFiles(f))
      .catch((e) => live && setError(e instanceof Error ? e.message : String(e)));
    return () => {
      live = false;
    };
  }, []);

  const remove = useCallback(
    async (name: string) => {
      setBusy(true);
      try {
        await removeWorkFile(scope, name);
        await load();
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
      } finally {
        setBusy(false);
      }
    },
    [scope, load]
  );

  const add = useCallback(
    async (list: FileList | null) => {
      if (!list || list.length === 0) return;
      setBusy(true);
      try {
        await addWorkFiles(Array.from(list), scope);
        await load();
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
      } finally {
        setBusy(false);
        if (picker.current) picker.current.value = "";
      }
    },
    [load, scope]
  );

  if (files === null && !error) return <PageSpinner />;
  const shown = files?.[scope] ?? [];
  const total = shown.reduce((n, f) => n + f.bytes, 0);

  return (
    <section className="flex flex-col gap-4">
      <div role="tablist" aria-label="Whose files" className="flex gap-6 border-b border-line">
        {(["yours", "company"] as const).map((s) => (
          <button
            key={s}
            type="button"
            role="tab"
            aria-selected={scope === s}
            onClick={() => setScope(s)}
            className={`min-h-10 -mb-px border-b-2 text-[15px] cursor-pointer ${
              scope === s ? "border-accent text-fg" : "border-transparent text-fg-muted hover:text-fg"
            }`}
          >
            {s === "yours" ? "Yours" : "Company"}
          </button>
        ))}
      </div>
      <div className="rounded-2xl border border-line bg-surface-elevated p-5 sm:p-6">
        <h2 className="text-lg font-semibold text-fg">
          {scope === "yours" ? "Your work folder" : "Company work folder"}
        </h2>
        <p className="mt-1 text-[15px] text-fg-muted">
          {INTRO[scope]}{" "}
          {shown.length > 0 && `${shown.length} ${shown.length === 1 ? "file" : "files"}, ${sizeLabel(total)}.`}
        </p>
        {error && (
          <p role="alert" className="mt-3 text-sm text-rose-500">
            {error}
          </p>
        )}
        {shown.length === 0 ? (
          <p className="mt-5 text-[15px] text-fg-subtle">
            Nothing here yet. When the Executive works on files, it can keep the ones the next job will want here.
          </p>
        ) : (
          <ul className="mt-4 divide-y divide-line">
            {shown.map((f) => {
              const usedLine = used(f);
              return (
                <li key={f.name} className="flex flex-wrap items-center gap-3 py-3">
                  <span className="flex h-11 w-11 flex-shrink-0 items-center justify-center rounded-lg bg-surface-overlay text-xs font-semibold text-accent">
                    {extLabel(f.name)}
                  </span>
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-[15px] font-medium text-fg">{f.name}</p>
                    <p className="text-sm text-fg-muted">
                      {made(f)}
                      {usedLine && ` · ${usedLine}`} · {sizeLabel(f.bytes)}
                    </p>
                  </div>
                  <div className="flex gap-2">
                    <a
                      href={workFileUrl(scope, f.name)}
                      download={f.name}
                      className={buttonClass("secondary", "sm")}
                    >
                      Download
                    </a>
                    <Button variant="danger" size="sm" disabled={busy} onClick={() => void remove(f.name)}>
                      Remove
                    </Button>
                  </div>
                </li>
              );
            })}
          </ul>
        )}
        <div className="mt-5">
          <input
            ref={picker}
            type="file"
            multiple
            className="hidden"
            onChange={(e) => void add(e.target.files)}
          />
          <Button variant="secondary" disabled={busy} onClick={() => picker.current?.click()}>
            + Add a file
          </Button>
        </div>
      </div>
    </section>
  );
}
