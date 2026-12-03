import assert from "node:assert/strict";
import test from "node:test";
import { chipSummary, dropReplaced, groupActions, heldCardIds, opensDetails, otherCardIds } from "../src/lib/actionChips.ts";

const drive = (target) => ({
  tool: "google_workspace__search_drive_files",
  summary: "Searched Drive",
  target,
});

test("repeats of the same action collapse into one chip, in first-seen order", () => {
  const groups = groupActions([
    drive('"harbor point lpa"'),
    { tool: "google_workspace__get_drive_file_content", summary: "Read a Drive file", target: "LPA.pdf" },
    drive('"cash reserve"'),
  ]);
  assert.deepEqual(
    groups.map((g) => [g.summary, g.runs.length]),
    [["Searched Drive", 2], ["Read a Drive file", 1]],
  );
  assert.deepEqual(
    groups[0].runs.map((r) => r.target),
    ['"harbor point lpa"', '"cash reserve"'],
  );
});

test("built-in actions with different wording stay separate chips", () => {
  const groups = groupActions([
    { tool: "create_alert", summary: "Flagged for review: churn risk" },
    { tool: "create_alert", summary: "Flagged for review: late invoice" },
  ]);
  assert.equal(groups.length, 2);
});

test("an old raw tool name reads as words", () => {
  assert.equal(
    chipSummary("Called google_workspace__search_drive_files"),
    "Used search drive files",
  );
  assert.equal(chipSummary("Called microsoft_365__get-mail-message"), "Used get mail message");
  assert.equal(chipSummary("Sent an email"), "Sent an email");
  const groups = groupActions([
    { tool: "google_workspace__search_drive_files", summary: "Called google_workspace__search_drive_files" },
    { tool: "google_workspace__search_drive_files", summary: "Called google_workspace__search_drive_files" },
  ]);
  assert.deepEqual(groups.map((g) => [g.summary, g.runs.length]), [["Used search drive files", 2]]);
});

test("a chip opens its list for a repeat or a connected tool with a target", () => {
  const [repeat] = groupActions([drive("a"), drive("b")]);
  assert.equal(opensDetails(repeat), true);
  const [single] = groupActions([drive('"lpa"')]);
  assert.equal(opensDetails(single), true);
  const [bare] = groupActions([drive(null)]);
  assert.equal(opensDetails(bare), false);
  const [builtIn] = groupActions([{ tool: "create_alert", summary: "Flagged for review: x", target: "x" }]);
  assert.equal(opensDetails(builtIn), false);
  const [linked] = groupActions([{ ...drive("x"), link: "/artifacts" }]);
  assert.equal(opensDetails(linked), false);
});

test("a repeat with nothing to list stays a plain chip with its count", () => {
  const [bare] = groupActions([drive(null), drive(null), drive(null)]);
  assert.equal(bare.runs.length, 3);
  assert.equal(opensDetails(bare), false);
});

test("a draft written again in the same reply drops the earlier draft's chip", () => {
  const draft = (row, replaces) => ({
    tool: "ghostwrite_email",
    summary: "Drafted an email as you to kyle@example.com — in your Drafts",
    draft: { row, to: ["kyle@example.com"], cc: [], subject: "Roofs", preview: "Hi", ...(replaces ? { replaces } : {}) },
  });
  const kept = dropReplaced([draft(68), drive('"roofs"'), draft(69, [68])]);
  assert.deepEqual(kept.map((a) => a.draft?.row ?? a.tool), ["google_workspace__search_drive_files", 69]);
  // Nothing replaced: the same list back.
  const plain = [draft(70), draft(71)];
  assert.equal(dropReplaced(plain), plain);
});

test("a turn's held steps name their cards once each, in the order held", () => {
  assert.deepEqual(
    heldCardIds([
      { decision_id: 7 },
      { tool: "search", summary: "Searched Drive" },
      { decision_id: null },
      { decision_id: 3 },
      { decision_id: 7 },
    ]),
    [7, 3],
  );
  assert.deepEqual(heldCardIds([]), []);
});

test("a card shown while the turn still runs can't be approved until it ends", async () => {
  const { readFile } = await import("node:fs/promises");
  const src = (name) => readFile(new URL(`../src/components/${name}`, import.meta.url), "utf8");
  // lockApprove turns Approve off with or without a chat handler (the live
  // slot and a streaming reply pass none); approveDisabled alone still only
  // stops an Approve that goes through the chat. Every yes on the card:
  // Edit's, the button's, and In training's "and on its own next time".
  const card = await src("ChatHeldActionCard.tsx");
  assert.equal(
    card.split("busy !== null || lockApprove || (onApprove !== undefined && approveDisabled)").length - 1,
    3,
  );
  // Every kind of card under a running turn is locked alike, and a card
  // held after the first is loaded when its id arrives.
  const cards = await src("ActionCards.tsx");
  assert.equal(cards.split("lockApprove={lockApprove}").length - 1, 4);
  assert.match(cards, /useActionCards\(ids\.join\(","\)\)/);
  // What is ticked on an action card is lost when the card is put up again
  // at the end of the turn (all ticked), so the ticks wait with Approve.
  assert.match(cards, /onChange=\{\(\) => toggle\(action\.index\)\}\s+disabled=\{busy !== null \|\| lockApprove\}/);
  assert.match(cards, /checked=\{nextTime\}\s+disabled=\{busy !== null \|\| lockApprove\}/);
  assert.match(await src("ChatMeetingCard.tsx"), /busy !== null \|\| lockApprove/);
  assert.match(await src("ChatAppActionCard.tsx"), /busy !== null \|\| lockApprove/);
  // Edit waits too: the card is put up again when the turn ends, and
  // changes typed before that would be lost.
  assert.match(card, /setEditing\(true\)\} disabled=\{busy !== null \|\| lockApprove\}/);
  const chat = await src("Chat.tsx");
  assert.match(chat, /<ChatActionCards ids=\{heldNow\} lockApprove \/>/);
  // One place for it before and after the reply's first words, so it
  // isn't taken down and loaded again when they arrive.
  assert.equal(chat.split("ids={heldNow}").length - 1, 1);
  assert.match(chat, /isStreaming[\s\S]{0,400}cardsShownBelow/);
});

test("an id that came after the last load isn't taken for another kind of card", () => {
  // 7 is an action card, 9 is not; both were in the load that finished.
  assert.deepEqual(otherCardIds([7, 9], [7], "7,9"), [9]);
  // 3 arrived since: until a load that asked for it is back, nothing says
  // what kind it is, so it is looked up as none.
  assert.deepEqual(otherCardIds([7, 9, 3], [7], "7,9"), [9]);
  assert.deepEqual(otherCardIds([7, 9, 3], [7, 3], "7,9,3"), [9]);
  assert.deepEqual(otherCardIds([7, 9, 3], [7], "7,9,3"), [9, 3]);
  assert.deepEqual(otherCardIds([12], [], "1,2"), []);
  assert.deepEqual(otherCardIds([], [], ""), []);
});

test("the chat shows every held step's card by the server's word, never by its kind", async () => {
  const { readFile } = await import("node:fs/promises");
  const card = await readFile(new URL("../src/components/ChatHeldActionCard.tsx", import.meta.url), "utf8");
  // decisions.get_decision says held_step for each check's card (Approvals,
  // Your rules, Careful, In training): the chat must not pick by kind.
  assert.match(card, /raw\.held_step === true/);
  assert.doesNotMatch(card, /decision_class/);
  // In training's "on its own next time" goes through the chat's approve too.
  assert.match(card, /viaChat\(undefined, true\)/);
});
