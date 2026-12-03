import assert from "node:assert/strict";
import test from "node:test";
import { FOLD_CHARS, FOLD_LINES, longMessage, showAllLabel } from "../src/lib/longMessage.ts";

const lines = (n) => Array.from({ length: n }, (_, i) => `line ${i + 1}`).join("\n");

test("a short message stays open", () => {
  assert.deepEqual(longMessage("Can you check this contract?"), { folds: false, lines: 1 });
  assert.equal(longMessage(lines(FOLD_LINES)).folds, false);
  assert.equal(longMessage("").folds, false);
});

test("more lines than the limit folds, and the button counts them", () => {
  const m = longMessage(lines(80));
  assert.deepEqual(m, { folds: true, lines: 80 });
  assert.equal(showAllLabel(m), "Show all 80 lines");
});

test("one long paragraph folds on its length, without a line count", () => {
  const m = longMessage("word ".repeat(FOLD_CHARS / 4));
  assert.equal(m.folds, true);
  assert.equal(m.lines, 1);
  assert.equal(showAllLabel(m), "Show all");
});

test("trailing blank lines don't count, and Windows line breaks do", () => {
  assert.equal(longMessage(`${lines(FOLD_LINES)}\n\n\n\n`).folds, false);
  assert.equal(longMessage(lines(20).replace(/\n/g, "\r\n")).lines, 20);
});

test("a big count reads with a comma", () => {
  assert.equal(showAllLabel(longMessage(lines(1500))), "Show all 1,500 lines");
});
