"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";

import Icon, { type IconName } from "@/components/Icon";
import LevelDial from "@/components/delegate/LevelDial";
import { WhatItDoesAside, WhatItDoesSheet, useIsWide, useWhatItDoesOpen } from "@/components/delegate/WhatItDoesPanel";
import { useDelegateTab } from "@/components/delegate/useDelegateTab";
import { useExecutiveStatus } from "@/components/executive/ExecutiveStatusContext";
import ActAsMeCard, { TeamSection } from "@/components/settings/ActAsMeCard";
import AsMeCard, { useTakeTheLead } from "@/components/settings/AsMeCard";
import BeforeAnythingCard from "@/components/settings/BeforeAnythingCard";
import SentCard from "@/components/settings/SentCard";
import SettingsCard from "@/components/settings/SettingsCard";
import TextsCard from "@/components/delegate/TextsCard";
import { useApprovalsSummary } from "@/components/settings/useApprovalsSummary";
import { useDelegation } from "@/components/settings/useDelegation";
import {
  getOutsideContent,
  getTexts,
  TEXTS_CHANGED_EVENT,
  type OutsideContentSetting,
  type Texts,
} from "@/lib/api";
import { onApprovalsChanged } from "@/lib/approvalsLevel";
import {
  APPROVALS_ANCHOR,
  AS_ME_ANCHOR,
  AS_YOU_ANCHOR,
  HOME_VIEW,
  STANDING_ANCHOR,
  REACH_LABEL,
  TEXTS_ANCHOR,
  reachOf,
  type DelegateTab,
} from "@/lib/reach";
import { PageSpinner } from "@/components/ui/Spinner";

// Delegate, named Handled in the menu: the jobs the Executive does for you.
// The page opens on When it asks you first (the Approvals level as a dial,
// with what it did in the last 7 days and links to the rest of how it
// decides), then one card per job: Your email (as you, from your own
// mailbox), Keeping things moving (in its own name, without being asked),
// Standing work, and Your texts where texts are on. Each card says who it
// speaks as and what it did this week, and opens that job's own view, which
// holds the same settings the old As you / As me / Approvals tabs did. A job
// that isn't available here has no card. What it does for you sits beside
// the page (to the right on a wide screen, a sheet on a narrow one).

const VIEW_TITLE: Record<Exclude<DelegateTab, typeof HOME_VIEW>, string> = {
  [AS_YOU_ANCHOR]: "Your email",
  [TEXTS_ANCHOR]: "Your texts",
  [AS_ME_ANCHOR]: "Keeping things moving",
  [STANDING_ANCHOR]: "Standing work",
  [APPROVALS_ANCHOR]: "When it asks you first",
};

const VIEW_LEDE: Record<Exclude<DelegateTab, typeof HOME_VIEW>, string> = {
  [AS_YOU_ANCHOR]: "It writes email in your voice from your own mailbox. How far it goes is your call.",
  [TEXTS_ANCHOR]: "It reads your texts as they arrive and can reply from your own number.",
  [AS_ME_ANCHOR]:
    "In its own name, without being asked. Every day before your brief, and when something comes up, it follows up with people, books meetings, starts workflows, assigns tasks and makes changes in your apps. People can see it's the Executive.",
  [STANDING_ANCHOR]: "Things you asked it to keep doing, in its own name.",
  [APPROVALS_ANCHOR]:
    "What waits for your yes, for every job. Three checks, in this order, the same in the app, email and every chat app.",
};

function plural(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

export default function DelegatePage() {
  const delegation = useDelegation();
  const lead = useTakeTheLead();
  const summary = useApprovalsSummary();
  const [approvals, setApprovals] = useState<OutsideContentSetting | null>(null);
  const [texts, setTexts] = useState<Texts | null>(null);
  const [open, setOpen] = useWhatItDoesOpen();
  const wide = useIsWide();
  const [sheet, setSheet] = useState(false);
  const closeSheet = useCallback(() => setSheet(false), []);
  const [view, pickView] = useDelegateTab();
  const { status, unknown } = useExecutiveStatus();
  // Each view opens at its top.
  const scroller = useRef<HTMLElement | null>(null);
  useEffect(() => {
    scroller.current?.scrollTo({ top: 0 });
  }, [view]);

  useEffect(() => {
    const controller = new AbortController();
    getOutsideContent(controller.signal)
      .then(setApprovals)
      .catch(() => setApprovals(null));
    // The dial, the Approvals view and the sidebar's quick picker save the same setting.
    const stop = onApprovalsChanged<OutsideContentSetting>(setApprovals);
    return () => {
      controller.abort();
      stop();
    };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const read = () =>
      getTexts(controller.signal)
        .then(setTexts)
        .catch(() => setTexts(null));
    void read();
    window.addEventListener(TEXTS_CHANGED_EVENT, read);
    return () => {
      controller.abort();
      window.removeEventListener(TEXTS_CHANGED_EVENT, read);
    };
  }, []);

  const level = approvals?.mode ?? null;
  const settings = delegation.state === "ready" ? delegation.settings : null;
  const button =
    "flex-none rounded-lg border border-line px-3 py-1.5 text-sm font-medium text-fg hover:bg-surface-overlay";
  const whatItDoes = (
    <>
      <button type="button" onClick={() => setSheet(true)} className={`${button} lg:hidden`}>
        What it does for you
      </button>
      {!open && (
        <button type="button" onClick={() => setOpen(true)} className={`${button} hidden lg:block`}>
          What it does for you
        </button>
      )}
    </>
  );

  const week = summary?.week ?? null;
  const rules = lead.lead?.rules ?? [];
  const offers = summary?.offers.length ?? 0;
  const training = Boolean(lead.lead?.training || settings?.training?.training);
  const link = "font-medium text-accent hover:underline";
  const dialLinks = (
    <>
      <a href={`#${APPROVALS_ANCHOR}`} className={link}>
        {rules.length > 0 ? `Your rules (${rules.length})` : "Your rules"}
      </a>
      <a href={`#${APPROVALS_ANCHOR}`} className={link}>
        In training: {training ? "on" : "off"}
      </a>
      {offers > 0 && (
        <a href={`#${APPROVALS_ANCHOR}`} className={link}>
          Could go on its own ({offers})
        </a>
      )}
      <a href={`#${APPROVALS_ANCHOR}`} className={link}>
        Say it was written with AI
      </a>
    </>
  );

  return (
    <div className="flex flex-1 min-h-0">
      <main ref={scroller} className="flex-1 min-w-0 min-h-0 overflow-y-auto">
        <div className="max-w-6xl mx-auto px-4 sm:px-6 pt-6 sm:pt-8 pb-16">
          {/* Every view stays mounted, hidden when it isn't open, so a
              half-written edit is still there when you come back to it. */}
          <div hidden={view !== HOME_VIEW}>
            <div className="flex items-start justify-between gap-3">
              <h1 className="text-2xl sm:text-3xl tracking-tight font-semibold">What your Executive handles</h1>
            </div>
            <p className="mt-2 text-[15px] text-fg-muted leading-relaxed">
              Each job, who it speaks as, and what it did this week. Open one to change it.
            </p>

            <div className="mt-6 flex flex-col gap-4">
              <LevelDial setting={approvals} week={week} links={dialLinks} />

              <ul className="grid gap-4 md:grid-cols-2">
                {delegation.state !== "hidden" && (
                  <JobCard
                    href={`#${AS_YOU_ANCHOR}`}
                    icon="mail"
                    tone="text-sky-600 bg-sky-500/10 dark:text-sky-300"
                    title="Your email"
                    tag="As you"
                    body={
                      !settings
                        ? "Writes email in your voice from your own mailbox."
                        : settings.gmail.status !== "connected"
                          ? "Connect your Gmail or Outlook and it writes replies in your voice."
                          : reachOf(settings) === "off"
                            ? `Off: it never writes as you from ${settings.gmail.email}.`
                            : reachOf(settings) === "when_asked"
                              ? `Writes as you from ${settings.gmail.email} when you ask.`
                              : `Writes a reply to each email that needs you, in your voice, from ${settings.gmail.email}.`
                    }
                    foot={
                      settings && settings.gmail.status === "connected" && week?.went_as_you !== undefined
                        ? `${week.went_as_you} sent on their own · ${week.waited_as_you ?? 0} waited for you`
                        : settings && settings.gmail.status === "connected"
                          ? REACH_LABEL[reachOf(settings)]
                          : null
                    }
                    action={settings && settings.gmail.status !== "connected" ? "Connect" : "Change"}
                  />
                )}
                {lead.state !== "hidden" && (
                  <JobCard
                    href={`#${AS_ME_ANCHOR}`}
                    icon="bolt"
                    tone="text-violet-600 bg-violet-500/10 dark:text-violet-300"
                    title="Keeping things moving"
                    tag={!status || unknown ? "As itself" : status.paused ? "Paused" : "As itself"}
                    body="Follows up with people, books meetings, assigns tasks and starts workflows. Looks every day before your brief."
                    foot={
                      week?.went_as_me !== undefined
                        ? `${week.went_as_me} done on its own · ${week.waited_as_me ?? 0} waited for you`
                        : lead.lead
                          ? `${plural(lead.lead.done_today ?? 0, "thing", "things")} done today`
                          : null
                    }
                    action="Change"
                  />
                )}
                {lead.state === "ready" && lead.lead && (
                  <JobCard
                    href={`#${STANDING_ANCHOR}`}
                    icon="bookmark"
                    tone="text-amber-600 bg-amber-500/10 dark:text-amber-300"
                    title="Standing work"
                    tag="As itself"
                    body={
                      (lead.lead.jobs ?? []).length > 0
                        ? (lead.lead.jobs ?? [])
                            .slice(0, 2)
                            .map((job) => `“${job.text}”`)
                            .join(" ")
                        : "Give it something to keep doing, like a weekly update or chasing invoices."
                    }
                    foot={(lead.lead.jobs ?? []).length > 0 ? plural((lead.lead.jobs ?? []).length, "job", "jobs") : null}
                    action={(lead.lead.jobs ?? []).length > 0 ? "Change" : "Add one"}
                  />
                )}
                {texts?.available && (
                  <JobCard
                    href={`#${TEXTS_ANCHOR}`}
                    icon="text"
                    tone="text-emerald-600 bg-emerald-500/10 dark:text-emerald-300"
                    title="Your texts"
                    tag={texts.enabled && texts.paired ? "As you" : "Not set up"}
                    body="Reads your texts as they arrive and replies from your own number."
                    foot={
                      texts.enabled && texts.paired
                        ? plural(texts.conversations, "conversation", "conversations")
                        : "Android, with Open Executive for Chrome"
                    }
                    action={texts.enabled && texts.paired ? "Change" : "Set up"}
                  />
                )}
                <li className="flex flex-col justify-center gap-1 rounded-2xl border border-dashed border-line p-5">
                  <span className="text-[15px] font-semibold text-fg">Hand off something else</span>
                  <span className="text-sm text-fg-muted">
                    Just say it in chat, like “Keep an eye on the Acme renewal.”{" "}
                    <Link href="/?new=1" className={link}>
                      New chat
                    </Link>
                  </span>
                </li>
              </ul>

              <div className="flex flex-wrap gap-x-5 gap-y-1 border-t border-line pt-4 text-sm">
                <button
                  type="button"
                  onClick={() => (wide ? setOpen(true) : setSheet(true))}
                  className={`${link} cursor-pointer`}
                >
                  Everything it does on its own
                </button>
                <a href={`#${AS_ME_ANCHOR}`} className={link}>
                  Pause everything
                </a>
              </div>
            </div>
          </div>
          {view !== HOME_VIEW && (
            <>
              <button
                type="button"
                onClick={() => pickView(HOME_VIEW)}
                className="flex min-h-touch items-center gap-1 text-sm font-medium text-fg-muted hover:text-fg cursor-pointer"
              >
                <Icon name="chevron-left" />
                Handled
              </button>
              <div className="mt-1 flex items-start justify-between gap-3">
                <h1 className="text-2xl sm:text-3xl tracking-tight font-semibold">{VIEW_TITLE[view]}</h1>
                <div className="mt-1">{whatItDoes}</div>
              </div>
              <p className="mt-3 max-w-3xl text-[15px] text-fg-muted leading-relaxed">{VIEW_LEDE[view]}</p>
            </>
          )}
          <div hidden={view === HOME_VIEW} className="@container mt-5">
            <div hidden={view !== AS_YOU_ANCHOR} className="space-y-4">
              {delegation.state === "loading" && <PageSpinner />}
              {delegation.state === "error" && (
                <SettingsCard>
                  <p className="text-[15px] text-fg-muted">Couldn&apos;t load this setting.</p>
                </SettingsCard>
              )}
              {delegation.state === "hidden" && (
                <SettingsCard>
                  <p className="text-[15px] text-fg-muted leading-relaxed">
                    As you isn&apos;t available to you here. The owner of this Open Executive can turn it on for
                    team members.
                  </p>
                </SettingsCard>
              )}
              {settings && (
                <ActAsMeCard
                  load={delegation}
                  level={level}
                  texts={null}
                  side={
                    <>
                      {settings.team && <TeamSection team={settings.team} />}
                      {settings.handle_it?.enabled && <SentCard handleIt={settings.handle_it} />}
                    </>
                  }
                />
              )}
            </div>

            <div hidden={view !== TEXTS_ANCHOR}>
              {texts && !texts.available && (
                <SettingsCard>
                  <p className="text-[15px] text-fg-muted leading-relaxed">Texts aren&apos;t available here.</p>
                </SettingsCard>
              )}
              <TextsCard />
            </div>

            <div hidden={view !== AS_ME_ANCHOR}>
              <div className="grid gap-4 @4xl:grid-cols-2 @4xl:items-start">
                <AsMeCard lead={lead.lead} state={lead.state} setLead={lead.setLead} level={level} part="moving" />
              </div>
            </div>

            <div hidden={view !== STANDING_ANCHOR}>
              <AsMeCard lead={lead.lead} state={lead.state} setLead={lead.setLead} level={level} part="standing" />
            </div>

            <div hidden={view !== APPROVALS_ANCHOR}>
              <BeforeAnythingCard
                approvals={approvals}
                lead={lead.lead}
                leadState={lead.state}
                setLead={lead.setLead}
                delegation={settings}
                onDelegation={delegation.setSettings}
              />
            </div>
          </div>
        </div>
      </main>
      {wide && open && <WhatItDoesAside onClose={() => setOpen(false)} />}
      {!wide && sheet && <WhatItDoesSheet onClose={closeSheet} />}
    </div>
  );
}

// One job on the page: who it speaks as (or where it stands), what it does,
// and what it did this week. The whole card opens the job's view.
function JobCard({
  href,
  icon,
  tone,
  title,
  tag,
  body,
  foot,
  action,
}: {
  href: string;
  icon: IconName;
  tone: string;
  title: string;
  tag: string;
  body: ReactNode;
  foot: string | null;
  action: string;
}) {
  return (
    <li className="min-w-0">
      <a
        href={href}
        className="flex h-full flex-col gap-3 rounded-2xl border border-line bg-surface-elevated p-5 transition-colors hover:border-accent/40 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent"
      >
        <span className="flex items-center justify-between gap-3">
          <span className="flex min-w-0 items-center gap-3">
            <span className={`flex h-9 w-9 flex-none items-center justify-center rounded-xl ${tone}`}>
              <Icon name={icon} size="w-[18px] h-[18px]" />
            </span>
            <span className="text-[15px] sm:text-base font-semibold text-fg">{title}</span>
          </span>
          <span className="flex-none rounded-full bg-surface-overlay px-2.5 py-0.5 text-xs font-medium text-fg-muted">
            {tag}
          </span>
        </span>
        <span className="flex-1 text-sm text-fg-muted leading-relaxed break-words">{body}</span>
        <span className="flex items-center justify-between gap-3 border-t border-line pt-3 text-sm">
          <span className="min-w-0 text-fg">{foot}</span>
          <span className="flex-none font-medium text-accent">{action}</span>
        </span>
      </a>
    </li>
  );
}
