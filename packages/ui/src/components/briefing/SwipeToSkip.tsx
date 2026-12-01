"use client";

// A held step's card that can be swiped left to skip it, on a touch screen.
// The skip waits a few seconds behind "Skipped · Undo" so a stray swipe can
// be taken back, then goes the same way as the card's Skip button. With a
// mouse nothing changes: the card's own Skip button is the way.

import { type PointerEvent, type ReactNode, useEffect, useRef, useState } from "react";

import { UNDO_MS, startsSwipe, swipeAxis, swipeOffset, swipeSkips, type SwipeAxis } from "@/lib/swipeSkip";

type Phase = "card" | "leaving" | "undo";

export default function SwipeToSkip({
  id,
  className,
  title,
  enabled,
  onSkip,
  onResolved,
  children,
}: {
  id?: string;
  // The card's own look (border, background, padding).
  className: string;
  // What the undo bar names.
  title: string;
  enabled: boolean;
  // `keepalive` is set when the page is going away, so the skip still lands.
  onSkip: (opts: { keepalive?: boolean }) => Promise<unknown>;
  onResolved: () => void;
  children: ReactNode;
}) {
  const [dx, setDx] = useState(0);
  const [dragging, setDragging] = useState(false);
  const [phase, setPhase] = useState<Phase>("card");
  const [error, setError] = useState<string | null>(null);
  // The skip has gone out: Undo can't take it back any more.
  const [sending, setSending] = useState(false);
  const start = useRef<{ x: number; y: number; t: number; axis: SwipeAxis; pointer: number } | null>(null);
  const card = useRef<HTMLDivElement>(null);
  // Set right after a swipe, so the tap that ends it doesn't press a button.
  const swiped = useRef(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  // The skip still owed if the page goes away during the undo bar.
  const owed = useRef<((opts: { keepalive?: boolean }) => Promise<unknown>) | null>(null);

  // The page going away (tab closed, app backgrounded) sends the skip now:
  // nothing would run it after.
  useEffect(() => {
    // pagehide always means the page is going; some browsers still say
    // "visible" then, so only a visibility change checks it.
    function flush(leaving: boolean) {
      if (!owed.current || (!leaving && document.visibilityState === "visible")) return;
      if (timer.current) clearTimeout(timer.current);
      sendSkip(true);
    }
    const onHidden = () => flush(false);
    const onPageHide = () => flush(true);
    document.addEventListener("visibilitychange", onHidden);
    window.addEventListener("pagehide", onPageHide);
    return () => {
      document.removeEventListener("visibilitychange", onHidden);
      window.removeEventListener("pagehide", onPageHide);
    };
  });

  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current);
      const skip = owed.current;
      owed.current = null;
      if (skip) void skip({ keepalive: true }).catch(() => {});
    },
    [],
  );

  function sendSkip(keepalive = false) {
    timer.current = null;
    const skip = owed.current;
    owed.current = null;
    if (!skip) return;
    setSending(true);
    skip({ keepalive }).then(onResolved, (err: unknown) => {
      setSending(false);
      setError(err instanceof Error ? err.message : "Couldn't skip it. Try again.");
      setDx(0);
      setPhase("card");
    });
  }

  function undo() {
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
    owed.current = null;
    setDx(0);
    setPhase("card");
  }

  function onPointerDown(e: PointerEvent<HTMLDivElement>) {
    swiped.current = false;
    // A second finger is a pinch, not a swipe.
    if (start.current && start.current.pointer !== e.pointerId) {
      start.current = null;
      setDragging(false);
      setDx(0);
      return;
    }
    if (!enabled || phase !== "card" || e.pointerType === "mouse") return;
    if (!startsSwipe(e.target as Element)) return;
    start.current = { x: e.clientX, y: e.clientY, t: e.timeStamp, axis: "none", pointer: e.pointerId };
  }

  function onPointerMove(e: PointerEvent<HTMLDivElement>) {
    const s = start.current;
    if (!s || s.pointer !== e.pointerId) return;
    const mx = e.clientX - s.x;
    if (s.axis === "none") {
      s.axis = swipeAxis(mx, e.clientY - s.y);
      if (s.axis === "y") {
        start.current = null;
        return;
      }
      if (s.axis === "x") {
        // A flick is timed from when the finger starts moving, not from
        // when it landed.
        s.t = e.timeStamp;
        e.currentTarget.setPointerCapture(e.pointerId);
        setDragging(true);
      }
    }
    if (s.axis === "x") setDx(swipeOffset(mx));
  }

  function onPointerEnd(e: PointerEvent<HTMLDivElement>) {
    const s = start.current;
    start.current = null;
    if (!s || s.pointer !== e.pointerId || s.axis !== "x") return;
    // Swallow only the click this very gesture may fire, never a later one
    // (a keyboard or screen-reader press sends a click with no pointerdown).
    swiped.current = true;
    setTimeout(() => {
      swiped.current = false;
    }, 0);
    setDragging(false);
    const width = card.current?.offsetWidth ?? 320;
    if (e.type === "pointerup" && swipeSkips(e.clientX - s.x, width, e.timeStamp - s.t)) {
      setError(null);
      setDx(-width - 24);
      setPhase("leaving");
      owed.current = onSkip;
      setTimeout(() => setPhase((p) => (p === "leaving" ? "undo" : p)), 180);
      timer.current = setTimeout(() => sendSkip(), UNDO_MS);
    } else {
      setDx(0);
    }
  }

  // While the undo bar shows, the card stays mounted but hidden, so Undo
  // brings it back as it was (what was said on it, its working state).
  const showing = dx < 0 && phase !== "undo";
  return (
    <div className={`relative rounded-2xl ${showing ? "overflow-hidden bg-slate-500" : ""}`}>
      {phase === "undo" && (
        <div
          role="status"
          className="flex items-center justify-between gap-3 rounded-2xl bg-fg px-4 py-3 text-[15px] text-fg-inverse"
        >
          <span className="min-w-0 truncate">{sending ? "Skipping" : "Skipped"} &ldquo;{title}&rdquo;</span>
          {!sending && (
            <button type="button" onClick={undo} className="shrink-0 font-semibold underline underline-offset-2">
              Undo
            </button>
          )}
        </div>
      )}
      {showing && (
        <div aria-hidden="true" className="absolute inset-0 flex items-center justify-end gap-2 pr-6 font-semibold text-white">
          <span>✕</span>
          <span>Skip</span>
        </div>
      )}
      <div
        id={id}
        ref={card}
        hidden={phase === "undo"}
        className={`relative ${className}`}
        style={{
          transform: dx ? `translateX(${dx}px)` : undefined,
          transition: dragging ? "none" : "transform 180ms ease-out",
          touchAction: "pan-y pinch-zoom",
        }}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerEnd}
        onPointerCancel={onPointerEnd}
        onClickCapture={(e) => {
          if (swiped.current) {
            swiped.current = false;
            e.preventDefault();
            e.stopPropagation();
          }
        }}
      >
        {children}
        {error && <p role="alert" className="mt-2 text-sm text-red-500">{error}</p>}
      </div>
    </div>
  );
}
