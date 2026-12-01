"use client";

import { useState } from "react";

import { settleFirstLook, type FirstLookCard as FirstLookCardData } from "@/lib/api";

// Home's First look card: what the Executive learned from the reader's own
// mail the first time they connected it. A few lines and Got it: nothing to
// review. What was learned is already kept; something wrong is said in chat.

export default function FirstLookCard({ card }: { card: FirstLookCardData }) {
  const [gone, setGone] = useState(false);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  if (gone) return null;

  async function settle(how: "dismiss" | "forget") {
    setBusy(true);
    try {
      if (await settleFirstLook(how)) setGone(true);
    } finally {
      setBusy(false);
    }
  }

  if (card.reading) {
    return (
      <section
        aria-labelledby="sec-first-look"
        className="mb-6 rounded-2xl border border-line bg-surface-elevated px-4 py-4 sm:px-5"
      >
        <h2 id="sec-first-look" className="text-base font-semibold text-fg">
          I&apos;m getting to know your email
        </h2>
        <p className="mt-1 text-[15px] text-fg-muted">
          I&apos;m reading the last 90 days of what you sent, and your calendar. It takes a few minutes.
        </p>
      </section>
    );
  }

  const lines = open ? [...card.lines, ...card.more] : card.lines;
  return (
    <section
      aria-labelledby="sec-first-look"
      className="mb-6 rounded-2xl border border-line bg-surface-elevated px-4 py-4 sm:px-5"
    >
      <h2 id="sec-first-look" className="text-base font-semibold text-fg">
        I&apos;ve read your last 90 days of email
      </h2>
      <ul className="mt-2 space-y-1.5">
        {lines.map((line) => (
          <li key={line} className="flex gap-2 text-[15px] leading-relaxed text-fg">
            <span aria-hidden className="mt-[0.6em] h-1.5 w-1.5 flex-shrink-0 rounded-full bg-fg-muted" />
            <span>{line}</span>
          </li>
        ))}
      </ul>
      {card.more.length > 0 && !open && (
        <button
          type="button"
          onClick={() => setOpen(true)}
          className="mt-2 text-sm font-medium text-accent hover:underline"
        >
          See everything I learned
        </button>
      )}
      <div className="mt-3 flex flex-wrap items-center justify-between gap-2 text-sm">
        <span className="text-fg-muted">Something wrong? Just tell me.</span>
        <span className="flex items-center gap-4">
          {(open || card.more.length === 0) && (
            <button
              type="button"
              disabled={busy}
              onClick={() => void settle("forget")}
              className="text-fg-muted hover:text-fg hover:underline disabled:opacity-50"
            >
              Forget this
            </button>
          )}
          <button
            type="button"
            disabled={busy}
            onClick={() => void settle("dismiss")}
            className="font-medium text-fg underline disabled:opacity-50"
          >
            Got it
          </button>
        </span>
      </div>
    </section>
  );
}
