import assert from "node:assert/strict";
import test from "node:test";
import {
  MAX_BYTES_PER_FILE,
  MAX_FILES_PER_TURN,
  dragHasFiles,
  filesFromTransfer,
  isAcceptedFile,
  mergePickedFiles,
} from "../src/lib/file-attachments.ts";

test("rejects oversized files with an actionable message", () => {
  const oversized = { name: "quarterly-report.pdf", size: MAX_BYTES_PER_FILE + 1 };

  const result = mergePickedFiles([], [oversized]);

  assert.deepEqual(result.files, []);
  assert.deepEqual(result.rejected, ["quarterly-report.pdf is too large (max 20 MB)"]);
});

test("keeps valid files while rejecting oversized files from the same pick", () => {
  const valid = { name: "notes.txt", size: 100 };
  const oversized = { name: "archive.zip", size: MAX_BYTES_PER_FILE + 1 };

  const result = mergePickedFiles([], [valid, oversized]);

  assert.deepEqual(result.files, [valid]);
  assert.deepEqual(result.rejected, ["archive.zip is too large (max 20 MB)"]);
});

test("preserves the existing file-count cap and de-duplicates files", () => {
  const current = Array.from({ length: MAX_FILES_PER_TURN }, (_, i) => ({
    name: `file-${i}.txt`,
    size: i + 1,
  }));

  const result = mergePickedFiles(current, [current[0], { name: "extra.txt", size: 10 }]);

  assert.deepEqual(result.files, current);
  assert.deepEqual(result.rejected, []);
});

test("a dropped screenshot is taken; a file the picker wouldn't take is named", () => {
  const shot = { name: "Screenshot 2026-11-30 at 9.41.png", size: 2048, type: "image/png" };
  const zip = { name: "archive.zip", size: 10, type: "application/zip" };

  const result = filesFromTransfer([shot, zip], ["Files"]);

  assert.deepEqual(result.files, [shot]);
  assert.deepEqual(result.rejected, ["archive.zip isn't a kind of file I can read."]);
});

test("a pasted picture is attached, but a paste that carries text stays text", () => {
  const image = { name: "image.png", size: 900, type: "image/png" };

  assert.deepEqual(filesFromTransfer([image], ["Files"], { paste: true }).files, [image]);
  assert.deepEqual(
    filesFromTransfer([image], ["text/plain", "text/html", "Files"], { paste: true }).files,
    [],
  );
});

test("documents are matched by their extension, images by their type", () => {
  assert.equal(isAcceptedFile({ name: "Q3 Plan.PDF", size: 1, type: "" }), true);
  assert.equal(isAcceptedFile({ name: "photo.heic", size: 1, type: "image/heic" }), false);
  assert.equal(isAcceptedFile({ name: "photo", size: 1, type: "image/jpeg" }), true);
});

test("only a drag that carries files counts", () => {
  assert.equal(dragHasFiles(["Files"]), true);
  assert.equal(dragHasFiles(["text/plain", "text/uri-list"]), false);
  assert.equal(dragHasFiles(undefined), false);
});

test("counts files cut at the cap, but not a file already added", () => {
  const current = ["a", "b", "c", "d"].map((n) => ({ name: `${n}.png`, size: 1 }));
  const again = { name: "a.png", size: 1 };
  const e = { name: "e.png", size: 1 };
  const f = { name: "f.png", size: 1 };

  assert.equal(mergePickedFiles(current, [again, e]).capped, 0);
  assert.equal(mergePickedFiles(current, [again, e, f]).capped, 1);
});
