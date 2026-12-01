import assert from "node:assert/strict";
import test from "node:test";
import { fromEntry, mainChatEntry } from "../src/lib/mainChatEntry.ts";

test("a fresh ask opens the main chat with its messages", async () => {
  const seen = [];
  const out = await mainChatEntry(
    async () => ({ session_id: "main-1" }),
    async (id) => {
      seen.push(id);
      return [{ role: "user", content: "hi" }];
    },
  );
  assert.deepEqual(out, { sessionId: "main-1", messages: [{ role: "user", content: "hi" }] });
  assert.deepEqual(seen, ["main-1"]);
});

test("if the main chat can't be read, it is a new chat", async () => {
  const fail = async () => {
    throw new Error("down");
  };
  assert.deepEqual(await mainChatEntry(fail, async () => []), { sessionId: undefined, messages: [] });
  assert.deepEqual(await mainChatEntry(async () => ({ session_id: "m" }), fail), { sessionId: undefined, messages: [] });
});

test("a turn finishing in a replaced chat doesn't change the chat on screen", () => {
  let current = 1;
  const completed = [];
  const stale = [];
  const fromOld = fromEntry(1, () => current, (id) => completed.push(id), (id) => stale.push(id));
  current = 2; // New chat opened the main chat while the old turn streamed
  fromOld("side-x");
  assert.deepEqual(completed, []);
  assert.deepEqual(stale, ["side-x"]);
  fromEntry(2, () => current, (id) => completed.push(id))("main-1");
  assert.deepEqual(completed, ["main-1"]);
  fromEntry(1, () => current, (id) => completed.push(id))("ignored");
  assert.deepEqual(completed, ["main-1"]);
});
