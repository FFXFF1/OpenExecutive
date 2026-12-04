import { test } from "node:test";
import assert from "node:assert/strict";

import { changeLine, linesOf, shortWhen, skillBadge, skillUseLine } from "../src/lib/skillLines.ts";

const at = (y, m, d, h = 9) => new Date(y, m, d, h).toISOString();
const NOW = new Date(2026, 11, 4, 12);

test("shortWhen reads today, yesterday, a weekday, then a date", () => {
  assert.equal(shortWhen(at(2026, 11, 4), NOW), "today");
  assert.equal(shortWhen(at(2026, 11, 3), NOW), "yesterday");
  assert.equal(shortWhen(at(2026, 11, 1), NOW), "Tue");
  assert.equal(shortWhen(at(2026, 9, 3), NOW), "Oct 3");
});

test("skillUseLine counts uses or says when it was learned", () => {
  assert.equal(skillUseLine({ uses: 3, last_used_at: at(2026, 11, 1), created_at: at(2026, 9, 1) }, NOW), "Used 3 times · last Tue");
  assert.equal(skillUseLine({ uses: 1, last_used_at: at(2026, 11, 4), created_at: at(2026, 9, 1) }, NOW), "Used once · last today");
  assert.equal(skillUseLine({ uses: 0, last_used_at: null, created_at: at(2026, 11, 3) }, NOW), "Learned yesterday");
});

test("skillBadge marks new and long-unused skills", () => {
  const base = { uses: 0, last_used_at: null, created_at: at(2026, 11, 3), updated_at: at(2026, 11, 3) };
  assert.equal(skillBadge(base, NOW), "New");
  assert.equal(skillBadge({ ...base, uses: 2, last_used_at: at(2026, 11, 3) }, NOW), null);
  assert.equal(skillBadge({ ...base, created_at: at(2026, 8, 1), updated_at: at(2026, 8, 1), uses: 1, last_used_at: at(2026, 8, 2) }, NOW), "Not used lately");
});

test("linesOf keeps one item per non-empty line", () => {
  assert.deepEqual(linesOf("  Open the site \n\nPay it\n"), ["Open the site", "Pay it"]);
});

test("changeLine says whose change it was", () => {
  assert.equal(changeLine({ by: "person", note: "" }), "You edited it.");
  assert.equal(changeLine({ by: "executive", note: "The pay button moved." }), "The pay button moved.");
});
