import assert from "node:assert/strict";
import { test } from "node:test";

import { NO, YES, yesFor, yesWord } from "../src/lib/cardWords.ts";

test("a held step's yes is the server's word, else Do it", () => {
  assert.equal(yesWord("Send"), "Send");
  assert.equal(yesWord("  Call "), "Call");
  // An older server sends no word: the button is never empty.
  assert.equal(yesWord(undefined), "Do it");
  assert.equal(yesWord(""), "Do it");
  assert.equal(yesWord("   "), "Do it");
  assert.equal(yesWord(3), "Do it");
  assert.equal(yesWord(null), "Do it");
});

test("a card of picked things says how many its yes does", () => {
  assert.equal(yesFor(1), "Do it");
  assert.equal(yesFor(3), "Do all 3");
  // Some left out: only the ticked ones.
  assert.equal(yesFor(2, false), "Do 2");
  assert.equal(yesFor(1, false), "Do it");
});

test("yes is Do it and no is Skip", () => {
  assert.equal(YES, "Do it");
  assert.equal(NO, "Skip");
});
