"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { useSession } from "next-auth/react";
import {
  getExecutiveStatus,
  pauseExecutive,
  resumeExecutive,
  type ExecutiveStatus,
} from "@/lib/api";
import {
  lastAskedOrAnswered,
  isAtLeastAsNew,
  readSharedStatus,
  shareStatus,
  shouldAskStatus,
  STATUS_RETURN_MS,
  STATUS_TICK_MS,
  statusChannelName,
} from "@/lib/statusPoll";

// App-wide pause state for the Executive's autonomous work. Lives in the root
// layout so the sidebar switch, the paused banner, and the Settings card all
// read one value — the chat home (`/`) is outside the shell, so a per-shell
// fetch would miss it.
interface ExecutiveStatusContextValue {
  /** Null until the first status request succeeds (or while signed out). */
  status: ExecutiveStatus | null;
  /** True when the latest status read failed — the shown state may be stale,
   *  so the UI must not keep claiming "paused" (or "running"). */
  unknown: boolean;
  /** True while a pause/resume request is in flight. */
  busy: boolean;
  error: string | null;
  /** Resolve true on success; on failure `error` is set. */
  pause: (reason?: string) => Promise<boolean>;
  resume: () => Promise<boolean>;
  refresh: () => void;
}

const ExecutiveStatusContext = createContext<ExecutiveStatusContextValue | null>(null);

// Another tab, the API, or a teammate can flip the switch, so a visible page
// re-reads it every STATUS_POLL_MS. A hidden page doesn't ask (it catches up
// when it comes back into view), and the tabs of one browser share each
// answer, so the browser asks about once per interval (lib/statusPoll.ts).

export function ExecutiveStatusProvider({ children }: { children: React.ReactNode }) {
  const { status: authStatus, data: session } = useSession();
  const viewer = session?.user?.email ?? null;
  const [status, setStatus] = useState<ExecutiveStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [unknown, setUnknown] = useState(false);
  // A poll that started before a pause/resume must not overwrite its result
  // (the seq bump in `run` drops it), and no poll starts while one is in
  // flight — its GET could be answered before the POST commits.
  const requestSeqRef = useRef(0);
  const mutatingRef = useRef(false);
  // When the newest answer arrived, this tab's own or one another tab shared.
  const lastAnswerAtRef = useRef(0);
  // When this tab last asked, answered or not: a failed ask still waits a
  // full interval, so an outage doesn't turn every tick into a request.
  const lastAskAtRef = useRef(0);
  const channelRef = useRef<BroadcastChannel | null>(null);
  // How current the shown status is: when its read was sent, or when its
  // pause or resume finished. An answer older than that (a read another tab
  // sent before this tab's pause landed) is dropped, never shown over it.
  const shownAsOfRef = useRef(0);

  /** Show `s` unless what is shown is newer; true when shown. */
  const accept = useCallback((s: ExecutiveStatus, asOf: number, share: boolean): boolean => {
    if (!isAtLeastAsNew(asOf, shownAsOfRef.current)) return false;
    shownAsOfRef.current = asOf;
    setStatus(s);
    setUnknown(false);
    lastAnswerAtRef.current = Date.now();
    if (share) {
      try {
        channelRef.current?.postMessage(shareStatus(s, asOf));
      } catch {
        // A closed channel only means the other tabs ask for themselves.
      }
    }
    return true;
  }, []);

  const refresh = useCallback(() => {
    if (mutatingRef.current) return;
    const seq = ++requestSeqRef.current;
    const askedAt = Date.now();
    lastAskAtRef.current = askedAt;
    getExecutiveStatus()
      .then((s) => {
        if (seq !== requestSeqRef.current) return;
        accept(s, askedAt, true);
      })
      .catch(() => {
        // Only flag once we have shown a state that may now be wrong; before
        // the first success (e.g. signed out) there is nothing to render.
        if (seq === requestSeqRef.current) setUnknown(true);
      });
  }, [accept]);

  // Answers the other tabs of this person share. A pause or resume this tab
  // has in flight wins over them.
  useEffect(() => {
    if (authStatus !== "authenticated") return;
    const name = statusChannelName(viewer);
    if (!name || typeof BroadcastChannel === "undefined") return;
    const channel = new BroadcastChannel(name);
    channelRef.current = channel;
    channel.onmessage = (event: MessageEvent) => {
      if (mutatingRef.current) return;
      const shared = readSharedStatus<ExecutiveStatus>(event.data);
      if (!shared) return;
      // Shown, and asked no earlier than this tab's own read in flight: that
      // read can only repeat it, so drop it.
      if (accept(shared.status, shared.asOf, false) && shared.asOf >= lastAskAtRef.current) {
        ++requestSeqRef.current;
      }
    };
    return () => {
      channelRef.current = null;
      channel.close();
    };
  }, [authStatus, viewer, accept]);

  useEffect(() => {
    if (authStatus !== "authenticated") return;
    const hidden = () => document.visibilityState === "hidden";
    // A tab opened in the background waits until it is first looked at.
    if (!hidden()) refresh();
    const id = window.setInterval(() => {
      if (shouldAskStatus(hidden(), Date.now(), lastAskedOrAnswered(lastAnswerAtRef.current, lastAskAtRef.current))) {
        refresh();
      }
    }, STATUS_TICK_MS);
    // Back in view: catch up now. Focus and visibility often fire together,
    // so a second one within moments doesn't ask again.
    const onReturn = () => {
      const last = lastAskedOrAnswered(lastAnswerAtRef.current, lastAskAtRef.current);
      if (shouldAskStatus(hidden(), Date.now(), last, STATUS_RETURN_MS)) refresh();
    };
    window.addEventListener("focus", onReturn);
    document.addEventListener("visibilitychange", onReturn);
    return () => {
      window.clearInterval(id);
      window.removeEventListener("focus", onReturn);
      document.removeEventListener("visibilitychange", onReturn);
    };
  }, [authStatus, refresh]);

  const run = useCallback(async (op: () => Promise<ExecutiveStatus>): Promise<boolean> => {
    const seq = ++requestSeqRef.current;
    mutatingRef.current = true;
    setBusy(true);
    setError(null);
    let ok = false;
    try {
      const next = await op();
      // Shared, so the other tabs show the pause or resume at once.
      // This tab's own pause or resume always shows here, stamped no earlier
      // than what is shown, so neither another tab's clock nor its read
      // can keep it off the screen.
      if (seq === requestSeqRef.current) accept(next, Math.max(Date.now(), shownAsOfRef.current), true);
      ok = true;
    } catch (err) {
      setError(err instanceof Error ? err.message : "Request failed");
    } finally {
      mutatingRef.current = false;
      setBusy(false);
    }
    // A failed request also dropped any poll in flight — re-read the truth.
    if (!ok) refresh();
    return ok;
  }, [refresh, accept]);

  const pause = useCallback((reason?: string) => run(() => pauseExecutive(reason)), [run]);
  const resume = useCallback(() => run(resumeExecutive), [run]);

  const value = useMemo(
    () => ({ status, unknown, busy, error, pause, resume, refresh }),
    [status, unknown, busy, error, pause, resume, refresh],
  );
  return (
    <ExecutiveStatusContext.Provider value={value}>{children}</ExecutiveStatusContext.Provider>
  );
}

export function useExecutiveStatus(): ExecutiveStatusContextValue {
  const ctx = useContext(ExecutiveStatusContext);
  if (!ctx) throw new Error("useExecutiveStatus must be used inside <ExecutiveStatusProvider>");
  return ctx;
}

/** The Executive's name for the label over its replies; "Executive" until the
 *  status loads, or outside the provider. */
export function useExecutiveName(): string {
  const ctx = useContext(ExecutiveStatusContext);
  return ctx?.status?.name?.trim() || "Executive";
}

/** "3:42 PM" today, "Mon 3:42 PM" otherwise. */
export function formatPausedAt(iso: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const time = d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  const sameDay = d.toDateString() === new Date().toDateString();
  return sameDay ? time : `${d.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" })} ${time}`;
}
