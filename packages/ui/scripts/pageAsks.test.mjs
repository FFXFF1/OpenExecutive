// Asks started from a page's own form, shown as rows on that page.
import assert from "node:assert/strict";
import { test } from "node:test";

import { askStage, keepAsk, KEEP_MS, loadAsks, MAX_ASKS, OUTCOME_MS, parseAsks, plainReply, STUCK_MS } from "../src/lib/pageAsks.ts";

const NOW = Date.parse("2026-11-28T20:00:00Z");
const ask = (session, minsAgo, extra = {}) => ({
  owner: "a@example.com",
  session,
  page: "texts",
  who: "Dana",
  what: "running late",
  at: new Date(NOW - minsAgo * 60_000).toISOString(),
  ...extra,
});

test("kept asks come back newest first; old, malformed and junk ones are dropped", () => {
  const raw = JSON.stringify([
    ask("a", 30),
    ask("b", 5),
    { session: "c", page: "texts" },
    { ...ask("e", 1), owner: undefined },
    ask("d", KEEP_MS / 60_000 + 1),
    ask("", 1),
    "nope",
  ]);
  assert.deepEqual(parseAsks(raw, NOW).map((a) => a.session), ["b", "a"]);
  assert.deepEqual(parseAsks("not json", NOW), []);
  assert.deepEqual(parseAsks('{"a":1}', NOW), []);
  assert.deepEqual(parseAsks(null, NOW), []);
});

test("at most MAX_ASKS are kept", () => {
  const many = Array.from({ length: MAX_ASKS + 5 }, (_, i) => ask(`s${i}`, i));
  assert.equal(parseAsks(JSON.stringify(many), NOW).length, MAX_ASKS);
});

test("no reply yet is working, and stuck once it has taken too long", () => {
  assert.deepEqual(askStage([], NOW - 1000, NOW), { stage: "working" });
  assert.deepEqual(askStage([{ role: "user", content: "Text Dana" }], NOW - 1000, NOW), { stage: "working" });
  assert.equal(askStage([{ role: "user", content: "Text Dana" }], NOW - STUCK_MS - 1, NOW).stage, "stuck");
});

test("a held step shows its card; the same card once", () => {
  const msgs = [
    { role: "user", content: "Text Dana" },
    {
      role: "assistant",
      content: "It's ready for your OK.",
      actions: [
        { type: "action_taken", tool: "send_text", summary: "Waiting for approval", decision_id: 7 },
        { type: "action_taken", tool: "send_text", summary: "Waiting for approval", decision_id: 7 },
      ],
    },
  ];
  assert.deepEqual(askStage(msgs, NOW, NOW), { stage: "waiting", cards: [7], own: [], reply: "It's ready for your OK." });
  assert.deepEqual(askStage(msgs, NOW, NOW, 0, ["send_text"]).own, [7]);
});

test("a card held for another step is shown, but isn't the page's own", () => {
  const msgs = [
    { role: "user", content: "Text Dana: Tuesday at 3?" },
    {
      role: "assistant",
      content: "I'll book it once you OK it.",
      actions: [{ type: "action_taken", tool: "create_calendar_event", summary: "Waiting for approval", decision_id: 4 }],
    },
  ];
  assert.deepEqual(askStage(msgs, NOW, NOW, 0, ["send_text"]), {
    stage: "waiting",
    cards: [4],
    own: [],
    reply: "I'll book it once you OK it.",
  });
});

test("a step that ran is done, in its chip's words", () => {
  const msgs = [
    { role: "user", content: "Text Dana" },
    { role: "assistant", content: "Sent.", actions: [{ type: "action_taken", tool: "send_text", summary: "Texted Dana" }] },
  ];
  assert.deepEqual(askStage(msgs, NOW, NOW, 0, ["send_text"]), {
    stage: "done",
    did: ["Texted Dana"],
    unsure: false,
    pending: false,
    failed: false,
    booked: false,
    reply: "Sent.",
  });
});

test("a step that may not have happened is done but unsure", () => {
  const msgs = [
    { role: "user", content: "Text Dana" },
    {
      role: "assistant",
      content: "Check your phone.",
      actions: [{ type: "action_taken", tool: "send_text", summary: "Not sure the text to Dana went", unsure: true }],
    },
  ];
  const stage = askStage(msgs, NOW, NOW, 0, ["send_text"]);
  assert.equal(stage.stage, "done");
  assert.equal(stage.unsure, true);
});

test("a reply that did nothing is a question back; a stopped one is stuck", () => {
  const asked = [{ role: "user", content: "Text Dana" }, { role: "assistant", content: "What's Dana's number?" }];
  assert.deepEqual(askStage(asked, NOW, NOW), { stage: "asked", reply: "What's Dana's number?" });
  const stopped = [{ role: "user", content: "x" }, { role: "assistant", content: "Look", stopped: true }];
  assert.equal(askStage(stopped, NOW, NOW).stage, "stuck");
});

test("a reply reads as plain text in a row", () => {
  assert.equal(plainReply("**Done.** I texted [Dana](/people/3) `now`."), "Done. I texted Dana now.");
  assert.equal(plainReply("## Heads up\nIt *went*."), "Heads up\nIt went.");
  assert.equal(plainReply("a".repeat(700), 10).length, 10);
});

test("an answer sent in the same chat is working until a newer reply is saved", () => {
  const earlier = [{ role: "user", content: "Text Dana" }, { role: "assistant", content: "What's Dana's number?" }];
  // The answer and its reply are saved together when the turn ends.
  assert.deepEqual(askStage(earlier, NOW - 1000, NOW, 2), { stage: "working" });
  assert.equal(askStage(earlier, NOW - STUCK_MS - 1, NOW, 2).stage, "stuck");
  const answered = [
    ...earlier,
    { role: "user", content: "617 555 0142" },
    { role: "assistant", content: "Sent.", actions: [{ type: "action_taken", tool: "send_text", summary: "Texted Dana" }] },
  ];
  assert.equal(askStage(answered, NOW - 1000, NOW, 2, ["send_text"]).stage, "done");
});

test("an ask answered from its row keeps how far the chat had got, across a reload", () => {
  const raw = JSON.stringify([ask("a", 1, { before: 2 }), ask("b", 1, { before: -1 }), ask("c", 1, { before: "2" })]);
  const kept = parseAsks(raw, NOW);
  assert.deepEqual(kept.map((a) => [a.session, a.before]), [["a", 2]]);
  const earlier = [{ role: "user", content: "Text Dana" }, { role: "assistant", content: "What's Dana's number?" }];
  assert.deepEqual(askStage(earlier, Date.parse(kept[0].at), NOW, kept[0].before), { stage: "working" });
});

test("a step other than the page's own is not done: the reply is a question back", () => {
  const msgs = [
    { role: "user", content: "Text Dana" },
    {
      role: "assistant",
      content: "Which Dana?",
      actions: [{ type: "action_taken", tool: "upsert_person", summary: "Updated Dana" }],
    },
  ];
  assert.deepEqual(askStage(msgs, NOW, NOW, 0, ["send_text"]), { stage: "asked", reply: "Which Dana?" });
});

test("a page shows only the signed-in person's own asks", () => {
  const store = new Map();
  globalThis.window = {
    sessionStorage: { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, v) },
  };
  try {
    const now = new Date().toISOString();
    keepAsk({ ...ask("a", 0), at: now });
    keepAsk({ ...ask("b", 0), at: now, owner: "b@example.com" });
    assert.deepEqual(loadAsks("texts", "a@example.com").map((a) => a.session), ["a"]);
    assert.deepEqual(loadAsks("texts", "b@example.com").map((a) => a.session), ["b"]);
    assert.deepEqual(loadAsks("calls", "a@example.com"), []);
  } finally {
    delete globalThis.window;
  }
});

const onWay = (who, id) => ({ type: "action_taken", tool: "send_text", summary: `Text to ${who} on its way`, pending: true, send_id: id });
const went = (who, id) => ({ type: "action_taken", tool: "send_text", summary: `Texted ${who}`, send_id: id });
const didnt = (who, id) => ({ type: "action_taken", tool: "send_text", summary: `Text to ${who} didn't go`, failed: true, send_id: id });

test("a step on its way is pending until the chat says how it went", () => {
  const sent = [
    { role: "user", content: "Text Dana" },
    { role: "assistant", content: "It's on its way.", actions: [onWay("Dana", 1)] },
  ];
  const waiting = askStage(sent, NOW, NOW, 0, ["send_text"]);
  assert.equal(waiting.stage, "done");
  assert.equal(waiting.pending, true);
  const ok = [...sent, { role: "assistant", content: 'Texted Dana: "running late"', actions: [went("Dana", 1)] }];
  assert.deepEqual(askStage(ok, NOW, NOW, 0, ["send_text"]), {
    stage: "done",
    did: ["Texted Dana"],
    unsure: false,
    pending: false,
    failed: false,
    booked: false,
    reply: 'Texted Dana: "running late"',
  });
  const bad = [...sent, { role: "assistant", content: "I couldn't text Dana: no signal. Nothing went.", actions: [didnt("Dana", 1)] }];
  const stage = askStage(bad, NOW, NOW, 0, ["send_text"]);
  assert.equal(stage.stage, "done");
  assert.equal(stage.failed, true);
  assert.deepEqual(stage.did, []);
  assert.equal(stage.reply, "I couldn't text Dana: no signal. Nothing went.");
});

test("the line saying how it went counts when it was saved before the turn's own rows", () => {
  // The send settled while the turn was still running: its line is saved
  // first, then the ask and its reply when the turn ends.
  const msgs = [
    { role: "assistant", content: "Texted Dana", actions: [went("Dana", 4)] },
    { role: "user", content: "Text Dana" },
    { role: "assistant", content: "It's on its way.", actions: [onWay("Dana", 4)] },
  ];
  const stage = askStage(msgs, NOW, NOW, 0, ["send_text"]);
  assert.equal(stage.pending, false);
  assert.deepEqual(stage.did, ["Texted Dana"]);
});

test("a line about another text doesn't settle this one", () => {
  const msgs = [
    { role: "user", content: "Text Dana" },
    { role: "assistant", content: "It's on its way.", actions: [onWay("Dana", 2)] },
    { role: "assistant", content: "Texted Sam", actions: [went("Sam", 9)] },
  ];
  assert.equal(askStage(msgs, NOW, NOW, 0, ["send_text"]).pending, true);
});

test("a line after a reply that wasn't on its way doesn't change it", () => {
  const msgs = [
    { role: "user", content: "Text Dana" },
    { role: "assistant", content: "What's her number?" },
    { role: "assistant", content: "Texted Sam: hi", actions: [went("Sam", 3)] },
  ];
  assert.deepEqual(askStage(msgs, NOW, NOW, 0, ["send_text"]), { stage: "asked", reply: "What's her number?" });
});

test("a line from an earlier turn before the answer is saved is no reply to it", () => {
  const msgs = [
    { role: "user", content: "Text Dana" },
    { role: "assistant", content: "What's her number?" },
    { role: "assistant", content: "Texted Sam: hi", actions: [went("Sam", 3)] },
  ];
  assert.deepEqual(askStage(msgs, NOW - 1000, NOW, 2, ["send_text"]), { stage: "working" });
});

test("two texts on their way are done once both lines are in, and failed if either didn't go", () => {
  const sent = [
    { role: "user", content: "Text Dana and Sam I'm late" },
    { role: "assistant", content: "Both on their way.", actions: [onWay("Dana", 5), onWay("Sam", 6)] },
  ];
  const dana = { role: "assistant", content: "I couldn't text Dana. Nothing went.", actions: [didnt("Dana", 5)] };
  const sam = { role: "assistant", content: "Texted Sam", actions: [went("Sam", 6)] };
  assert.equal(askStage([...sent, sam], NOW, NOW, 0, ["send_text"]).pending, true);
  const both = askStage([...sent, dana, sam], NOW, NOW, 0, ["send_text"]);
  assert.equal(both.stage, "done");
  assert.equal(both.failed, true);
  assert.deepEqual(both.did, ["Texted Sam"]);
  assert.equal(both.reply, "I couldn't text Dana. Nothing went.\nTexted Sam");
});

test("a later question typed in the same chat doesn't change the row", () => {
  const msgs = [
    { role: "user", content: "Text Dana: running late" },
    { role: "assistant", content: "It's on its way.", actions: [onWay("Dana", 7)] },
    { role: "user", content: "What's on my calendar today?" },
    { role: "assistant", content: "Two meetings." },
    { role: "assistant", content: "Texted Dana", actions: [went("Dana", 7)] },
  ];
  const stage = askStage(msgs, NOW, NOW, 0, ["send_text"]);
  assert.equal(stage.stage, "done");
  assert.equal(stage.pending, false);
  assert.deepEqual(stage.did, ["Texted Dana"]);
});

test("a text on its way that never says how it went is not sure, and stops waiting", () => {
  const sent = [
    { role: "user", content: "Text Dana" },
    { role: "assistant", content: "It's on its way.", actions: [onWay("Dana", 8)] },
  ];
  assert.equal(askStage(sent, NOW - OUTCOME_MS + 1000, NOW, 0, ["send_text"]).pending, true);
  const late = askStage(sent, NOW - OUTCOME_MS - 1, NOW, 0, ["send_text"]);
  assert.equal(late.pending, false);
  assert.equal(late.unsure, true);
});

test("a question back answered in Open chat moves the row on", () => {
  const msgs = [
    { role: "user", content: "Text Dana: running late" },
    { role: "assistant", content: "What's Dana's number?" },
    { role: "user", content: "What's on my calendar?" },
    { role: "assistant", content: "Two meetings." },
    { role: "user", content: "617 555 0142" },
    { role: "assistant", content: "Sent.", actions: [{ type: "action_taken", tool: "send_text", summary: "Texted Dana" }] },
  ];
  const stage = askStage(msgs, NOW, NOW, 0, ["send_text"]);
  assert.equal(stage.stage, "done");
  assert.deepEqual(stage.did, ["Texted Dana"]);
  // Only the unrelated turn so far: still the question.
  assert.deepEqual(askStage(msgs.slice(0, 4), NOW, NOW, 0, ["send_text"]), { stage: "asked", reply: "What's Dana's number?" });
});

test("an answer sent while Open chat was still answering finds its own turn", () => {
  const earlier = [{ role: "user", content: "Text Dana" }, { role: "assistant", content: "What's Dana's number?" }];
  // The Open chat turn ends first and saves its rows after `before`.
  const msgs = [
    ...earlier,
    { role: "user", content: "Text Sam hi" },
    { role: "assistant", content: "Sent.", actions: [{ type: "action_taken", tool: "send_text", summary: "Texted Sam" }] },
  ];
  assert.deepEqual(askStage(msgs, NOW - 1000, NOW, 2, ["send_text"], "617 555 0142"), { stage: "working" });
  const answered = [
    ...msgs,
    { role: "user", content: "617 555 0142" },
    { role: "assistant", content: "Sent.", actions: [{ type: "action_taken", tool: "send_text", summary: "Texted Dana" }] },
  ];
  assert.deepEqual(askStage(answered, NOW - 1000, NOW, 2, ["send_text"], "617 555 0142").did, ["Texted Dana"]);
  // Kept across a reload.
  const kept = parseAsks(JSON.stringify([ask("a", 1, { before: 2, answer: "617 555 0142" }), ask("b", 1, { answer: 5 })]), NOW);
  assert.deepEqual(kept.map((a) => [a.session, a.answer]), [["a", "617 555 0142"]]);
});

test("a reply with one text sent and one on its way waits for the second", () => {
  const sent = [
    { role: "user", content: "Text Dana the plan" },
    { role: "assistant", content: "One went, one is on its way.", actions: [went("Dana", 10), onWay("Dana", 11)] },
  ];
  const waiting = askStage(sent, NOW, NOW, 0, ["send_text"]);
  assert.equal(waiting.pending, true);
  const bad = askStage(
    [...sent, { role: "assistant", content: "The second text to Dana didn't go.", actions: [didnt("Dana", 11)] }],
    NOW, NOW, 0, ["send_text"],
  );
  assert.equal(bad.pending, false);
  assert.equal(bad.failed, true);
  assert.deepEqual(bad.did, ["Texted Dana"]);
  // A sent text beside one the browser couldn't confirm is a doubt.
  const mixed = [
    { role: "user", content: "Text Dana and Sam" },
    {
      role: "assistant",
      content: "Done.",
      actions: [went("Sam", 12), { type: "action_taken", tool: "send_text", summary: "Not sure the text to Dana went", unsure: true, send_id: 13 }],
    },
  ];
  assert.equal(askStage(mixed, NOW, NOW, 0, ["send_text"]).unsure, true);
});

test("a step booked for later is done and booked", () => {
  const msgs = [
    { role: "user", content: "Text Dana on Tuesday" },
    {
      role: "assistant",
      content: "Booked for Tuesday at 9.",
      actions: [{ type: "action_taken", tool: "send_text", summary: "Text to Dana booked on Tue Dec 1 at 9:00 AM", booked: true, send_id: 3 }],
    },
  ];
  const stage = askStage(msgs, NOW, NOW, 0, ["send_text"]);
  assert.equal(stage.stage, "done");
  assert.equal(stage.booked, true);
  assert.equal(stage.pending, false);
  assert.equal(stage.unsure, false);
});

test("a stage names the saved ids of what the row shows, oldest first", () => {
  const sent = { type: "action_taken", tool: "send_text", summary: "Texting Dana", pending: true, send_id: 3 };
  const went = { type: "action_taken", tool: "send_text", summary: "Texted Dana", send_id: 3 };
  const msgs = [
    { role: "user", content: "Text Dana" },
    { role: "assistant", id: 11, content: "On its way.", actions: [sent] },
    { role: "assistant", id: 14, content: "Texted Dana.", actions: [went] },
  ];
  const done = askStage(msgs, NOW, NOW, 0, ["send_text"]);
  assert.equal(done.stage, "done");
  assert.deepEqual(done.shown, [11, 14]);
  const question = askStage(
    [{ role: "user", content: "Text Dana" }, { role: "assistant", id: 9, content: "Which Dana?" }],
    NOW,
    NOW,
    0,
    ["send_text"],
  );
  assert.deepEqual(question, { stage: "asked", reply: "Which Dana?", shown: [9] });
});
