import assert from "node:assert/strict";
import test from "node:test";
import { saysLine, stackByKind } from "../src/lib/forYouStacks.ts";

const it = (key, stack = "") => ({ key, stack });
const shape = (out) => out.map((e) => (e.type === "item" ? e.item.key : `${e.kind}:${e.items.map((i) => i.key).join(",")}`));

test("the first item stays a full card, even when it is a text", () => {
  assert.deepEqual(shape(stackByKind([it("t1", "text"), it("t2", "text"), it("t3", "text")])), ["t1", "text:t2,t3"]);
});

test("each kind becomes one stack where its first item was; others stay where they were", () => {
  const q = [it("d1"), it("t1", "text"), it("e1", "email"), it("d2"), it("t2", "text"), it("e2", "email"), it("t3", "text")];
  assert.deepEqual(shape(stackByKind(q)), ["d1", "text:t1,t2,t3", "email:e1,e2", "d2"]);
});

test("a kind with one item after the first stays a full card", () => {
  assert.deepEqual(shape(stackByKind([it("d1"), it("t1", "text"), it("d2")])), ["d1", "t1", "d2"]);
  assert.deepEqual(stackByKind([]), []);
});

test("the row's line says what it would send", () => {
  assert.equal(saysLine(" On my way "), "I'll send: On my way");
  assert.equal(saysLine(""), "");
});
