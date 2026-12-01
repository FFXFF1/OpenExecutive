// The Texts page's ask: now, or booked for a time with the person's offset.
import assert from "node:assert/strict";
import { test } from "node:test";

import { localInput, offsetWords, textAsk } from "../src/lib/textAsk.ts";

test("a text for now is the ask as typed", () => {
  assert.equal(textAsk({ who: " Dana  Ruiz ", number: "", what: "running late ", at: null }), "Text Dana Ruiz: running late");
  assert.equal(textAsk({ who: "", number: "555 0142", what: "hi", at: null }), "Text (555 0142): hi");
});

test("a text for later names its day, time and UTC offset", () => {
  const at = new Date(2026, 11, 1, 9, 5);
  const ask = textAsk({ who: "Dana", number: "", what: "see you at 3", at });
  assert.ok(ask.startsWith("Text Dana on "), ask);
  assert.ok(ask.includes(`(my time, UTC${offsetWords(at)})`), ask);
  assert.ok(ask.endsWith(": see you at 3"), ask);
  assert.match(offsetWords(at), /^[+-]\d\d:\d\d$/);
});

test("a datetime-local value is the time in this browser", () => {
  assert.equal(localInput(new Date(2026, 0, 2, 3, 4)), "2026-01-02T03:04");
});
