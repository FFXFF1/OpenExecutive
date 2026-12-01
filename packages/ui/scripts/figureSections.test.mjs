import assert from "node:assert/strict";
import test from "node:test";
import { figureSections, lifeOf, moveLabel } from "../src/lib/figureSections.ts";

test("figures sort into Work then Personal, keeping their order", () => {
  const rows = [
    { id: 1, life: "personal" },
    { id: 2, life: "work" },
    { id: 3 },
    { id: 4, life: "personal" },
  ];
  const sections = figureSections(rows);
  assert.deepEqual(sections.map((s) => s.title), ["Work", "Personal"]);
  assert.deepEqual(sections[0].figures.map((f) => f.id), [2, 3]);
  assert.deepEqual(sections[1].figures.map((f) => f.id), [1, 4]);
});

test("an empty section is left out, and an old figure counts as Work", () => {
  assert.deepEqual(figureSections([{ id: 1 }]).map((s) => s.title), ["Work"]);
  assert.equal(lifeOf({ life: null }), "work");
  assert.deepEqual(figureSections([]), []);
});

test("the move button names the other section", () => {
  assert.equal(moveLabel({ life: "work" }), "Move to Personal");
  assert.equal(moveLabel({ life: "personal" }), "Move to Work");
});
