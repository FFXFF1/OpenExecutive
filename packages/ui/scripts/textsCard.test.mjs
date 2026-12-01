// Delegate → As you → Texts (components/delegate/TextsCard.tsx): how it
// keeps up while the person pairs Google Messages in another tab.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const card = readFileSync(new URL("../src/components/delegate/TextsCard.tsx", import.meta.url), "utf8");

test("texts card: looks more often only while waiting on the phone, with the extension on", () => {
  assert.ok(card.includes("waiting.current = Boolean(state?.enabled && !state.paired && browser?.connected);"));
  assert.ok(card.includes("waiting.current ? PAIRING_RECHECK_MS : RECHECK_MS"));
  assert.ok(card.includes("{state.enabled && extension && ("));
});

test("texts card: an older answer never lands after a newer one", () => {
  assert.ok(card.includes("const look = ++asked.current;"));
  assert.ok(card.includes("if (look < textsSeen.current) return;"));
  // A save counts as the newest answer too, so a look sent before the click never undoes it.
  const toggle = card.slice(card.indexOf("const toggle"), card.indexOf("const extension"));
  assert.ok(toggle.indexOf("const save = ++asked.current;") < toggle.indexOf("await updateTexts(next)"));
  assert.ok(toggle.includes("if (save >= textsSeen.current)"));
  // And no look starts while the save is out, so none can read the row from before it.
  assert.ok(toggle.indexOf("saving.current = true;") < toggle.indexOf("await updateTexts(next)"));
  assert.ok(card.indexOf("if (saving.current) return;") < card.indexOf("const look = ++asked.current;"));
  assert.ok(card.includes("if (look < browserSeen) return;"));
});

test("texts card: a hidden tab waits, and coming back looks at once", () => {
  assert.ok(card.includes('if (document.visibilityState === "visible") load();'));
  assert.ok(card.includes('document.addEventListener("visibilitychange", back);'));
  assert.ok(card.includes('document.removeEventListener("visibilitychange", back);'));
});

test("texts card: its own job on the Delegate page, only where Texts is available", () => {
  const page = readFileSync(new URL("../src/app/delegate/page.tsx", import.meta.url), "utf8");
  assert.ok(/<div hidden=\{view !== TEXTS_ANCHOR\}>[\s\S]*?<TextsCard \/>/.test(page));
  // No card at all while texts are off here.
  assert.ok(page.includes("{texts?.available && ("));
  // Your email no longer holds it.
  assert.ok(page.includes("texts={null}"));
});

test("texts page: walks through setup there until Texts is ready", () => {
  const page = readFileSync(new URL("../src/app/texts/page.tsx", import.meta.url), "utf8");
  // One setup card, kept mounted as Texts turns on, shown wherever Texts is available.
  assert.equal(page.split("<TextsCard setupOnly />").length - 1, 1);
  assert.ok(page.includes("{available ? <TextsCard setupOnly /> : null}"));
  // A failed load shows its error without hiding the walkthrough.
  const setup = page.indexOf("<TextsCard setupOnly />");
  assert.ok(setup > 0 && setup < page.indexOf("error && !data?.enabled ? ("));
  // A failed look at Texts isn't "off".
  assert.ok(page.includes("if (!ctrl.signal.aborted) setAvailable(true);"));
  // In setup-only mode the card goes once Texts is on and paired, whether or not Chrome is open now.
  assert.ok(card.includes("if (setupOnly && state.enabled && state.paired) return null;"));
});

test("texts in the menu: shown whenever available, so setup can be found", () => {
  const sidebar = readFileSync(new URL("../src/components/shell/AppSidebar.tsx", import.meta.url), "utf8");
  assert.ok(sidebar.includes(".then((t) => setOn(Boolean(t?.available)))"));
  assert.ok(!sidebar.includes("t?.available && t.enabled"));
});
