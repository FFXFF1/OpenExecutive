import assert from "node:assert/strict";
import test from "node:test";
import { confirmRedoText, dropLastTurn, lastMessageIndex, lastTurn, lastTurnWords, moveFrom, movedAnchor } from "../src/lib/chatTurns.ts";

const user = (content) => ({ role: "user", content });
const reply = (content, id, actions) => ({ role: "assistant", content, id, ...(actions ? { actions } : {}) });
const WEB = "3f2c9a1e-7d1b-4b8e-9a0c-1f2e3d4c5b6a";

test("a saved last reply can be redone in a web chat", () => {
  const msgs = [user("hi"), reply("hello", 1), user("plan my week"), reply("here", 2)];
  assert.deepEqual(lastTurn(msgs, WEB), {
    replyIndex: 3,
    userIndex: 2,
    replyId: 2,
    canRedo: true,
    didSomething: false,
  });
});

test("the last user message is found past several queued ones", () => {
  const msgs = [user("a"), user("b"), reply("ok", 7)];
  const t = lastTurn(msgs, WEB);
  assert.equal(t.userIndex, 1);
  assert.equal(t.canRedo, true);
});

test("no redo without a session, in a channel chat, or before the reply is saved", () => {
  const msgs = [user("hi"), reply("hello", 1)];
  assert.equal(lastTurn(msgs, null).canRedo, false);
  assert.equal(lastTurn(msgs, "slack:dm:U123").canRedo, false);
  assert.equal(lastTurn(msgs, "telegram:42").canRedo, false);
  const unsaved = lastTurn([user("hi"), { role: "assistant", content: "..." }], WEB);
  assert.equal(unsaved.replyIndex, null);
  assert.equal(unsaved.replyId, null);
  assert.equal(unsaved.canRedo, false);
});

test("a chat ending on the user's message has no reply to redo", () => {
  const t = lastTurn([reply("hello", 1), user("still there?")], WEB);
  assert.equal(t.replyIndex, null);
  assert.equal(t.userIndex, null);
  assert.equal(t.canRedo, false);
  assert.equal(lastTurn([], WEB).canRedo, false);
});

test("a reply with actions did something", () => {
  const msgs = [user("email Sam"), reply("done", 4, [{ tool: "send_email", summary: "Sent an email to Sam" }])];
  assert.equal(lastTurn(msgs, WEB).didSomething, true);
  assert.equal(lastTurn([user("x"), reply("y", 5, [])], WEB).didSomething, false);
});

test("dropLastTurn removes the last reply and the messages it answered", () => {
  const msgs = [user("hi"), reply("hello", 1), user("a"), user("b"), reply("ok", 2)];
  assert.deepEqual(dropLastTurn(msgs), msgs.slice(0, 2));
  assert.deepEqual(dropLastTurn([user("only"), reply("one", 1)]), []);
  assert.deepEqual(dropLastTurn([]), []);
});

test("confirmRedoText names the first action, or says what kind", () => {
  assert.equal(
    confirmRedoText([{ summary: "Sent an email to Sam" }]),
    'That answer already did something ("Sent an email to Sam"). Doing it again could repeat it. Go ahead?',
  );
  assert.match(confirmRedoText([]), /sent a message, booked a meeting or filed a card/);
});

test("a chip for a step that didn't happen isn't something done", () => {
  const failed = { tool: "send_text", summary: "Text to Dana didn't go", failed: true };
  const msgs = [user("text Dana"), reply("The text to Dana didn't go.", 6, [failed])];
  assert.equal(lastTurn(msgs, WEB).didSomething, false);
  const went = { tool: "send_text", summary: "Texted Sam" };
  assert.match(confirmRedoText([failed, went]), /"Texted Sam"/);
});

test("move to a new chat names the reply after the message, never in the first turn", () => {
  const msgs = [user("sentry issues?"), reply("15", 1), user("stripe subs?"), reply("2", 2), user("balance?"), reply("$133", 3), user("and refunds?")];
  assert.equal(moveFrom(msgs, 0), null);
  assert.equal(moveFrom(msgs, 2), 2);
  assert.equal(moveFrom(msgs, 4), 3);
  assert.equal(moveFrom(msgs, 1), null);
  // Not answered yet: nothing to move from.
  assert.equal(moveFrom(msgs, 6), null);
  // Only from the first message of a turn: one after an unanswered message
  // would take that one along.
  const unanswered = [user("a"), reply("A", 1), user("b"), user("c"), reply("C", 3)];
  assert.equal(moveFrom(unanswered, 3), null);
  assert.equal(moveFrom(unanswered, 2), 3);
});

test("a moved note stays under the nearest reply once its own is taken back", () => {
  const msgs = [user("a"), reply("A", 2), user("b"), reply("B2", 9)];
  assert.equal(movedAnchor(msgs, 9), 9);
  // Reply 4 was redone as 9: the note goes under the reply before it.
  assert.equal(movedAnchor(msgs, 4), 2);
  assert.equal(movedAnchor(msgs, 1), 0);
});

test("a side chat's line after the reply never ends the turn", () => {
  const note = (content) => ({ role: "assistant", content, id: 9, note: { side_chat: "s1", status: "working", lead: "" } });
  const msgs = [user("hi"), reply("hello", 1), note("Finance: Quotes: 2 in"), user("move it"), reply("started", 2), note("Started Quotes")];
  const t = lastTurn(msgs, WEB);
  assert.equal(t.replyIndex, 4);
  assert.equal(t.userIndex, 3);
  assert.equal(t.replyId, 2);
  assert.equal(lastMessageIndex(msgs), 4);
  assert.deepEqual(dropLastTurn(msgs).map((m) => m.content), ["hi", "hello", "Finance: Quotes: 2 in", "Started Quotes"]);
  assert.deepEqual(lastTurnWords(msgs), ["move it"]);
});
