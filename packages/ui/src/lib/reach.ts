import type { DelegationSettings, OutsideContentMode, ReachStep } from "@/lib/api";

// Delegate (named Handled in the menu) is one page (app/delegate/page.tsx):
// the jobs it handles for you, each opening its own view. How far it
// goes as you is one setting on the server (PUT /delegation/reach), shown as
// one picker in the As you block: Off, When you ask, Your inbox. What goes on
// its own from the inbox is the Approvals level's call (the Before anything
// goes out block, and Settings → Your Executive), held back by In training;
// there is no switch for it.

// Where each block sits, for links from Home, What it does for you and the
// older tabs' addresses.
export const AS_YOU_ANCHOR = "as-you";
export const AS_ME_ANCHOR = "as-me";
export const APPROVALS_ANCHOR = "approvals";
// The Approvals tab's earlier address, still opened by older links.
const OLD_APPROVALS_ANCHOR = "before-anything-goes-out";
export const AS_YOU_HREF = `/delegate#${AS_YOU_ANCHOR}`;
export const AS_ME_HREF = `/delegate#${AS_ME_ANCHOR}`;
export const APPROVALS_HREF = `/delegate#${APPROVALS_ANCHOR}`;

export const REACH_ORDER: ReachStep[] = ["off", "when_asked", "inbox"];

// Short names for the As you tab's badge, the same as the picker's choices.
export const REACH_LABEL: Record<ReachStep, string> = { off: "Off", when_asked: "When you ask", inbox: "Your inbox" };

// The page's views, named by their anchors so the old links still land on
// the right one. No anchor is the page itself: the jobs it handles, each a
// card that opens its own view, and When it asks you first on top.
export const HOME_VIEW = "home";
export const TEXTS_ANCHOR = "texts";
export const STANDING_ANCHOR = "standing";
export const TEXTS_HREF = `/delegate#${TEXTS_ANCHOR}`;
export const STANDING_HREF = `/delegate#${STANDING_ANCHOR}`;
export type DelegateTab =
  | typeof HOME_VIEW
  | typeof AS_YOU_ANCHOR
  | typeof TEXTS_ANCHOR
  | typeof AS_ME_ANCHOR
  | typeof STANDING_ANCHOR
  | typeof APPROVALS_ANCHOR;
export const DELEGATE_TABS: DelegateTab[] = [
  HOME_VIEW,
  AS_YOU_ANCHOR,
  TEXTS_ANCHOR,
  AS_ME_ANCHOR,
  STANDING_ANCHOR,
  APPROVALS_ANCHOR,
];

// Which view a link's #hash opens. Anything else opens the page itself.
export function tabFromHash(hash: string): DelegateTab {
  const raw = hash.replace(/^#/, "");
  const id = raw === OLD_APPROVALS_ANCHOR ? APPROVALS_ANCHOR : raw;
  return id !== HOME_VIEW && (DELEGATE_TABS as string[]).includes(id) ? (id as DelegateTab) : HOME_VIEW;
}

// What goes on its own from your inbox at each Approvals level
// (delegation/handle_it.py, invites.py, action_cards.py), once In training
// lets it.
export const APPROVALS_SENDS: Record<OutsideContentMode, { label: string; line: string }> = {
  ask: {
    label: "Careful",
    line: "Nothing goes on its own. Every reply, follow-up, invite and suggested action waits for you.",
  },
  outsiders: {
    label: "Balanced",
    line: "Replies and follow-ups go when it's sure and they leave nothing for you to answer, to the people the email was already with. Invites and suggested actions go for your team and contacts.",
  },
  trust: {
    label: "Hands-off",
    line: "Replies and follow-ups go when it's sure and they leave nothing for you to answer, to the people the email was already with. Invites from people you've written to and suggested actions for anyone go too.",
  },
};

// What the Executive does in its own name at each level (orchestrator/take_the_lead.py).
export const APPROVALS_LEADS: Record<OutsideContentMode, string> = {
  ask: "Every action waits for your yes.",
  outsiders: "Your team and contacts go. Someone new, money, contracts, people decisions, deleting or sharing, and sends to more than five people wait.",
  trust: "Everything goes. Only your rules still wait.",
};

export function reachOf(settings: DelegationSettings): ReachStep {
  if (!settings.enabled) return "off";
  return settings.inbox?.enabled ? "inbox" : "when_asked";
}

// The As you tab's badge: the step, and "In training" beside it while that
// is on and it writes as you at all, so it reads from the tab row.
export function asYouBadge(settings: DelegationSettings): string {
  const step = reachOf(settings);
  return step !== "off" && settings.training?.training ? `${REACH_LABEL[step]} · In training` : REACH_LABEL[step];
}

// The "Now:" line under the As you picker.
export function reachLine(step: ReachStep, inTraining: boolean, level: OutsideContentMode | null): string {
  if (step === "off") return "It never writes as you.";
  if (step === "when_asked") return "Ask in chat and the draft waits in your Drafts. You send it.";
  if (inTraining) return "It drafts replies to your inbox. In training, every one waits for you until you allow that person.";
  if (level === "ask" || level === null) return "It drafts replies to your inbox. On Careful, every one waits for you.";
  return `On ${APPROVALS_SENDS[level].label} it sends a reply itself when it is sure and the reply leaves nothing for you to answer. The rest wait on Home.`;
}

export function sentTodayLine(n: number): string {
  return n === 1 ? "Sent 1 reply on its own today." : `Sent ${n} replies on its own today.`;
}

// The tab a click on a link opens on this page, or null when it leaves the
// page alone: a click that opens a new tab or window (a modifier key, a
// button other than the left one, a target other than this one), or a link
// to somewhere other than Delegate. A plain /delegate link opens the page.
export function tabForClick(click: {
  button: number;
  modified: boolean;
  target: string;
  href: string;
  origin: string;
}): DelegateTab | null {
  if (click.button !== 0 || click.modified) return null;
  if (click.target && click.target !== "_self") return null;
  const url = new URL(click.href, click.origin);
  if (url.origin !== click.origin || url.pathname !== "/delegate") return null;
  return tabFromHash(url.hash);
}

// How many history entries the open view is past the page, so going back to
// the page can step back that far instead of adding the page again. A link
// clicked from one view to another adds an entry; a pick that only replaces
// the address (replaced) doesn't. Null when it isn't known (a reload, Back,
// Forward or a typed address), and going back then replaces the address.
export function stepsAfter(
  steps: number | null,
  from: DelegateTab,
  to: DelegateTab,
  replaced = false,
): number | null {
  if (to === HOME_VIEW) return 0;
  if (from === to) return steps;
  if (from === HOME_VIEW) return replaced ? null : 1;
  if (replaced) return steps;
  return steps === null ? null : steps + 1;
}
