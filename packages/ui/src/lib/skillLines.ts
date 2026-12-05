// Wording for How I do things (lib/api.ts LearnedSkill). Kept free of React
// so scripts/skillLines.test.mjs can run it under plain node.

import type { LearnedSkill } from "./api";

const DAY_MS = 86_400_000;
const MONTH = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const WEEKDAY = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

/** "today", "yesterday", "Tue" (this past week), else "Oct 3", in local time. */
export function shortWhen(iso: string, now: Date = new Date()): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const day = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const days = Math.round((day(now) - day(d)) / DAY_MS);
  if (days <= 0) return "today";
  if (days === 1) return "yesterday";
  if (days < 7) return WEEKDAY[d.getDay()];
  return `${MONTH[d.getMonth()]} ${d.getDate()}`;
}

/** "Used 3 times · last Tue", or "Learned yesterday" for one not used yet. */
export function skillUseLine(skill: Pick<LearnedSkill, "uses" | "last_used_at" | "created_at">, now: Date = new Date()): string {
  if (skill.uses <= 0 || !skill.last_used_at) return `Learned ${shortWhen(skill.created_at, now)}`;
  const times = skill.uses === 1 ? "Used once" : `Used ${skill.uses} times`;
  return `${times} · last ${shortWhen(skill.last_used_at, now)}`;
}

/** "New" for one learned this past week and not used yet, "Not used lately"
 *  for one untouched for 30 days, else nothing. */
export function skillBadge(
  skill: Pick<LearnedSkill, "uses" | "last_used_at" | "created_at" | "updated_at">,
  now: Date = new Date(),
): "New" | "Not used lately" | null {
  const age = (iso: string | null) => (iso ? now.getTime() - new Date(iso).getTime() : Infinity);
  if (skill.uses === 0 && age(skill.created_at) < 7 * DAY_MS) return "New";
  if (Math.min(age(skill.last_used_at), age(skill.updated_at)) > 30 * DAY_MS) return "Not used lately";
  return null;
}

/** One line per item in a text box, blank lines dropped. */
export function linesOf(text: string): string[] {
  return text
    .split("\n")
    .map((l) => l.trim())
    .filter(Boolean);
}

/** What a change says, with whose it was: "You edited it." / "I added ...". */
export function changeLine(change: { by: string; note: string }): string {
  if (change.by === "person") return change.note || "You edited it.";
  return change.note || "I updated the steps.";
}
