import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { LEAD_NAMES, leadNameOf, lineAfterTitle, newestLines, showsAsCard } from "../src/lib/sideChatLines.ts";

test("the lead names match the backend's LEADS", () => {
  const py = readFileSync(new URL("../../core/openexecutive/memory/side_chats.py", import.meta.url), "utf8");
  const block = py.match(/^LEADS: dict\[str, str\] = \{([\s\S]*?)^\}/m);
  assert.ok(block, "LEADS not found in side_chats.py");
  const leads = Object.fromEntries([...block[1].matchAll(/"([^"]+)":\s*"([^"]+)"/g)].map((m) => [m[1], m[2]]));
  assert.deepEqual(LEAD_NAMES, leads);
});

test("a key names its lead; anything else is the Executive", () => {
  assert.equal(leadNameOf("gc"), "Legal");
  assert.equal(leadNameOf(""), "");
  assert.equal(leadNameOf(undefined), "");
  assert.equal(leadNameOf("toString"), "");
});

test("a line drops the lead and title it starts with", () => {
  const move = { lead_name: "Finance", title: "Move" };
  assert.equal(lineAfterTitle("Finance: Move: Atlas $3,850 fits", move), "Atlas $3,850 fits");
  assert.equal(lineAfterTitle("Move: Two options", { lead_name: "", title: "Move" }), "Two options");
  assert.equal(lineAfterTitle("Passed to Move: book Atlas", move), "Passed to Move: book Atlas");
  assert.equal(lineAfterTitle("Finance: Move: done", undefined), "Finance: Move: done");
});

test("only the newest done or needs-you report about a side chat is a card", () => {
  const msgs = [
    { content: "Finance started Move", note: { side_chat: "m", status: "working" } },
    { content: "Finance: Move: Waiting on you", note: { side_chat: "m", status: "needs_you" } },
    { content: "hi" },
    { content: "Started Flights", note: { side_chat: "f", status: "working" } },
    { content: "Finance: Move: Done", note: { side_chat: "m", status: "done" } },
  ];
  const chats = { m: { status: "done", lead_name: "Finance", title: "Move" }, f: { status: "working", lead_name: "", title: "Flights" } };
  const newest = newestLines(msgs, new Map(Object.entries(chats)));
  assert.deepEqual([...newest.entries()], [["m", 4]]);
  const cards = msgs.map((m, i) =>
    m.note ? showsAsCard({ status: m.note.status, text: m.content }, chats[m.note.side_chat], newest.get(m.note.side_chat) === i) : false,
  );
  assert.deepEqual(cards, [false, false, false, false, true]);
  // A side chat the main chat no longer lists stays a row.
  assert.equal(showsAsCard({ status: "done", text: "Finance: Move: Done" }, undefined, true), false);
});

test("a notice that isn't the side chat's report stays a row", () => {
  const flights = { status: "working", lead_name: "", title: "Flights" };
  assert.equal(showsAsCard({ status: "needs_you", text: "Not passed to Flights (the reply was stopped)" }, flights, true), false);
  // Nor a report the side chat has since moved on from.
  assert.equal(showsAsCard({ status: "needs_you", text: "Flights: Pick one" }, flights, true), false);
  assert.equal(showsAsCard({ status: "needs_you", text: "Flights: Pick one" }, { ...flights, status: "needs_you" }, true), true);
});

test("a notice after an open question leaves its card in place", () => {
  const move = { status: "needs_you", lead_name: "Finance", title: "Move" };
  const msgs = [
    { content: "Finance: Move: Pick Atlas or Bolt?", note: { side_chat: "m", status: "needs_you" } },
    { content: "Not passed to Move (the reply was stopped)", note: { side_chat: "m", status: "needs_you" } },
  ];
  const newest = newestLines(msgs, new Map([["m", move]]));
  assert.equal(newest.get("m"), 0);
  assert.equal(showsAsCard({ status: "needs_you", text: msgs[0].content }, move, newest.get("m") === 0), true);
  assert.equal(showsAsCard({ status: "needs_you", text: msgs[1].content }, move, newest.get("m") === 1), false);
});
