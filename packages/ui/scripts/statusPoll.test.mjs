// When an open page asks for the Executive's status (lib/statusPoll.ts).
import assert from "node:assert/strict";
import test from "node:test";

import {
  CLOCK_RESET_MS,
  isAtLeastAsNew,
  lastAskedOrAnswered,
  readSharedStatus,
  shareStatus,
  shouldAskStatus,
  STATUS_POLL_MS,
  STATUS_RETURN_MS,
  STATUS_TICK_MS,
  statusChannelName,
} from "../src/lib/statusPoll.ts";

test("a hidden page never asks, however old its answer", () => {
  assert.equal(shouldAskStatus(true, 1_000_000, 0), false);
  assert.equal(shouldAskStatus(true, 1_000_000, 0, STATUS_RETURN_MS), false);
});

test("a visible page asks once its newest answer is an interval old", () => {
  const now = 1_000_000;
  assert.equal(shouldAskStatus(false, now, now - STATUS_POLL_MS + 1), false);
  assert.equal(shouldAskStatus(false, now, now - STATUS_POLL_MS), true);
  // A page that has no answer yet asks.
  assert.equal(shouldAskStatus(false, now, 0), true);
});

test("an answer another tab shared counts, so one browser asks about once an interval", () => {
  // Three visible tabs tick every STATUS_TICK_MS at different moments; each
  // answer is shared with all of them at once.
  let lastAnswerAt = 0;
  let asks = 0;
  const offsets = [0, 1_700, 3_300];
  const end = 10 * 60_000;
  for (let t = 0; t <= end; t += 100) {
    for (const off of offsets) {
      if ((t - off) % STATUS_TICK_MS !== 0 || t < off) continue;
      if (shouldAskStatus(false, t, lastAnswerAt)) {
        asks += 1;
        lastAnswerAt = t;
      }
    }
  }
  // Ten minutes at one ask per 30 seconds is 20; three unshared tabs would be 60.
  assert.ok(asks >= 18 && asks <= 21, `asked ${asks} times`);
});

test("coming back into view asks unless an answer just arrived", () => {
  const now = 1_000_000;
  assert.equal(shouldAskStatus(false, now, now - 10_000, STATUS_RETURN_MS), true);
  assert.equal(shouldAskStatus(false, now, now - 500, STATUS_RETURN_MS), false);
});

test("tabs share answers only with the same person", () => {
  assert.equal(statusChannelName("Ann@Example.com"), statusChannelName(" ann@example.com "));
  assert.notEqual(statusChannelName("ann@example.com"), statusChannelName("bob@example.com"));
  assert.equal(statusChannelName(""), null);
  assert.equal(statusChannelName(null), null);
  assert.equal(statusChannelName(undefined), null);
});

test("only a status-shaped message is taken as a shared answer", () => {
  const status = { paused: false, paused_at: null, paused_by: null, reason: null, held_actions: 0, can_resume: true };
  assert.deepEqual(readSharedStatus(shareStatus(status, 1234)), { status, asOf: 1234 });
  assert.equal(readSharedStatus(null), null);
  assert.equal(readSharedStatus("hi"), null);
  assert.equal(readSharedStatus({}), null);
  assert.equal(readSharedStatus({ status: { paused: "no" }, asOf: 1 }), null);
  // Without when it was read, an answer can't be ordered, so it isn't taken.
  assert.equal(readSharedStatus({ status }), null);
  assert.equal(readSharedStatus({ status, asOf: "1" }), null);
  assert.equal(readSharedStatus({ status, asOf: Number.NaN }), null);
});

test("a read sent before a pause finished never shows over the pause", () => {
  // Tab A sends a read at 1000 (still running); tab B's pause lands at 1500.
  const readSentAt = 1000;
  const pauseFinishedAt = 1500;
  assert.equal(isAtLeastAsNew(readSentAt, pauseFinishedAt), false);
  // A read sent after the pause landed is newer and replaces it.
  assert.equal(isAtLeastAsNew(1600, pauseFinishedAt), true);
  assert.equal(isAtLeastAsNew(pauseFinishedAt, pauseFinishedAt), true);
});

test("a failed ask waits a full interval before the next one", () => {
  // The API is down for two minutes: every ask fails, so no answer arrives.
  const lastAnswerAt = 0;
  let lastAskAt = 0;
  let asks = 0;
  for (let t = 60_000; t <= 180_000; t += STATUS_TICK_MS) {
    if (shouldAskStatus(false, t, lastAskedOrAnswered(lastAnswerAt, lastAskAt))) {
      asks += 1;
      lastAskAt = t;
    }
  }
  // Two minutes at one ask per 30 seconds, not one every 5-second tick.
  assert.equal(asks, 5);
});

test("a clock set back five minutes or more never freezes a tab", () => {
  // The last answer is stamped ten minutes ahead of now.
  const now = 1_000_000;
  assert.equal(shouldAskStatus(false, now, now + 600_000), true);
  assert.equal(shouldAskStatus(true, now, now + 600_000), false);
  // An answer stamped an interval or more before the shown one is a reset, not a race.
  assert.equal(isAtLeastAsNew(now, now + 600_000), true);
  assert.equal(isAtLeastAsNew(now, now + CLOCK_RESET_MS), true);
  // A read that was slow (a minute, on a busy server) is still a race.
  assert.equal(isAtLeastAsNew(now, now + 500), false);
  assert.equal(isAtLeastAsNew(now, now + 60_000), false);
});
