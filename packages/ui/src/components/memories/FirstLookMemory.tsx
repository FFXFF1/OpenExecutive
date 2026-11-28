"use client";

import { useEffect, useState } from "react";

import { getFirstLook, settleFirstLook, type FirstLookCard } from "@/lib/api";

// Memory → What it knows: what First look learned from your own mail when
// you connected it, with Forget this. Hidden when nothing is kept.

export default function FirstLookMemory() {
  const [kept, setKept] = useState<FirstLookCard | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    let cancelled = false;
    getFirstLook()
      .then((k) => {
        if (!cancelled) setKept(k);
      })
      .catch(() => {
        if (!cancelled) setKept(null);
      });
    return () => {
      cancelled = true;
    };
  }, []);
  if (!kept) return null;

  async function forget() {
    setBusy(true);
    try {
      if (await settleFirstLook("forget")) setKept(null);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section
      aria-labelledby="sec-first-look-memory"
      className="rounded-2xl border border-line bg-surface-elevated px-5 py-4"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 id="sec-first-look-memory" className="text-base font-semibold text-fg">
          From your email
        </h2>
        <button
          type="button"
          disabled={busy}
          onClick={() => void forget()}
          className="text-sm text-fg-muted hover:text-fg hover:underline disabled:opacity-50"
        >
          Forget this
        </button>
      </div>
      <p className="mt-1 text-sm text-fg-muted">
        What I learned from your last 90 days of sent email when you connected it. Only you see this. Forget this drops these lines; a promise it put in your brief or an offer on Home stays there until you clear it.
      </p>
      <ul className="mt-2 space-y-1.5">
        {[...kept.lines, ...kept.more].map((line) => (
          <li key={line} className="flex gap-2 text-[15px] leading-relaxed text-fg">
            <span aria-hidden className="mt-[0.6em] h-1.5 w-1.5 flex-shrink-0 rounded-full bg-fg-muted" />
            <span>{line}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}
