// A held step's card: Skip is a real button beside Do it, and on a touch
// screen the card can be swiped left to skip, with a few seconds to undo.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { UNDO_MS, startsSwipe, swipeAxis, swipeOffset, swipeSkips } from "../src/lib/swipeSkip.ts";

const read = (path) => readFileSync(new URL(path, import.meta.url), "utf8");

test("a mostly-vertical drag is a scroll, a mostly-sideways one a swipe", () => {
  assert.equal(swipeAxis(3, 4), "none");
  assert.equal(swipeAxis(-30, 8), "x");
  assert.equal(swipeAxis(6, 40), "y");
});

test("the card follows a left drag and barely moves right", () => {
  assert.equal(swipeOffset(-120), -120);
  assert.equal(swipeOffset(400), 24);
});

test("far enough left, or a quick flick, skips; right never does", () => {
  assert.equal(swipeSkips(-140, 360, 600), true);
  assert.equal(swipeSkips(-60, 360, 600), false);
  assert.equal(swipeSkips(-70, 360, 80), true);
  assert.equal(swipeSkips(300, 360, 50), false);
  // A narrow card still needs 80 px.
  assert.equal(swipeSkips(-70, 150, 600), false);
});

test("a drag that starts in or inside a text box or link isn't a swipe", () => {
  // A stand-in element: its ancestors are the selectors it "matches".
  const el = (inside) => ({ closest: (sel) => (inside && sel.split(", ").some((s) => s.startsWith(inside)) ? {} : null) });
  assert.equal(startsSwipe(el("textarea")), false);
  assert.equal(startsSwipe(el("a")), false);
  assert.equal(startsSwipe(el("[contenteditable")), false);
  assert.equal(startsSwipe(el(null)), true);
  assert.equal(startsSwipe(null), false);
});

test("the skip waits behind Undo, ignores a mouse, and goes the card's own way", () => {
  assert.equal(UNDO_MS, 5000);
  const src = read("../src/components/briefing/SwipeToSkip.tsx");
  assert.match(src, /e\.pointerType === "mouse"/);
  assert.match(src, /setTimeout\(\(\) => sendSkip\(\), UNDO_MS\)/);
  assert.match(src, />\s*Undo\s*</);
  assert.match(src, /touchAction: "pan-y pinch-zoom"/);
  // Undo brings the card back as it was, and a page going away sends it.
  assert.match(src, /hidden=\{phase === "undo"\}/);
  assert.match(src, /"pagehide"/);
  // ...with keepalive, so the request outlives the page.
  assert.match(src, /sendSkip\(true\)/);
  assert.match(src, /skip\(\{ keepalive \}\)/);
  assert.match(read("../src/lib/api.ts"), /\/reject`, \{[\s\S]{0,200}keepalive: opts\.keepalive/);
  // Once the skip has gone out, Undo is gone too.
  assert.match(src, /\{!sending && \(/);
  for (const card of ["HeldActionCard", "LeadTrainingCard"]) {
    const c = read(`../src/components/briefing/${card}.tsx`);
    assert.match(c, /<SwipeToSkip/);
    assert.match(c, /onSkip=\{\(o\) => rejectDecision\(decisionId, "", o\)\}\s*onResolved=\{nextTime\.resolved\}/);
  }
});

test("Skip is a full button in the same row as the first option", () => {
  const src = read("../src/components/briefing/StepTalk.tsx");
  assert.match(src, /\{skipButton\("flex-1"\)\}\s*\{optionButton\(options\[0\], 0, "flex-\[2\]"\)\}/);
  assert.match(src, /buttonClass\("secondary", "md", `min-h-11 \$\{width\}`\)/);
});
