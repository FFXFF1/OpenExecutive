import assert from "node:assert/strict";
import test from "node:test";
import {
  addedLine,
  earlierLine,
  filterDocs,
  formatInterval,
  formatSize,
  isBehind,
  mergeDocs,
} from "../src/lib/companyDocs.ts";

const upload = (filename, secs, domain = "general") => ({
  filename,
  size_bytes: 2048,
  modified_at: secs,
  domain,
});
const synced = (id, name, synced_at, modified_at = null, indexed = true) => ({
  id,
  name,
  url: `https://docs.google.com/d/${id}`,
  synced_at,
  modified_at,
  indexed,
});

test("uploads, Drive files and Notion pages merge into one list, newest first", () => {
  const rows = mergeDocs(
    [upload("plan.pdf", Date.parse("2026-09-01T00:00:00Z") / 1000)],
    [synced("d1", "Budget", "2026-09-30T10:00:00Z", "2026-09-29T00:00:00Z")],
    [synced("n1", "OKRs", "2026-09-15T00:00:00Z")],
  );
  assert.deepEqual(
    rows.map((r) => [r.source, r.name]),
    [
      ["drive", "Budget"],
      ["notion", "OKRs"],
      ["upload", "plan.pdf"],
    ],
  );
  assert.equal(rows[0].editedAt, "2026-09-29T00:00:00Z");
  assert.equal(rows[2].sizeBytes, 2048);
});

test("the catch-all domain is not shown as a tag; a real one is", () => {
  const rows = mergeDocs([upload("a.md", 1), upload("b.md", 2, "finance")], [], []);
  assert.deepEqual(
    rows.map((r) => [r.name, r.domain]),
    [
      ["b.md", "finance"],
      ["a.md", null],
    ],
  );
});

test("rows without dates sort by name and unreadable files stay listed", () => {
  const rows = mergeDocs([], [synced("d2", "Zeta", null, null, false), synced("d1", "Alpha", null)], []);
  assert.deepEqual(rows.map((r) => r.name), ["Alpha", "Zeta"]);
  assert.equal(rows[1].indexed, false);
});

test("an unreadable synced file carries the sync's reason; a readable one never does", () => {
  const rows = mergeDocs(
    [],
    [
      { ...synced("d1", "Scan", null, null, false), unreadable_reason: "OCR is turned off" },
      { ...synced("d2", "Notes", null), unreadable_reason: "stale" },
    ],
    [synced("n1", "Page", null, null, false)],
  );
  const by = Object.fromEntries(rows.map((r) => [r.name, r.unreadableReason]));
  assert.deepEqual(by, { Scan: "OCR is turned off", Notes: null, Page: null });
});

test("filter by source and by name", () => {
  const rows = mergeDocs([upload("Board deck.pdf", 1)], [synced("d1", "Budget", null)], []);
  assert.deepEqual(filterDocs(rows, "drive", "").map((r) => r.name), ["Budget"]);
  assert.deepEqual(filterDocs(rows, "all", "board").map((r) => r.name), ["Board deck.pdf"]);
});

test("sizes and intervals read naturally", () => {
  assert.equal(formatSize(512), "512 B");
  assert.equal(formatSize(2048), "2.0 KB");
  assert.equal(formatSize(3 * 1024 * 1024), "3.0 MB");
  assert.equal(formatInterval(60), "every hour");
  assert.equal(formatInterval(120), "every 2 hours");
  assert.equal(formatInterval(15), "every 15 min");
  assert.equal(formatInterval(1440), "once a day");
  assert.equal(formatInterval(10080), "once a week");
});

test("a source is behind only once it has missed two intervals", () => {
  const now = new Date("2026-12-01T16:00:00Z");
  const src = (last_run, extra = {}) => ({
    syncing: false, last_error: null, interval_minutes: 60, last_run, ...extra,
  });
  assert.equal(isBehind(src("2026-12-01T01:00:00Z"), now), true);
  assert.equal(isBehind(src("2026-12-01T14:00:00Z"), now), false);
  assert.equal(isBehind(src("2026-12-01T13:30:00Z"), now), true);
  // Two intervals plus the 15-minute grace is still on time; a minute past is not.
  assert.equal(isBehind(src("2026-12-01T13:45:00Z"), now), false);
  assert.equal(isBehind(src("2026-12-01T13:44:00Z"), now), true);
  // Daily: 15 hours is on schedule.
  assert.equal(isBehind(src("2026-12-01T01:00:00Z", { interval_minutes: 1440 }), now), false);
  // Syncing, failing or never synced: the line already says so.
  assert.equal(isBehind(src("2026-12-01T01:00:00Z", { syncing: true }), now), false);
  assert.equal(isBehind(src("2026-12-01T01:00:00Z", { last_error: "x" }), now), false);
  assert.equal(isBehind(src(null), now), false);
});

test("drops count only on the panel's own DOM, not a side panel portal", async () => {
  const { dropLandsOnPanel, dragLeavesPanel } = await import("../src/lib/companyDocs.ts");
  const child = { id: "row" };
  const portal = { id: "viewer" };
  const panel = { contains: (n) => n === child };
  assert.equal(dropLandsOnPanel(panel, child), true);
  assert.equal(dropLandsOnPanel(panel, portal), false);
  assert.equal(dropLandsOnPanel(panel, null), false);
  // Crossing into a child keeps the highlight; leaving the panel clears it.
  assert.equal(dragLeavesPanel(panel, child), false);
  assert.equal(dragLeavesPanel(panel, portal), true);
  assert.equal(dragLeavesPanel(panel, null), true);
});

test("one upload batch at a time", async () => {
  const { acceptsDrop } = await import("../src/lib/companyDocs.ts");
  assert.equal(acceptsDrop(false, 2), true);
  assert.equal(acceptsDrop(true, 2), false);
  assert.equal(acceptsDrop(false, 0), false);
});

test("the big drop box shows only with no documents and no upload running", async () => {
  const { showEmptyDropBox } = await import("../src/lib/companyDocs.ts");
  assert.equal(showEmptyDropBox({ loaded: true, count: 0, uploading: false }), true);
  assert.equal(showEmptyDropBox({ loaded: true, count: 0, uploading: true }), false);
  assert.equal(showEmptyDropBox({ loaded: true, count: 3, uploading: false }), false);
  assert.equal(showEmptyDropBox({ loaded: false, count: 0, uploading: false }), false);
  assert.equal(showEmptyDropBox({ loaded: true, count: 0, uploading: false, canAdd: false }), false);
});

test("an upload says who added it; a synced file never does", () => {
  const rows = mergeDocs(
    [{ ...upload("plan.md", 1), added_by: "Dana Reyes" }, upload("old.md", 2)],
    [synced("d1", "Budget", null)],
    [],
  );
  const by = Object.fromEntries(rows.map((r) => [r.name, r.addedBy]));
  assert.deepEqual(by, { "plan.md": "Dana Reyes", "old.md": null, Budget: null });
});

test("the added line names the person when one is on record", () => {
  const day = new Date("2026-12-02T15:00:00Z").toLocaleDateString();
  assert.equal(addedLine("2026-12-02T15:00:00Z", "Dana Reyes"), `Added by Dana Reyes on ${day}`);
  assert.equal(addedLine("2026-12-02T15:00:00Z", null), `Added ${day}`);
  assert.equal(addedLine(null, "Dana Reyes"), "Added by Dana Reyes");
  assert.equal(addedLine(null, null), null);
});

test("an earlier copy says whether it was replaced or removed, and by whom", () => {
  const day = new Date("2026-12-02T15:00:00Z").toLocaleDateString();
  assert.equal(
    earlierLine({ how: "replaced", by: "Sam Ortiz", at: "2026-12-02T15:00:00Z" }),
    `Replaced by Sam Ortiz on ${day}`,
  );
  assert.equal(earlierLine({ how: "removed", by: null, at: null }), "Removed");
});
