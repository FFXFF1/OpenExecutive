import assert from "node:assert/strict";
import test from "node:test";
import { countLabel, foldsAboutYou, parseOpen, setAllOpen, toggleOpen } from "../src/lib/folds.ts";

test("nothing stored means every section starts closed", () => {
  assert.deepEqual(parseOpen(null), []);
  assert.deepEqual(parseOpen(""), []);
});

test("junk in storage is ignored, not thrown", () => {
  assert.deepEqual(parseOpen("{not json"), []);
  assert.deepEqual(parseOpen('{"company":true}'), []);
  assert.deepEqual(parseOpen('["company", 3, null, "learned"]'), ["company", "learned"]);
});

test("toggling opens a closed section and closes an open one", () => {
  assert.deepEqual(toggleOpen([], "company"), ["company"]);
  assert.deepEqual(toggleOpen(["company", "learned"], "company"), ["learned"]);
});

test("open all and close all", () => {
  assert.deepEqual(setAllOpen(["you", "company"], true), ["you", "company"]);
  assert.deepEqual(setAllOpen(["you", "company"], false), []);
});

test("counts read as words", () => {
  assert.equal(countLabel(1, "lesson", "lessons"), "1 lesson");
  assert.equal(countLabel(14, "lesson", "lessons"), "14 lessons");
  assert.equal(countLabel(0, "thing", "things"), "0 things");
});

test("About you folds only when what you said was read", () => {
  assert.equal(foldsAboutYou(true, []), true);
  assert.equal(foldsAboutYou(true, undefined), true); // still loading
  assert.equal(foldsAboutYou(true, null), false); // history failed: own title and frame
  assert.equal(foldsAboutYou(false, []), false); // a teammate's page doesn't fold it
});
