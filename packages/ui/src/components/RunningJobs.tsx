"use client";

import { useEffect, useRef, useState } from "react";

import { getRunningJobs, type RunningJob } from "@/lib/api";

// How often a chat with a job still running asks whether it is done.
const POLL_MS = 10_000;
const MAX_RETRY_MS = 60_000;

/** "1:12" from seconds. */
export function elapsedLabel(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

/**
 * Long Python jobs still running in this chat, one chip each with how long
 * it has been going ("Making promo video · 2:30"). The chat carries on
 * meanwhile; when a job ends its result is posted in the chat, so
 * `onFinished` reads the chat again.
 */
export function RunningJobs({
  sessionId,
  checkKey,
  onFinished,
  className = "",
}: {
  sessionId: string | null;
  // Changes whenever the chat changes (a turn ended): a job may have started.
  checkKey: number;
  onFinished: () => void;
  className?: string;
}) {
  // The jobs found, and the chat they were found in.
  const [found, setFound] = useState<{ sessionId: string; jobs: RunningJob[] } | null>(null);
  const jobs = found && found.sessionId === sessionId ? found.jobs : [];
  const [now, setNow] = useState(() => Date.now());
  const hadJobs = useRef(false);
  // The chat ``hadJobs`` is about.
  const jobsChat = useRef<string | null>(null);
  const finished = useRef(onFinished);
  useEffect(() => {
    finished.current = onFinished;
  }, [onFinished]);

  useEffect(() => {
    // A new chat starts afresh; a check for the same chat (a turn ended)
    // keeps knowing it had jobs, so a result posted just before still
    // reloads the chat when the list empties.
    if (jobsChat.current !== sessionId) hadJobs.current = false;
    jobsChat.current = sessionId;
    if (!sessionId) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let misses = 0;
    const check = async () => {
      const listed = await getRunningJobs(sessionId);
      if (cancelled) return;
      if (listed === null) {
        // Couldn't ask just now (a restart, say): keep what is shown and ask
        // again, a little later each time.
        misses += 1;
        timer = setTimeout(check, Math.min(POLL_MS * 2 ** misses, MAX_RETRY_MS));
        return;
      }
      misses = 0;
      setFound({ sessionId, jobs: listed });
      if (hadJobs.current && listed.length === 0) finished.current();
      hadJobs.current = listed.length > 0;
      if (listed.length > 0) timer = setTimeout(check, POLL_MS);
    };
    void check();
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [sessionId, checkKey]);

  useEffect(() => {
    if (jobs.length === 0) return;
    const tick = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(tick);
  }, [jobs.length]);

  if (jobs.length === 0) return null;
  return (
    <div className={`flex flex-wrap gap-2 ${className}`} aria-live="polite">
      {jobs.map((job, i) => {
        const started = Date.parse(job.started_at);
        const seconds = Number.isNaN(started) ? 0 : (now - started) / 1000;
        return (
          <span
            key={`${job.started_at}-${i}`}
            className="inline-flex items-center gap-2 rounded-full bg-amber-50 dark:bg-amber-950/40 text-amber-800 dark:text-amber-300 text-xs font-medium px-3 py-1"
          >
            <span className="w-2 h-2 rounded-full bg-current animate-pulse motion-reduce:animate-none" aria-hidden="true" />
            Making {job.label} · {elapsedLabel(seconds)}
          </span>
        );
      })}
    </div>
  );
}
