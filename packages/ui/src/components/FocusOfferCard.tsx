"use client";

// The offer under a reply to make the chat's busy topic a focus area
// (memory/focus_offer.py): after a few chats about one thing, on different
// days. Yes sends a message that makes it one; Not now keeps it from coming
// back for that topic.

import type { FocusOffer } from "@/lib/api";

function sinceLabel(day: string): string {
  const d = new Date(`${day}T12:00:00`);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

export function focusOfferYesText(offer: FocusOffer): string {
  return `Yes, make “${offer.name}” a focus area`;
}

export default function FocusOfferCard({
  offer,
  onYes,
  onNotNow,
}: {
  offer: FocusOffer;
  onYes: () => void;
  onNotNow: () => void;
}) {
  const since = sinceLabel(offer.since);
  return (
    <div
      role="group"
      aria-label="Make it a focus area"
      className="-mt-4 mb-8 rounded-2xl border border-accent/30 bg-accent/10 px-4 py-3 text-sm text-fg sm:ml-11"
    >
      <div className="font-semibold">
        You&apos;ve had {offer.chats} chats about {offer.name}
        {since ? ` since ${since}` : ""}.
      </div>
      <p className="mt-1 text-fg-muted">
        Want me to make a focus area? Your chats about it stay together, and new ones start out knowing the
        details, people and files.
      </p>
      <div className="mt-3 flex flex-wrap gap-2">
        <button
          type="button"
          onClick={onYes}
          className="min-h-[2.25rem] rounded-lg bg-accent px-3 text-sm font-semibold text-white hover:opacity-90"
        >
          Make it a focus area
        </button>
        <button
          type="button"
          onClick={onNotNow}
          className="min-h-[2.25rem] rounded-lg border border-line bg-surface px-3 text-sm font-medium text-fg hover:bg-surface-elevated"
        >
          Not now
        </button>
      </div>
    </div>
  );
}
