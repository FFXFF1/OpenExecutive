// Open Executive browser extension: the background.
//
// Takes a step from a connected Open Executive tab's relay (content.js),
// does it in the tab the person is looking at (or opens and switches tabs
// itself), and answers with what happened. A look also sends a screenshot
// of what is on screen, and a click can land on a point of it. On an Open Executive tab it only
// looks, scrolls, points things out and opens its pages (the person presses
// its buttons); never acts on the browser's own pages or the extension
// stores.

importScripts("site-rules.js", "shared.js", "psl.js");
const OE = globalThis.OE;

// The popup's sites and any set by the browser's administrator (``OE.connectedOrigins``).
const connectedOrigins = () => OE.connectedOrigins();

// The tab the person is looking at: the active tab of the browser window
// they used last (a popup window is not a browser window). A saved
// workflow's step (`window: "own"`) works in the extension's own window
// instead, so it never takes over their screen.
async function targetTab(own = false, side = false, chat = "") {
  const picked = await pickedTab(own ? "own" : side ? "side" : "", chat);
  if (picked) return picked;
  if (own) return await ownTab();
  if (side) {
    const tab = await sideTab();
    if (tab) return tab;
  }
  const win = await personWindow();
  return win?.tabs?.find((t) => t.active) || null;
}

// ---- Tabs in any window ----
//
// The tabs the Executive opened (this browser session) are marked when it
// lists the tabs, so it finds its own pages again after the person moved to
// another window. A tab picked with switch_tab in another window than the
// one its steps work in (its own, or the one beside the chat) is where the
// next steps of that same chat go, until it opens a page or the tab closes:
// never a workflow's or another chat's steps.

const OPENED_MAX = 200;

async function noteOpened(tabId) {
  if (typeof tabId !== "number") return;
  const { openedTabs } = await chrome.storage.session.get("openedTabs");
  const ids = (Array.isArray(openedTabs) ? openedTabs : []).filter((id) => id !== tabId);
  ids.push(tabId);
  await chrome.storage.session.set({ openedTabs: ids.slice(-OPENED_MAX) });
}

async function openedTabIds() {
  const { openedTabs } = await chrome.storage.session.get("openedTabs");
  return new Set(Array.isArray(openedTabs) ? openedTabs : []);
}

// ---- Tidying up the tabs it opened ----
//
// Each tab a step opens (a new tab or window, never one of the person's own
// it went to) is kept under the workflow run (`run`) or the chat (`chat`)
// that opened it. A workflow run's tabs close when the server says the run
// ended (`close_run`); a chat's, once it has asked for nothing for a while.
// Chrome drops a tab group by itself once its last tab closes. A tab that
// waits on a card (its step held for an OK) is kept longer, so the OK still
// finds its page.

const TIDY_KEYS_MAX = 50;
const CHAT_IDLE_MS = 60 * 60 * 1000;
// As long as a sign-off waits by default (``wait_for_human``, 48 hours).
const WAITING_IDLE_MS = 48 * 60 * 60 * 1000;

// The key a step's tabs are kept under, or "" for none.
function tidyKey(args) {
  if (typeof args.run === "string" && args.run) return `run:${args.run.slice(0, 100)}`;
  if (typeof args.chat === "string" && args.chat) return `chat:${args.chat.slice(0, 100)}`;
  return "";
}

async function tidyAll() {
  const { tidyTabs } = await chrome.storage.session.get("tidyTabs");
  return tidyTabs && typeof tidyTabs === "object" ? tidyTabs : {};
}

async function saveTidy(all) {
  const kept = Object.fromEntries(Object.entries(all).slice(-TIDY_KEYS_MAX));
  await chrome.storage.session.set({ tidyTabs: kept });
}

// One change to the kept tabs at a time (steps, the alarm and a close can
// overlap), so none undoes another's.
let tidyQueue = Promise.resolve();
function tidyLocked(fn) {
  const run = tidyQueue.then(fn, fn);
  tidyQueue = run.catch(() => undefined);
  return run;
}

function addStep(all, key, tabId, waits) {
  const entry = all[key] || { tabs: [], last: 0, waits: false };
  delete all[key];
  entry.last = Date.now();
  if (waits) entry.waits = true;
  if (typeof tabId === "number" && !entry.tabs.includes(tabId)) entry.tabs = [...entry.tabs, tabId].slice(-OPENED_MAX);
  all[key] = entry;
}

// A step came for `key`: it is still in use (and, with `tabId`, opened that tab).
async function noteStep(key, tabId = null, waits = false) {
  if (!key) return;
  await tidyLocked(async () => {
    const all = await tidyAll();
    addStep(all, key, tabId, waits);
    await saveTidy(all);
  });
}

// A step went to a page in a tab it opened for another run or chat (the
// window it works in is shared): kept under this one too, so it stays open
// until both are done. Never one of the person's own tabs.
async function shareTab(key, tabId) {
  if (!key || typeof tabId !== "number") return;
  await tidyLocked(async () => {
    const all = await tidyAll();
    if (!Object.values(all).some((e) => (e.tabs || []).includes(tabId))) return;
    addStep(all, key, tabId, false);
    await saveTidy(all);
  });
}

// Close the tabs kept under `key`, and forget it. Never a tab the person is
// looking at (active in the window they are in), one handed over to them,
// the pinned Open Executive tab, Google Messages or an Open Executive page.
async function closeTabsOf(key) {
  const { entry, all } = await tidyLocked(async () => {
    const now = await tidyAll();
    const was = now[key];
    if (was) {
      delete now[key];
      await saveTidy(now);
    }
    return { entry: was, all: now };
  });
  if (!entry) return 0;
  const origins = await connectedOrigins();
  const handed = await handovers();
  const ownId = await ownWindowId();
  // Still kept by another run or chat (a page it went back to): left open.
  const others = new Set(Object.values(all).flatMap((e) => e.tabs || []));
  const gone = [];
  for (const id of entry.tabs || []) {
    if (others.has(id) || handed[id]) continue;
    const tab = await chrome.tabs.get(id).catch(() => null);
    if (!tab || tab.pinned || onMessages(tab.url) || OE.onConnected(tab.url, origins)) continue;
    // Taken out of its Open Executive group: theirs now.
    if (chrome.tabGroups && tab.groupId === -1) continue;
    if (tab.active && tab.windowId !== ownId) {
      const win = await chrome.windows.get(tab.windowId).catch(() => null);
      if (win && win.focused && win.state !== "minimized") continue;
    }
    gone.push(tab);
  }
  if (!gone.length) return 0;
  // Emptying its own window closes it: that's tidying, not the person closing it.
  if (ownId !== null && gone.some((t) => t.windowId === ownId)) {
    const left = (await chrome.tabs.query({ windowId: ownId })).filter((t) => !gone.some((g) => g.id === t.id));
    if (!left.length) await chrome.storage.session.set({ ownTidied: ownId });
  }
  await chrome.tabs.remove(gone.map((t) => t.id)).catch(async () => {
    for (const t of gone) await chrome.tabs.remove(t.id).catch(() => undefined);
  });
  // Still there (a step opened another tab in it meanwhile): a later close is the person's.
  // (A window that lost its last tab may still answer while Chrome closes it: only one with tabs left counts.)
  if (ownId !== null && (await chrome.tabs.query({ windowId: ownId }).catch(() => [])).length > 0) {
    const { ownTidied } = await chrome.storage.session.get("ownTidied");
    if (ownTidied === ownId) await chrome.storage.session.set({ ownTidied: null });
  }
  return gone.length;
}

// A chat's tabs once it has been quiet an hour; anything kept for a step
// waiting on a card (or a run the server never said ended) after two days.
async function tidyIdle(now = Date.now()) {
  const all = await tidyAll();
  for (const [key, entry] of Object.entries(all)) {
    const idle = key.startsWith("chat:") && !entry.waits ? CHAT_IDLE_MS : WAITING_IDLE_MS;
    if (now - (entry.last || 0) >= idle) await closeTabsOf(key);
  }
}

// Run from the one-minute keep-connected alarm (``KEEP_ALARM``): an alarm of
// its own, created again each time the worker starts, would keep moving out.

// One pick per chat (the last few chats), so one chat's pick or page never
// ends another's.
const PICKS_MAX = 20;

async function picks() {
  const { pickedTabs } = await chrome.storage.session.get("pickedTabs");
  return pickedTabs && typeof pickedTabs === "object" ? pickedTabs : {};
}

async function pickedTab(mode, chat) {
  if (!chat) return null;
  const all = await picks();
  const picked = all[chat];
  if (!picked || typeof picked.id !== "number" || picked.window !== mode) return null;
  const tab = await chrome.tabs.get(picked.id).catch(() => null);
  if (!tab) await pick(null, mode, chat);
  return tab;
}

async function pick(tab, mode, chat) {
  if (!chat) return;
  const all = await picks();
  delete all[chat];
  if (tab) all[chat] = { id: tab.id, window: mode };
  const kept = Object.fromEntries(Object.entries(all).slice(-PICKS_MAX));
  await chrome.storage.session.set({ pickedTabs: kept });
}

// The tabs open in every browser window: the person's, the one beside the
// chat and its own (never the Open Executive tab pinned there or Google
// Messages kept for texts). Each says which window it is in, whether the
// Executive opened it, and which one its next step works on.
async function everyTab(working, origins) {
  const ownId = await ownWindowId();
  const sideId = await sideWindowId();
  const opened = await openedTabIds();
  const wins = await chrome.windows.getAll({ populate: true, windowTypes: ["normal"] });
  // The window it works in first, then the one they used last.
  const rank = (w) => (working && w.id === working.windowId ? 0 : w.focused ? 1 : 2);
  wins.sort((a, b) => rank(a) - rank(b));
  const tabs = [];
  for (const win of wins) {
    const where = win.id === ownId ? "its own" : win.id === sideId ? "beside the chat" : "yours";
    for (const t of win.tabs || []) {
      if (win.id === ownId && (t.pinned || onMessages(t.url) || OE.onConnected(t.url, origins))) continue;
      tabs.push({
        id: t.id,
        title: OE.squeeze(t.title, 100),
        url: OE.squeeze(t.url, 200),
        active: t.active,
        window: where,
        working: !!working && t.id === working.id,
        opened_by_executive: opened.has(t.id),
        open_executive: OE.onConnected(t.url, origins),
      });
    }
  }
  return tabs.slice(0, TABS_MAX);
}

const TABS_MAX = 80;

// The browser window the person is working in: the one they used last, but
// never the extension's own (kept minimized for workflows).
async function personWindow() {
  const ownId = await ownWindowId();
  const sideId = await sideWindowId();
  const last = await chrome.windows.getLastFocused({ populate: true, windowTypes: ["normal"] }).catch(() => null);
  if (last && last.id !== ownId && last.id !== sideId) return last;
  const all = await chrome.windows.getAll({ populate: true, windowTypes: ["normal"] });
  const theirs = all.filter((w) => w.id !== ownId && w.id !== sideId);
  return theirs.find((w) => w.focused) || theirs.find((w) => w.state !== "minimized") || theirs[0] || null;
}

// A page opened in a new window, only when the person asked for one.
async function newWindowTab(url) {
  const win = await chrome.windows.create({ url, focused: true, type: "normal" });
  return win.tabs[0].id;
}

// ---- Its own window ----
//
// Workflow steps run in one "Open Executive" window the extension keeps,
// minimized, beside the person's own. While Chrome is open it also keeps an
// Open Executive tab pinned there (unless they turned that off or closed the
// window), so a workflow can reach the browser without them opening one.
// Google Messages, kept for texts, sits there in the "Open Executive" group
// and, like the pinned tab, is never a page a step works on.

async function ownWindowId() {
  const { ownWindowId: id } = await chrome.storage.session.get("ownWindowId");
  if (typeof id !== "number") return null;
  const win = await chrome.windows.get(id).catch(() => null);
  return win ? id : null;
}

async function makeOwnWindow(url) {
  const win = await chrome.windows.create({ url, focused: false, state: "minimized", type: "normal" });
  await chrome.storage.session.set({ ownWindowId: win.id, ownClosed: false });
  return win;
}

// The page a workflow step works on: the active tab of its own window, or
// its last one, never the Open Executive tab kept there.
async function ownTab() {
  const id = await ownWindowId();
  if (id === null) return null;
  const origins = await connectedOrigins();
  // Google Messages (kept there for texts, in the group) is never a page to work on.
  const work = (await chrome.tabs.query({ windowId: id })).filter((t) => !t.pinned && !onMessages(t.url) && !OE.onConnected(t.url, origins));
  // While a text's press shows Messages there (so no work tab is active),
  // the page that was showing is still the one a step works on. A tab the
  // workflow itself made active since wins.
  const before = pressShowing && pressShowing.windowId === id ? work.find((t) => t.id === pressShowing.tabId) : null;
  return work.find((t) => t.active) || before || work[work.length - 1] || null;
}

// ---- Its window beside the chat ----
//
// A step from a chat (`window: "side"`) works in a window beside the
// person's, so the chat stays in view while it works: the first page it
// opens makes their window the left half of where it was and opens on the
// right half, in the Open Executive group. Later pages open there too. When
// they close it, their window goes back to how it was.

async function sideWindowId() {
  const { sideWindowId: id, sideRestore: was } = await chrome.storage.session.get(["sideWindowId", "sideRestore"]);
  if (typeof id !== "number") return null;
  const win = await chrome.windows.get(id).catch(() => null);
  if (win) return id;
  // Closed without our hearing of it: put their window back now, so the
  // next side window never takes the half size as theirs.
  await chrome.storage.session.set({ sideWindowId: null, sideRestore: null });
  await restoreTheirs(was);
  return null;
}

async function sideTab() {
  const id = await sideWindowId();
  if (id === null) return null;
  const tabs = await chrome.tabs.query({ windowId: id });
  return tabs.find((t) => t.active) || null;
}

// Two pages asked for at once must not both halve their window: opening a
// page there goes one at a time.
let sideQueue = Promise.resolve();
function oneAtATime(fn) {
  const run = sideQueue.then(fn, fn);
  sideQueue = run.catch(() => undefined);
  return run;
}

async function makeSideWindow(url) {
  const theirs = await personWindow();
  if (!theirs) {
    const win = await chrome.windows.create({ url, focused: true, type: "normal" });
    await chrome.storage.session.set({ sideWindowId: win.id, sideRestore: null });
    return win;
  }
  const was = {
    id: theirs.id,
    state: theirs.state,
    left: theirs.left,
    top: theirs.top,
    width: theirs.width,
    height: theirs.height,
  };
  if (theirs.state === "fullscreen" || theirs.state === "maximized" || theirs.state === "minimized") {
    await chrome.windows.update(theirs.id, { state: "normal" });
    // Leaving full screen animates on a Mac; sizing it before then is lost.
    if (theirs.state === "fullscreen") await new Promise((ok) => setTimeout(ok, 900));
  }
  // A minimized window's bounds are stale: size from where it came back to.
  const at = theirs.state === "minimized" ? (await chrome.windows.get(theirs.id).catch(() => null)) || was : was;
  const half = Math.floor(at.width / 2);
  await chrome.windows.update(theirs.id, { left: at.left, top: at.top, width: half, height: at.height });
  let win;
  try {
    win = await chrome.windows.create({
      url,
      type: "normal",
      focused: false,
      left: at.left + half,
      top: at.top,
      width: at.width - half,
      height: at.height,
    });
  } catch (err) {
    // No window beside theirs: put theirs back as it was.
    await restoreTheirs(was);
    throw err;
  }
  await chrome.storage.session.set({ sideWindowId: win.id, sideRestore: was });
  // Typing stays in their chat.
  await chrome.windows.update(theirs.id, { focused: true }).catch(() => undefined);
  return win;
}

chrome.windows.onRemoved.addListener((id) => {
  void chrome.storage.session.get(["sideWindowId", "sideRestore"]).then(async ({ sideWindowId: side, sideRestore: was }) => {
    if (side !== id) return;
    await chrome.storage.session.set({ sideWindowId: null, sideRestore: null });
    await restoreTheirs(was);
  });
});

async function restoreTheirs(was) {
  if (!was || typeof was.id !== "number") return;
  const theirs = await chrome.windows.get(was.id).catch(() => null);
  if (!theirs) return;
  await chrome.windows
    .update(was.id, { left: was.left, top: was.top, width: was.width, height: was.height })
    .catch(() => undefined);
  if (was.state === "maximized" || was.state === "fullscreen") {
    await chrome.windows.update(was.id, { state: was.state }).catch(() => undefined);
  }
}

async function keepConnected() {
  const { stayConnected } = await chrome.storage.local.get("stayConnected");
  if (stayConnected === false) return;
  const { ownClosed } = await chrome.storage.session.get("ownClosed");
  if (ownClosed === true) return;
  const origins = await connectedOrigins();
  if (!origins.length) return;
  const tabs = await chrome.tabs.query({});
  if (!tabs.length || tabs.some((t) => OE.onConnected(t.url, origins))) return;
  const url = `${origins[0]}/`;
  const id = await ownWindowId();
  if (id !== null) {
    await chrome.tabs.create({ windowId: id, url, pinned: true, active: false });
    return;
  }
  const win = await makeOwnWindow(url);
  const first = win.tabs && win.tabs[0];
  if (first) await chrome.tabs.update(first.id, { pinned: true });
}

// An update or a fresh install leaves the tabs already open without a live
// page script: an Open Executive tab's relay stops asking for steps (or never
// started), and keepConnected sees the tab and opens no other, so no step is
// ever taken. Give those tabs the page script again, in place, so nothing on
// the page (a message being typed, an answer coming in) is lost. Only a tab
// that can't take it, and isn't the one in front of the person, is reloaded.
chrome.runtime.onInstalled.addListener(({ reason }) => {
  if (reason !== "update" && reason !== "install") return;
  void (async () => {
    const origins = await connectedOrigins();
    if (!origins.length) return;
    for (const tab of await chrome.tabs.query({})) {
      if (typeof tab.id !== "number" || !OE.onConnected(tab.url, origins)) continue;
      try {
        await chrome.scripting.executeScript({ target: { tabId: tab.id }, files: ["site-rules.js", "shared.js", "content.js"] });
      } catch {
        if (!tab.active) await chrome.tabs.reload(tab.id).catch(() => undefined);
      }
    }
  })().catch(() => undefined);
});

const KEEP_ALARM = "oe-keep-connected";
chrome.alarms.create(KEEP_ALARM, { periodInMinutes: 1 });
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name !== KEEP_ALARM) return;
  void keepConnected().catch(() => undefined);
  void tidyIdle().catch(() => undefined);
});
chrome.runtime.onStartup.addListener(() => void keepConnected().catch(() => undefined));
chrome.storage.onChanged.addListener((changes, area) => {
  if ((area === "local" && (changes.origins || changes.stayConnected)) || (area === "managed" && changes.origins)) void keepConnected().catch(() => undefined);
});
// Closed by the person: not opened again until Chrome restarts, or they turn
// "Stay connected" back on.
chrome.windows.onRemoved.addListener((id) => {
  void chrome.storage.session.get(["ownWindowId", "ownTidied"]).then(({ ownWindowId: own, ownTidied: tidied }) => {
    // Closed by tidying up its last tab (``closeTabsOf``): opened again when needed.
    if (own === id) void chrome.storage.session.set({ ownWindowId: null, ownClosed: tidied !== id, ownTidied: null });
  });
});

// ---- Texts (Google Messages) ----
//
// While the person has Texts on in Open Executive (an Open Executive tab's
// relay says so, ``textsOn``), a Google Messages tab stays open: theirs if
// they have one, else one it keeps in its own window, in the "Open Executive"
// tab group so they can find it. texts.js on that
// page says what it shows, which goes on to Open Executive through an Open
// Executive tab, signed in as them; a text Open Executive asks to send is
// typed there.

const MESSAGES = "https://messages.google.com/web/conversations";
const onMessages = (url) => {
  try {
    const u = new URL(String(url || ""));
    return u.protocol === "https:" && u.hostname === "messages.google.com";
  } catch {
    return false;
  }
};

async function messagesTab() {
  const tabs = await chrome.tabs.query({ url: "https://messages.google.com/*" });
  const { textsTabId } = await chrome.storage.session.get("textsTabId");
  return tabs.find((t) => t.id === textsTabId) || tabs[0] || null;
}

async function keepTexts() {
  const { textsOn } = await chrome.storage.local.get("textsOn");
  const { textsTabId } = await chrome.storage.session.get("textsTabId");
  if (textsOn !== true) {
    // Off: forget what Google Messages showed, so on again is a first look.
    await chrome.storage.local.remove(["textsSeen", "textsSeen2"]);
    // Close the tab it opened, never one of theirs.
    if (typeof textsTabId === "number") {
      await chrome.tabs.remove(textsTabId).catch(() => undefined);
      await chrome.storage.session.set({ textsTabId: null });
    }
    return null;
  }
  const have = await messagesTab();
  const id = await ownWindowId();
  if (have) {
    // Its own tab (the one it opened, or the one in its own window, which an
    // update forgets) goes in the "Open Executive" group, so the person can
    // find it and tell what it is. Never one of theirs.
    if ((have.id === textsTabId || (id !== null && have.windowId === id)) && have.groupId === -1) {
      if (have.pinned) await chrome.tabs.update(have.id, { pinned: false }).catch(() => undefined);
      await intoGroup(have).catch(() => undefined);
      await chrome.storage.session.set({ textsTabId: have.id });
    }
    return have;
  }
  let tab;
  if (id !== null) {
    tab = await chrome.tabs.create({ windowId: id, url: MESSAGES, active: false });
  } else {
    // A window of its own only as keepConnected would open one: never once
    // the person closed it or turned staying connected off, and never into
    // a Chrome with no windows open.
    const { stayConnected } = await chrome.storage.local.get("stayConnected");
    const { ownClosed } = await chrome.storage.session.get("ownClosed");
    if (stayConnected === false || ownClosed === true || !(await chrome.tabs.query({})).length) return null;
    const win = await makeOwnWindow(MESSAGES);
    tab = win.tabs && win.tabs[0];
  }
  if (tab) await intoGroup(tab).catch(() => undefined);
  if (tab) await chrome.storage.session.set({ textsTabId: tab.id });
  return tab || null;
}

const TEXTS_ALARM = "oe-keep-texts";
chrome.alarms.create(TEXTS_ALARM, { periodInMinutes: 1 });
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === TEXTS_ALARM) void keepTexts().catch(() => undefined);
});
chrome.runtime.onStartup.addListener(() => void keepTexts().catch(() => undefined));
chrome.storage.onChanged.addListener((changes, area) => {
  if (area === "local" && changes.textsOn) void keepTexts().catch(() => undefined);
});

// What Google Messages shows, passed on through a connected Open Executive tab.
// Whether Texts is on, per connected site (``textsOnBy``), and overall
// (``textsOn``: on while any of them is on). Two sites, one on and one off,
// never turn it on and off in turn. One change at a time.
let textsStateQueue = Promise.resolve();
function setTextsOn(origin, on, origins) {
  const run = textsStateQueue.then(async () => {
    const { textsOnBy, textsOn } = await chrome.storage.local.get(["textsOnBy", "textsOn"]);
    const by = textsOnBy && typeof textsOnBy === "object" ? { ...textsOnBy } : {};
    by[origin] = on;
    for (const known of Object.keys(by)) {
      if (!origins.includes(known)) delete by[known];
    }
    const any = Object.values(by).some((v) => v === true);
    await chrome.storage.local.set(any === textsOn ? { textsOnBy: by } : { textsOnBy: by, textsOn: any });
  });
  textsStateQueue = run.catch(() => undefined);
  return run;
}

async function passOnTexts(body) {
  // Only to sites where Texts is on, and to each of them: one tab per site.
  const origins = await connectedOrigins();
  const { textsOnBy } = await chrome.storage.local.get("textsOnBy");
  const on = new Set(origins.filter((o) => textsOnBy && textsOnBy[o] === true));
  const tabs = (await chrome.tabs.query({})).filter((t) => OE.onConnected(t.url, origins) && on.has(OE.originOf(t.url)));
  const took = new Set();
  for (const tab of tabs) {
    const origin = OE.originOf(tab.url);
    if (took.has(origin)) continue;
    try {
      const out = await chrome.tabs.sendMessage(tab.id, { type: "texts_post", body });
      if (out && out.ok) took.add(origin);
    } catch {
      // That tab's script isn't there yet: try the site's next tab.
    }
  }
  // Every site with Texts on took them, or they go again next time.
  // `nobody`: no site tab was open to take them at all.
  return { ok: on.size > 0 && took.size === on.size, nobody: tabs.length === 0 };
}

// Send one text in Google Messages: open its conversation (or a new one) in
// the Google Messages tab and have texts.js type and send it there.
// One text at a time: every send drives the same Google Messages tab, so a
// second one waits until the first has gone (or failed).
let textQueue = Promise.resolve();
function sendText(send) {
  const run = textQueue.then(() => sendOneText(send));
  textQueue = run.catch(() => undefined);
  return run;
}

// The Google Messages tab that is live: it runs in one tab at a time and
// shows "Use here" in the others. Its own tab first, then any other.
// `allElsewhere`: every tab answered and showed Use here (as after Chrome
// restarts), the only time a tab may take it over. A tab that didn't
// answer (open from before an update, loading, frozen) may be the live one.
// `skipId`: leave that tab out. Right after a tab is opened on a
// conversation its page may not have drawn Use here yet, so its first
// answer can't be trusted; the recheck before a take-over skips it and
// only asks whether some other tab went live.
async function liveMessagesTab(skipId) {
  const tabs = (await chrome.tabs.query({ url: "https://messages.google.com/*" })).filter((t) => t.id !== skipId);
  const { textsTabId } = await chrome.storage.session.get("textsTabId");
  tabs.sort((a, b) => (b.id === textsTabId) - (a.id === textsTabId));
  let allElsewhere = tabs.length > 0;
  for (const t of tabs) {
    const ping = await chrome.tabs.sendMessage(t.id, { type: "texts_ping" }).catch(() => null);
    if (ping && ping.ok && !ping.elsewhere) return { tab: t, allElsewhere: false };
    if (!ping || !ping.ok || ping.elsewhere !== true) allElsewhere = false;
  }
  return { tab: null, allElsewhere };
}

async function sendOneText(send) {
  const text = typeof send.text === "string" ? send.text : "";
  const key = typeof send.conversation === "string" ? send.conversation : "";
  const number = typeof send.number === "string" ? send.number : "";
  if (!text.trim() || (!key && !number)) return { ok: false, error: "Nothing to send, or no one to send it to." };
  const kept = await keepTexts();
  if (!kept) return { ok: false, error: "Google Messages isn't open in Chrome. Nothing went." };
  // Send where Google Messages is live, so a draft in another tab is never
  // taken from under the person. Only with no tab live may this one take over.
  const live = await liveMessagesTab();
  const tab = live.tab || kept;
  const url = key ? `${MESSAGES}/${encodeURIComponent(key)}` : `${MESSAGES}/new`;
  // Google Messages runs in one tab at a time, so this may be the person's
  // own. Never take it from under a half-typed text of theirs.
  const { textsTabId } = await chrome.storage.session.get("textsTabId");
  if (tab.id !== textsTabId) {
    const busy = await chrome.tabs.sendMessage(tab.id, { type: "texts_busy" }).catch(() => null);
    if (busy && busy.busy) return { ok: false, error: "They were typing in Google Messages. Nothing went." };
  }
  await chrome.tabs.update(tab.id, { url });
  await waitLoaded(tab.id);
  // The page script starts after the page loads: ask until it answers.
  let ready = false;
  for (let i = 0; i < 20 && !ready; i++) {
    try {
      const ping = await chrome.tabs.sendMessage(tab.id, { type: "texts_ping" });
      ready = Boolean(ping && ping.ok);
    } catch {
      // Not there yet.
    }
    if (!ready) await new Promise((ok) => setTimeout(ok, 500));
  }
  // Nothing was handed over, so nothing can have gone.
  if (!ready) return { ok: false, error: "Google Messages didn't load. Nothing went." };
  try {
    pressing = { tabId: tab.id, conversation: key };
    const out = await chrome.tabs.sendMessage(tab.id, { type: "texts_send_here", conversation: key, number, text, mayTakeOver: live.allElsewhere && !(await liveMessagesTab(tab.id)).tab });
    return out && typeof out === "object" ? out : { ok: false, unsure: true, error: "Google Messages didn't answer" };
  } catch {
    // Handed over, then no answer: it may have gone.
    return { ok: false, unsure: true, error: "Google Messages stopped answering while sending" };
  } finally {
    pressing = null;
  }
}

// Google Messages sends only on a real press: a click a page script makes
// (element.click(), dispatched mouse or key events) is ignored and the text
// stays in the box. So the press goes through Chrome's own input, by
// attaching to that one tab for the click and detaching straight after.
// Only the tab a send was handed to, only while that send runs, and only on
// the conversation it was handed (or a new one for a number).
let pressing = null;
// The tab a press moved from, while Messages shows in its place.
let pressShowing = null;
// Any other tab made active in that window (the person, or a workflow step)
// ends it, so a step never goes back to a page left long ago.
chrome.tabs.onActivated.addListener(({ tabId, windowId }) => {
  if (pressShowing && pressShowing.windowId === windowId && tabId !== pressShowing.messagesId) pressShowing = null;
});

// Its own window, kept minimized, is shown for a press or an away
// screenshot. Each holds it while it works; only the last to let go puts it
// back down, and only if one of them brought it up.
const shownFor = new Map();
function holdShown(windowId, wasMinimized) {
  const held = shownFor.get(windowId) || { count: 0, minimize: false };
  held.count += 1;
  if (wasMinimized) held.minimize = true;
  shownFor.set(windowId, held);
}
function releaseShown(windowId) {
  const held = shownFor.get(windowId);
  if (!held) return false;
  held.count -= 1;
  if (held.count > 0) return false;
  shownFor.delete(windowId);
  return held.minimize;
}

// Attaching shows Chrome's "is debugging this browser" bar, which makes the
// page shorter and moves the compose bar up. So the Send button is found
// again once attached, after the page has settled, and the click goes where
// it is then. Same order as SEND in texts.js: the first selector with a
// button on screen, and only an enabled one.
const SEND_SPOT = `(() => {
  const box = document.querySelector('[data-e2e-message-input-box], mws-message-compose textarea, mws-message-compose [contenteditable="true"]');
  const full = Boolean(box && String(box.value !== undefined && box.tagName === "TEXTAREA" ? box.value : box.textContent || "").trim());
  for (const sel of ["[data-e2e-send-text-button]", "mws-message-send-button button", 'button[aria-label^="Send" i]']) {
    const shown = [...document.querySelectorAll(sel)].filter((b) => b.getClientRects().length > 0);
    if (!shown.length) continue;
    const b = shown.find((x) => !x.disabled);
    if (!b) return null;
    const r = b.getBoundingClientRect();
    const x = r.left + r.width / 2;
    const y = r.top + r.height / 2;
    const under = document.elementFromPoint(x, y);
    return { x, y, h: innerHeight, hit: Boolean(under && (under === b || b.contains(under))), full, at: location.origin + location.pathname };
  }
  return null;
})()`;

async function readSpot(target) {
  const got = await chrome.debugger.sendCommand(target, "Runtime.evaluate", { expression: SEND_SPOT, returnByValue: true }).catch(() => null);
  return got && got.result ? got.result.value || null : null;
}

const pause = (ms) => new Promise((ok) => setTimeout(ok, ms));

// Where to press, once the page has stopped moving. Attaching makes Chrome
// show its "debugging" bar, which shrinks the page a moment later and moves
// the Send button up: pressing where it was misses it. So wait for the page
// to get shorter (or ~2.5 s, when no bar comes), then for three equal
// readings with the button really under that spot. The page it reads is
// checked in the same reading as the spot it clicks: if the person opened
// another conversation meanwhile, nothing is pressed.
async function sendSpot(target, at, settle = true) {
  const start = await readSpot(target);
  if (!start || start.at !== at) return null;
  if (settle) {
    for (let i = 0; i < 25; i++) {
      await pause(100);
      const now = await readSpot(target);
      if (now && now.at !== at) return null;
      if (now && now.h < start.h) break;
    }
  }
  let last = null;
  let same = 0;
  for (let i = 0; i < 20; i++) {
    const spot = await readSpot(target);
    if (spot && spot.at !== at) return null;
    same = spot && spot.hit && last && spot.x === last.x && spot.y === last.y && spot.h === last.h ? same + 1 : 0;
    if (same >= 2) return spot;
    last = spot;
    await pause(150);
  }
  return null;
}

async function pressAt(target, spot) {
  for (const type of ["mouseMoved", "mousePressed", "mouseReleased"]) {
    await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", {
      type,
      x: spot.x,
      y: spot.y,
      button: type === "mouseMoved" ? "none" : "left",
      buttons: type === "mousePressed" ? 1 : 0,
      clickCount: type === "mouseMoved" ? 0 : 1,
      pointerType: "mouse",
    });
  }
}

// Chrome only delivers a press to a page that is on screen. Google Messages
// sits in a background tab of the extension's own window, which is kept
// minimized: there the press goes nowhere, though the button is found. So
// for the press the window is shown (never focused, so what the person types
// stays in their own window) with the tab showing, then put back the way it
// was. If the person went to it meanwhile (its window took the focus), it is
// left where they are.
async function showForPress(tab, target) {
  const win = await chrome.windows.get(tab.windowId, { populate: true }).catch(() => null);
  if (!win) return null;
  const shown = (win.tabs || []).find((t) => t.active) || null;
  const back = { windowId: win.id, minimized: win.state === "minimized", tabId: shown && shown.id !== tab.id ? shown.id : null, focused: win.focused, focusedId: null };
  if (!back.focused) holdShown(win.id, back.minimized);
  // Whatever step fails, what was changed is still put back.
  try {
    if (back.minimized) await chrome.windows.update(win.id, { state: "normal", focused: false });
    if (back.tabId !== null) {
      pressShowing = { windowId: win.id, tabId: back.tabId, messagesId: tab.id };
      await chrome.tabs.update(tab.id, { active: true });
      // In a window the person is typing in, their keys would now go to the
      // box holding the text: take the focus off it straight away.
      await chrome.debugger.sendCommand(target, "Runtime.evaluate", { expression: UNFOCUS }).catch(() => null);
    }
    await pause(400);
  } catch {
    // Put back by the caller.
  }
  return back;
}

const UNFOCUS = `(() => { const a = document.activeElement; if (a && a !== document.body && a.blur) a.blur(); })()`;

// Only when the press didn't go from behind their windows: the window comes
// in front for that one press, with its focused field blurred so nothing
// typed elsewhere reaches the box, and the focus goes straight back after it.
async function focusForPress(back, target) {
  const [before] = (await chrome.windows.getAll({ windowTypes: ["normal"] })).filter((w) => w.focused);
  // Only from another Chrome window, which the focus can go back to: never
  // from another app, which it could not.
  if (!before || before.id === back.windowId) return false;
  back.focusedId = before.id;
  back.tookFocus = true;
  // Keys they were typing elsewhere must not reach the box holding the text:
  // blurred before the window takes the focus, and again after in case the
  // page put it back.
  await chrome.debugger.sendCommand(target, "Runtime.evaluate", { expression: UNFOCUS }).catch(() => null);
  await chrome.windows.update(back.windowId, { focused: true });
  await chrome.debugger.sendCommand(target, "Runtime.evaluate", { expression: UNFOCUS }).catch(() => null);
  await pause(200);
  return true;
}

async function putBack(tab, back) {
  if (!back || back.done) return;
  back.done = true;
  if (back.focused) {
    pressShowing = null;
    // Their own window, in front: only their tab comes back, and only if
    // Messages is still the one showing (they didn't move on themselves).
    const now = await chrome.tabs.get(tab.id).catch(() => null);
    if (back.tabId !== null && now && now.active) await chrome.tabs.update(back.tabId, { active: true }).catch(() => undefined);
    return;
  }
  const minimize = releaseShown(back.windowId);
  const win = await chrome.windows.get(back.windowId).catch(() => null);
  // The person went to it meanwhile: leave it where they are. While
  // Messages still shows there, a workflow step keeps to the page that was
  // showing (pressShowing stays until another tab is made active).
  if (!win || (win.focused && !back.tookFocus)) return;
  pressShowing = null;
  // A tab made active since (a workflow's step) stays: only Messages, still showing, gives way.
  const shown = await chrome.tabs.get(tab.id).catch(() => null);
  if (back.tabId !== null && shown && shown.active) await chrome.tabs.update(back.tabId, { active: true }).catch(() => undefined);
  // Down again only if no away screenshot still needs it up.
  if (minimize) await chrome.windows.update(back.windowId, { state: "minimized" }).catch(() => undefined);
  if (back.focusedId !== null) await chrome.windows.update(back.focusedId, { focused: true }).catch(() => undefined);
}

// The words still in the box for ~3 s, reading after reading: the press
// never landed (a send clears the box), not a send that is slow to clear it.
async function staysFull(target, at) {
  for (let i = 0; i < 10; i++) {
    await pause(300);
    const now = await readSpot(target);
    if (!now || now.at !== at || !now.full) return false;
  }
  return true;
}

async function pressInTab(tab, x, y) {
  if (!tab || !pressing || tab.id !== pressing.tabId) return { ok: false };
  const conversation = pressing.conversation;
  if (!Number.isFinite(x) || !Number.isFinite(y) || x < 0 || y < 0 || x > 10000 || y > 10000) return { ok: false };
  const now = await chrome.tabs.get(tab.id).catch(() => null);
  if (!now || !onMessages(now.url)) return { ok: false };
  const at = String(now.url).split(/[?#]/)[0];
  if (conversation && !at.endsWith(`/${encodeURIComponent(conversation)}`)) return { ok: false };
  // A new number has no conversation to match: it must still be on the one
  // the send opened, the page it was on when it asked for the press.
  if (!conversation && !/\/web\/conversations\/(?!new$)[^/]+$/.test(at)) return { ok: false };
  const target = { tabId: tab.id };
  try {
    await chrome.debugger.attach(target, "1.3");
  } catch {
    return { ok: false };
  }
  const back = await showForPress(now, target).catch(() => null);
  // Once the press has started it may have gone, even if a step after fails.
  let started = false;
  try {
    const spot = await sendSpot(target, at);
    if (!spot) return { ok: false };
    started = true;
    await pressAt(target, spot);
    // Missed anyway (the page moved under the press): the words are still
    // in the box and the button is somewhere else now. Press once more
    // there. Never when the box emptied, which is what a send does, so a
    // text that went is never sent twice.
    await pause(1500);
    let after = await readSpot(target);
    if (after && after.at === at && after.full && (after.x !== spot.x || after.y !== spot.y) && (await staysFull(target, at))) {
      const again = await sendSpot(target, at, false);
      if (again && again.full) await pressAt(target, again);
      await pause(1500);
      after = await readSpot(target);
    }
    // Still in the box: a window behind the person's own may not take a
    // press. Once, it comes in front for the press alone, and the focus goes
    // straight back, so nothing they type lands in the box.
    // The spot is found before the focus is taken, and the focus is held
    // only for the press, with the box unfocused.
    // A send that is only slow to clear the box must never get a second
    // press: the words must stay put for ~3 s first.
    if (back && !back.focused && after && after.at === at && after.full && (await staysFull(target, at))) {
      const last = await sendSpot(target, at, false);
      if (last && last.full) {
        if (await focusForPress(back, target)) {
          const check = await readSpot(target);
          if (check && check.at === at && check.full && check.x === last.x && check.y === last.y) await pressAt(target, check);
          await putBack(now, back);
        }
      }
    }
    return { ok: true };
  } catch {
    return { ok: false, maybe: started };
  } finally {
    await chrome.debugger.detach(target).catch(() => undefined);
    await putBack(now, back).catch(() => undefined);
  }
}

function waitLoaded(tabId, ms = 20000) {
  return new Promise((done) => {
    const timer = setTimeout(finish, ms);
    function finish() {
      clearTimeout(timer);
      chrome.tabs.onUpdated.removeListener(listen);
      done();
    }
    function listen(id, info) {
      if (id === tabId && info.status === "complete") finish();
    }
    chrome.tabs.onUpdated.addListener(listen);
    chrome.tabs.get(tabId).then((t) => t.status === "complete" && finish(), finish);
  });
}

// Tabs it opens go in one "Open Executive" group per window, so the person
// can tell them from their own. Never their own tabs. Skipped where tab
// groups aren't there.
const GROUP_TITLE = "Open Executive";

async function intoGroup(tab) {
  if (!chrome.tabGroups || !tab || typeof tab.id !== "number") return;
  const [group] = await chrome.tabGroups.query({ windowId: tab.windowId, title: GROUP_TITLE });
  if (group) {
    await chrome.tabs.group({ tabIds: [tab.id], groupId: group.id });
    return;
  }
  const groupId = await chrome.tabs.group({ tabIds: [tab.id], createProperties: { windowId: tab.windowId } });
  await chrome.tabGroups.update(groupId, { title: GROUP_TITLE, color: "blue" });
}

const PAGE_FILES = ["site-rules.js", "shared.js", "content.js"];

async function sendToPage(tabId, msg) {
  try {
    return await chrome.tabs.sendMessage(tabId, msg, { frameId: 0 });
  } catch {
    // A tab opened before the extension was added has no page script yet.
    // Now, not once the page is idle: a page that keeps loading would
    // otherwise hold the step past its time.
    await chrome.scripting.executeScript({ target: { tabId }, files: PAGE_FILES, injectImmediately: true });
    return await chrome.tabs.sendMessage(tabId, msg, { frameId: 0 });
  }
}

// ---- Frames inside the page ----
//
// Some sites put their sign-in boxes (or more) in a frame from another of
// their sites (Disney's, some banks'). A look reads each such frame after the
// page and numbers its elements after the page's, so one number names one
// element anywhere on the page; a step on a number goes to its frame.
// Payment providers' frames are never read or typed in.

const MAX_FRAMES = 6;
const SHOT_MS = 12000;
const FRAME_MS = 5000;
const MAX_FRAME_TEXT = 6000;
// Another site's frame on the page (an ad, a chat widget): a little of it,
// its elements still numbered.
const MAX_OTHER_FRAME_TEXT = 800;

// Each frame read on a page numbers its elements in a block of its own
// (the first frame from 1001, the next from 2001, ...), past any number the
// page itself gives, so one number names one element anywhere on the page.
// Kept per tab in session storage (the worker may stop between steps):
// { [tabId]: { frames: { [frameId]: { slot, url } } } }.
const FRAME_BLOCK = 1000;

// One key per tab, so two tabs' steps never write over each other's.
const frameKey = (tabId) => `frames:${tabId}`;

async function frameState(tabId) {
  const key = frameKey(tabId);
  const one = (await chrome.storage.session.get(key))[key];
  return one && typeof one === "object" ? { frames: one.frames || {} } : { frames: {} };
}

async function saveFrameState(tabId, state) {
  if (state) await chrome.storage.session.set({ [frameKey(tabId)]: state });
  else await chrome.storage.session.remove(frameKey(tabId));
}

// A tab's blocks are handed out one step at a time, so two steps at once
// never give one frame two blocks.
const frameLocks = new Map();

/** Each frame's block (base number) on the tab, handed out under the tab's lock. */
function blocksFor(tabId, frames) {
  const prev = frameLocks.get(tabId) || Promise.resolve();
  const next = prev.then(async () => {
    const state = await frameState(tabId);
    const bases = frames.map((frame) => slotFor(state, frame) * FRAME_BLOCK);
    await saveFrameState(tabId, state);
    return bases;
  });
  frameLocks.set(tabId, next.catch(() => undefined));
  return next;
}

/** A frame's block on the page: the one it had, else the next free one. */
function slotFor(state, frame) {
  const had = state.frames[frame.frameId];
  if (had) {
    // Its page may have moved on inside it: the site checks use where it is now.
    had.url = frame.url;
    return had.slot;
  }
  const used = new Set(Object.values(state.frames).map((f) => f.slot));
  let slot = 1;
  while (used.has(slot)) slot += 1;
  state.frames[frame.frameId] = { slot, url: frame.url };
  return slot;
}

function within(promise, ms) {
  let timer;
  return Promise.race([promise, new Promise((ok) => (timer = setTimeout(() => ok(null), ms)))]).finally(() =>
    clearTimeout(timer),
  );
}

/** Whether a frame's page may be read and acted on: on the web, not a
 * payment provider's, a page it never touches, an email or chat site's (a
 * comments or chat box that posts as the person, which waits for their OK
 * on its own page) or a connected Open Executive's. */
function readableFrame(url, origins) {
  if (typeof url !== "string" || !/^https?:/i.test(url)) return false;
  if (OE.paymentFrame(url, "") || OE.blockedUrl(url) || OE.sendingSite(url)) return false;
  return !OE.onConnected(url, origins);
}

/** The page's frames worth reading: big enough for a box, and readable
 * (above), nor a frame the page itself titles as card fields. [{ frameId, url }] */
async function pageFrames(tabId) {
  const got = await within(
    chrome.scripting
      .executeScript({
        target: { tabId, allFrames: true },
        injectImmediately: true,
        func: () => {
          const me = { url: location.href, w: innerWidth, h: innerHeight, cardHosts: [] };
          const OE = globalThis.OE;
          if (window.top !== window || !OE) return me;
          const frames = OE.deepFind(document.documentElement, (x) => x.tagName === "IFRAME" || x.tagName === "FRAME", Infinity);
          for (const el of frames) {
            if (!OE.paymentFrame(el.src, el.title || el.name)) continue;
            try {
              me.cardHosts.push(new URL(el.src).host);
            } catch {
              // A frame with no address of its own: nothing to match.
            }
          }
          return me;
        },
      })
      .catch(() => []),
    FRAME_MS,
  );
  const origins = await connectedOrigins();
  const top = (got || []).find((r) => r && r.frameId === 0);
  const cardHosts = new Set((top && top.result && top.result.cardHosts) || []);
  const out = [];
  for (const r of got || []) {
    const v = r && r.result;
    if (!v || r.frameId === 0 || !readableFrame(v.url, origins)) continue;
    if (v.w < 80 || v.h < 40 || cardHosts.has(new URL(v.url).host)) continue;
    out.push({ frameId: r.frameId, url: v.url });
  }
  // The page's own site's frames first (its sign-in), then the rest, so a
  // page full of adverts never pushes its sign-in out of the few it reads.
  const pageUrl = (top && top.result && top.result.url) || "";
  const own = (f) => (sameOwner(f.url, pageUrl) ? 0 : 1);
  return out.sort((a, b) => own(a) - own(b)).slice(0, MAX_FRAMES);
}

/** Where a frame's page is now, or "" when it is gone. */
async function frameUrl(tabId, frameId) {
  const got = await within(
    chrome.scripting
      .executeScript({ target: { tabId, frameIds: [frameId] }, injectImmediately: true, func: () => location.href })
      .catch(() => null),
    FRAME_MS,
  );
  return (Array.isArray(got) && got[0] && typeof got[0].result === "string" && got[0].result) || "";
}

async function sendToFrame(tabId, frameId, msg) {
  const ask = { ...msg, frame: true };
  try {
    return await chrome.tabs.sendMessage(tabId, ask, { frameId });
  } catch {
    await chrome.scripting.executeScript({ target: { tabId, frameIds: [frameId] }, files: PAGE_FILES, injectImmediately: true });
    return await chrome.tabs.sendMessage(tabId, ask, { frameId });
  }
}

function hostOf(url) {
  try {
    return new URL(String(url)).hostname.replace(/^www\./, "");
  } catch {
    return "";
  }
}

// The Public Suffix List (psl.js): endings anyone can register a name under,
// country ones ("co.uk", "gob.mx") and hosts where anyone gets their own
// subdomain ("github.io", "s3.amazonaws.com").
const PSL = (() => {
  const plain = new Set();
  const wild = new Set();
  const except = new Set();
  for (const rule of String(globalThis.OE_PSL || "").split(" ")) {
    if (rule.startsWith("!")) except.add(rule.slice(1));
    else if (rule.startsWith("*.")) wild.add(rule.slice(2));
    else if (rule) plain.add(rule);
  }
  return { plain, wild, except };
})();

/** How many of a host's last labels are a public ending (at least one). */
function suffixLabels(parts) {
  for (let i = 0; i < parts.length; i++) {
    const rest = parts.slice(i).join(".");
    if (PSL.except.has(rest)) return parts.length - i - 1;
    if (i > 0 && PSL.wild.has(rest)) return parts.length - i + 1;
    if (PSL.plain.has(rest)) return parts.length - i;
  }
  return 1;
}

/** A host's own site: its public ending and one label more
 * ("disney.go.com" -> "go.com", "shop.example.co.uk" -> "example.co.uk",
 * "login.myapp.github.io" -> "myapp.github.io"); "" for an ending itself. */
function siteOf(host) {
  const h = String(host || "").toLowerCase().replace(/\.$/, "");
  // An address, not a name (192.168.0.5, [::1]): only the very same one.
  if (h.includes(":") || /^[0-9.]+$/.test(h)) return h;
  const parts = h.split(".").filter(Boolean);
  if (parts.length < 2) return parts.join(".");
  const keep = suffixLabels(parts) + 1;
  return parts.length < keep ? "" : parts.slice(-keep).join(".");
}

/** Whether a frame is the page's own site's (a sign-in box Disney embeds
 * from another of its sites), never a widget from somebody else. */
function sameOwner(frameUrl, pageUrl) {
  const a = siteOf(hostOf(frameUrl));
  return Boolean(a) && a === siteOf(hostOf(pageUrl));
}

/** The frame a number belongs to ({ frameId, url }), or null for the page's own. */
async function frameOfRef(tabId, ref) {
  const n = Number(ref);
  if (!Number.isFinite(n) || n <= FRAME_BLOCK) return null;
  const slot = Math.floor((n - 1) / FRAME_BLOCK);
  const { frames } = await frameState(tabId);
  const id = Object.keys(frames).find((k) => frames[k].slot === slot);
  return id == null ? null : { frameId: Number(id), url: frames[id].url };
}

/** A look's frames, read after the page, all at once within one deadline:
 * their text and numbered elements added to `out`, each in its own block. */
async function lookInFrames(tabId, out) {
  if (!out.frames) return;
  const frames = await pageFrames(tabId);
  const tab = await chrome.tabs.get(tabId).catch(() => null);
  const bases = await blocksFor(tabId, frames);
  const got = await Promise.all(
    frames.map((frame, i) =>
      within(sendToFrame(tabId, frame.frameId, { type: "act", action: "look", args: { base: bases[i] } }).catch(() => null), FRAME_MS),
    ),
  );
  let read = 0;
  frames.forEach((frame, i) => {
    const one = got[i];
    if (!one || !one.ok) return;
    const text = String(one.text || "").trim();
    const elements = String(one.elements || "").trim();
    if (!text && !elements) return;
    const head = `\n\n(A part of the page from ${hostOf(frame.url)}:)\n`;
    const own = tab && sameOwner(frame.url, tab.url);
    if (text) out.text = `${out.text || ""}${head}${OE.squeeze(text, own ? MAX_FRAME_TEXT : MAX_OTHER_FRAME_TEXT)}`;
    if (elements) out.elements = `${out.elements || ""}${head}${elements}`;
    read += 1;
  });
  // Only frames it could have read (on the web, not a card frame) that
  // didn't answer: a blank ad slot isn't one.
  const unread = got.filter((one) => !one || !one.ok).length;
  if (unread) out.unread_parts = `${unread} embedded part(s) of the page didn't answer (still loading).`;
}

/** The page's sign-in boxes, or else those of a frame of the page's own
 * site in it (a sign-in box another of its sites embeds). */
async function pageFields(tabId) {
  const top = await sendToPage(tabId, { type: "act", action: "fields", args: {} }).catch(() => null);
  if (!top || !top.ok || (Array.isArray(top.fields) && top.fields.length)) return top;
  const tab = await chrome.tabs.get(tabId).catch(() => null);
  // The person's password goes only to the page's own site, never to a
  // widget another site put on the page.
  const frames = (await pageFrames(tabId)).filter((frame) => tab && sameOwner(frame.url, tab.url));
  const bases = await blocksFor(tabId, frames);
  const got = await Promise.all(
    frames.map((frame, i) =>
      within(sendToFrame(tabId, frame.frameId, { type: "act", action: "fields", args: { base: bases[i] } }).catch(() => null), FRAME_MS),
    ),
  );
  const i = got.findIndex((one) => one && one.ok && Array.isArray(one.fields) && one.fields.length);
  if (i < 0) return top;
  return { ...got[i], url: top.url, frame_site: hostOf(frames[i].url) };
}

/** A step on the page, or on the frame its number belongs to. A key goes
 * to the frame the cursor is in when it is in one. */
async function actOnPage(tabId, action, args) {
  if (action === "fields") return await pageFields(tabId);
  const frame = args && args.ref != null ? await frameOfRef(tabId, args.ref) : null;
  if (frame) {
    // The frame may have gone to another page since it was numbered.
    if (!readableFrame(await frameUrl(tabId, frame.frameId), await connectedOrigins())) {
      return { ok: false, error: "That part of the page changed. Look at the page again." };
    }
    return await sendToFrame(tabId, frame.frameId, { type: "act", action, args });
  }
  const out = await sendToPage(tabId, { type: "act", action, args });
  if (action === "key" && out && out.in_frame) {
    const focus = await focusedFrame(tabId, out.frame_src);
    if (focus == null) return { ok: false, error: "The cursor is in an embedded part of the page: click the box first, then press the key." };
    if (!readableFrame(await frameUrl(tabId, focus), await connectedOrigins())) {
      return { ok: false, error: "That part of the page changed. Look at the page again." };
    }
    return await sendToFrame(tabId, focus, { type: "act", action, args });
  }
  return out;
}

/** The frame the cursor is really in, or null: never a guess, which could
 * send a form. Followed from the page's own cursor (the frame element it is
 * on, by its address) down through any frame inside a frame; a frame it
 * doesn't read (a card frame) gives null. Failing that, the one frame that
 * says it has focus with its cursor on a box. */
async function focusedFrame(tabId, src) {
  const frames = await pageFrames(tabId);
  const asked = await Promise.all(
    frames.map((f) => within(sendToFrame(tabId, f.frameId, { type: "focus" }).catch(() => null), 2000)),
  );
  const origin = (u) => {
    try {
      return new URL(String(u)).origin;
    } catch {
      return "";
    }
  };
  // Only one frame may fit: two at the same address are told apart by which
  // has focus, and still two is no answer. Matched only by its site (it went
  // on to another page since), one frame must also say it has the focus: the
  // cursor could be in a frame it doesn't read, from the same site.
  const one = (list, exact) => {
    if (list.length === 1 && asked[list[0]] && (exact || asked[list[0]].focused === true)) return list[0];
    const focused = list.filter((i) => asked[i] && asked[i].focused === true);
    return focused.length === 1 ? focused[0] : -1;
  };
  const bySrc = (want) => {
    const exact = frames.map((f, i) => (f.url === want ? i : -1)).filter((i) => i >= 0);
    if (exact.length) return one(exact, true);
    return one(frames.map((f, i) => (origin(f.url) && origin(f.url) === origin(want) ? i : -1)).filter((i) => i >= 0), false);
  };
  let want = String(src || "");
  for (let depth = 0; want && depth < 4; depth += 1) {
    const i = bySrc(want);
    if (i < 0) break;
    const a = asked[i];
    if (a && a.on_frame) {
      want = a.frame_src;
      continue;
    }
    return frames[i].frameId;
  }
  const focused = asked.map((a, i) => (a && a.focused === true && a.on_frame !== true ? i : -1)).filter((i) => i >= 0);
  return focused.length === 1 ? frames[focused[0]].frameId : null;
}

/** What a held step would act on, named where it would act: a key in the
 * frame the cursor is in, so the card and the check after the OK both see
 * the box, not the frame around it. */
async function nameOnPage(tabId, action, args) {
  const frame = args && args.ref != null ? await frameOfRef(tabId, args.ref) : null;
  if (frame) return await sendToFrame(tabId, frame.frameId, { type: "name", action, args });
  const top = await sendToPage(tabId, { type: "name", action, args });
  if (action === "key" && top && top.in_frame) {
    const focus = await focusedFrame(tabId, top.frame_src);
    if (focus != null) return await sendToFrame(tabId, focus, { type: "name", action, args });
  }
  return top;
}

// A page that loads anew numbers its frames anew.
// (A frame loading inside it, an ad or a sign-in's next step, keeps them.)
chrome.tabs.onUpdated.addListener((tabId, info) => {
  if (info.status === "loading" && info.url) void saveFrameState(tabId, null).catch(() => undefined);
});
chrome.tabs.onRemoved.addListener((tabId) => {
  void saveFrameState(tabId, null).catch(() => undefined);
});

/** Whether a sign-in form is on the page, or in a frame in it. */
async function pageHasSignIn(tabId) {
  const top = await sendToPage(tabId, { type: "signin" }).catch(() => null);
  if (!top || top.signIn) return top;
  const tab = await chrome.tabs.get(tabId).catch(() => null);
  const frames = (await pageFrames(tabId)).filter((frame) => tab && sameOwner(frame.url, tab.url));
  const got = await Promise.all(
    frames.map((frame) => within(sendToFrame(tabId, frame.frameId, { type: "signin" }).catch(() => null), FRAME_MS)),
  );
  return got.find((one) => one && one.signIn) || top;
}

// ---- The screenshot with each look ----

// At most this wide (CSS pixels), and small enough to send.
const SHOT_WIDTH = 1280;
const SHOT_MAX_CHARS = 300000;
// The last screenshot's size per tab, so a click on it lands on the page:
// { [tabId]: { url, width, height, cssWidth, cssHeight } }.
let shots = {};
const shotsRestored = chrome.storage.session
  .get("shots")
  .then(({ shots: saved }) => {
    if (saved && typeof saved === "object") shots = { ...saved, ...shots };
  })
  .catch(() => undefined);

// A page view (size and scroll) as one comparable string, or "" when unknown.
function sameView(view) {
  if (!view || typeof view !== "object") return "";
  const n = ["width", "height", "x", "y"].map((k) => Math.round(Number(view[k])));
  return n.every(Number.isFinite) ? n.join(",") : "";
}

function forgetShot(tabId) {
  if (!(tabId in shots)) return;
  delete shots[tabId];
  void chrome.storage.session.set({ shots });
}
chrome.tabs.onRemoved.addListener((tabId) => {
  void shotsRestored.then(() => forgetShot(tabId));
});

function base64(buffer) {
  const bytes = new Uint8Array(buffer);
  let out = "";
  for (let i = 0; i < bytes.length; i += 0x8000) out += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(out);
}

// Whether `tab` is still the one on screen in its window, at the same address.
async function stillShown(tab) {
  const now = await chrome.tabs.get(tab.id).catch(() => null);
  return !!now && now.active && now.url === tab.url && now.windowId === tab.windowId;
}

// A screenshot of its own window, for an ask made away from this computer
// (`shot`): the
// window is kept minimized, and a minimized window has nothing on screen to
// capture, so it is shown behind the person's own windows (never focused)
// just for the capture, then minimized again.
async function ownScreenshot(tab, view, cut = { on: false }) {
  const win = await chrome.windows.get(tab.windowId).catch(() => null);
  // Up already for a press: held too, so the press can't put it down mid-capture.
  if (!win || (win.state !== "minimized" && !shownFor.has(win.id))) return await screenshot(tab, view, cut);
  const lifted = win.state === "minimized";
  holdShown(win.id, lifted);
  if (lifted) await chrome.windows.update(win.id, { state: "normal", focused: false });
  try {
    if (lifted) await new Promise((done) => setTimeout(done, 400));
    return await screenshot(tab, view, cut);
  } finally {
    // Put it back only if nothing else still needs it up and the person
    // didn't open it meanwhile.
    if (releaseShown(win.id)) {
      const now = await chrome.windows.get(win.id).catch(() => null);
      if (now && now.state === "normal" && !now.focused) {
        await chrome.windows.update(win.id, { state: "minimized" }).catch(() => undefined);
      }
    }
  }
}

// What is on screen in `tab` (the active tab of its window), shrunk to at
// most SHOT_WIDTH CSS pixels wide, as JPEG.
/** The boxes each of a page's frames typed into: every rendered input's
 * attributes, read in the frame itself (its own page is out of the top
 * page's reach). Null when the frames didn't answer in time. */
async function frameFields(tabId) {
  const got = await within(
    chrome.scripting
      .executeScript({
        target: { tabId, allFrames: true },
        injectImmediately: true,
        func: () => {
          if (window.top === window) return null;
          const fields = [];
          let more = false;
          const walk = (root) => {
            for (const el of root.querySelectorAll("*")) {
              if (fields.length >= 300) {
                more = true;
                return;
              }
              if (el.shadowRoot) walk(el.shadowRoot);
              if (el.tagName !== "INPUT" && el.tagName !== "TEXTAREA") continue;
              const r = el.getBoundingClientRect();
              if (r.width < 1 || r.height < 1) continue;
              fields.push({
                type: el.getAttribute("type"),
                autocomplete: el.getAttribute("autocomplete"),
                name: el.getAttribute("name"),
                id: el.id,
                ariaLabel: el.getAttribute("aria-label"),
                placeholder: el.getAttribute("placeholder"),
                label: el.labels ? Array.from(el.labels).map((l) => l.innerText).join(" ") : "",
              });
            }
          };
          walk(document);
          // A frame inside a frame isn't one of the boxes the page lists.
          return { url: location.href, fields, more, nested: window.parent !== window.top };
        },
      })
      .catch(() => null),
    FRAME_MS,
  );
  return Array.isArray(got) ? got : null;
}

/** Which of the page's frames to black out: those whose page shows a
 * password, card or code box (or has too many boxes to tell), matched to
 * the frame on screen by site; every frame when one of them can't be
 * matched (a frame inside a frame, a page with no address of its own). */
function frameMasks(frames, boxes) {
  const secret = new Set();
  for (const r of frames) {
    const v = r && r.result;
    if (!v || r.frameId === 0) continue;
    if (v.more || v.fields.some((f) => OE.sensitiveField(f))) secret.add(v.nested ? "*" : siteOf(hostOf(v.url)) || "*");
  }
  if (!secret.size) return [];
  const sites = boxes.map((b) => siteOf(hostOf(b.src)));
  const all = secret.has("*") || [...secret].some((site) => !sites.includes(site));
  return boxes.filter((_, i) => all || !sites[i] || secret.has(sites[i])).map(({ x, y, w, h }) => ({ x, y, w, h }));
}

async function screenshot(tab, view, cut = { on: false }) {
  const snap = await sendToPage(tab.id, { type: "snap", masks: true }).catch(() => null);
  // No word from the page means no masks for its password, card and code
  // fields: no picture then.
  if (!snap || !Array.isArray(snap.masks)) return null;
  // The same for a box inside one of its frames (a sign-in another of the
  // site's own sites shows, where the chat's form types a code).
  const boxes = Array.isArray(snap.frames) ? snap.frames : [];
  const frames = boxes.length ? await frameFields(tab.id) : [];
  if (!frames) return null;
  const masks = [...frameMasks(frames, boxes), ...snap.masks];
  // Where the page was when it was taken, so a click on it can tell the page moved.
  const at = snap && typeof snap.view === "object" ? snap.view : view;
  // The capture takes whatever tab is on screen: only this one, never
  // another the person switched to meanwhile.
  if (!(await stillShown(tab))) return null;
  const url = await chrome.tabs.captureVisibleTab(tab.windowId, { format: "jpeg", quality: 80 });
  if (!(await stillShown(tab))) return null;
  const bitmap = await createImageBitmap(await (await fetch(url)).blob());
  const cssWidth = Math.max(1, Math.round(Number(view?.width) || bitmap.width));
  const cssHeight = Math.max(1, Math.round(Number(view?.height) || bitmap.height));
  const width = Math.min(SHOT_WIDTH, cssWidth);
  const height = Math.max(1, Math.round((bitmap.height * width) / bitmap.width));
  const canvas = new OffscreenCanvas(width, height);
  const ctx = canvas.getContext("2d");
  ctx.drawImage(bitmap, 0, 0, width, height);
  bitmap.close();
  // Password, card and code fields are blacked out: what they typed there
  // never reaches the Executive.
  ctx.fillStyle = "#000";
  for (const box of OE.scaledMasks(masks, width / cssWidth)) ctx.fillRect(box.x, box.y, box.w, box.h);
  let data = "";
  for (const quality of [0.6, 0.4, 0.25]) {
    data = base64(await (await canvas.convertToBlob({ type: "image/jpeg", quality })).arrayBuffer());
    if (data.length <= SHOT_MAX_CHARS) break;
  }
  if (data.length > SHOT_MAX_CHARS) return null;
  // Too late: the look answered without it, and the page may have moved on
  // since, so it is never kept for a click on it.
  if (cut.on) return null;
  shots[tab.id] = { url: tab.url, width, height, cssWidth, cssHeight, at: sameView(at) };
  void chrome.storage.session.set({ shots });
  return { media_type: "image/jpeg", data, width, height };
}

// A point on the last screenshot of `tab`, as a point on its page, or why not.
async function pagePoint(tab, args) {
  await shotsRestored;
  const shot = shots[tab.id];
  const stale = { error: "Look at the page again first (browser_look): click_at goes by the latest screenshot, and the page may have changed since." };
  if (!shot || shot.url !== tab.url || !shot.at) return stale;
  // Scrolled or resized since (by the person too): the pixels no longer match.
  const now = await sendToPage(tab.id, { type: "view" }).catch(() => null);
  if (!now || sameView(now.view) !== shot.at) {
    forgetShot(tab.id);
    return stale;
  }
  const x = Number(args.x);
  const y = Number(args.y);
  if (!(x >= 0 && x < shot.width && y >= 0 && y < shot.height)) {
    return { error: `That point is off the screenshot (it is ${shot.width}x${shot.height}).` };
  }
  return { cx: (x * shot.cssWidth) / shot.width, cy: (y * shot.cssHeight) / shot.height };
}

const NOT_HERE =
  "That's Open Executive itself: there I can open pages (browser_show_page), look and point things out, but they press its buttons and type there. Point to what to press.";

// Steps that only read or show, so they may run on Open Executive itself.
const SHOWS = new Set(["look", "scroll", "point", "fields"]);

// Open an Open Executive page in the Open Executive tab the person is
// working in, in the page (so it never reloads). Whichever of their
// Open Executive tabs took the step (the extension's own window keeps one for
// workflows), it never brings up another window, unless they asked for a new
// one. With no Open Executive tab of theirs, it opens as a new tab in their
// window's Open Executive group.
async function showPage(relayTab, path, newWindow = false) {
  const where = OE.pagePath(path);
  if (!where) return { ok: false, error: "That isn't an Open Executive page path. Use a path like /knowledge." };
  if (!relayTab) return { ok: false, error: "The Open Executive tab isn't open." };
  const origin = OE.originOf(relayTab.url);
  const win = await personWindow();
  if (newWindow || !win) {
    // Asked for, or no window of theirs is open.
    const tabId = await newWindowTab(`${origin}${where}`);
    await waitLoaded(tabId);
    return { ok: true, done: true, path: where };
  }
  const tab = OE.workingTab(await chrome.tabs.query({}), origin, {
    ownWindowId: await ownWindowId(),
    focusedWindowId: win ? win.id : null,
  });
  if (!tab) {
    const made = await chrome.tabs.create({ url: `${origin}${where}`, active: true, windowId: win.id });
    await intoGroup(made).catch(() => undefined);
    await chrome.windows.update(win.id, { focused: true });
    await waitLoaded(made.id);
    return { ok: true, done: true, path: where };
  }
  await chrome.tabs.update(tab.id, { active: true });
  await chrome.windows.update(tab.windowId, { focused: true });
  const out = await sendToPage(tab.id, { type: "go", path: where });
  return out && typeof out === "object" ? out : { ok: false, error: "Open Executive didn't answer. Give them the link." };
}

// ---- Waiting on you: steps handed over to the person ----

// The open hand-overs, by tab: { [tabId]: { id, need, origin, start, signIn } }.
// `origin` is the Open Executive site to tell; `signIn` says the page was a
// sign-in form, so leaving it says Done by itself.
async function handovers() {
  const { handovers: saved } = await chrome.storage.session.get("handovers");
  return saved && typeof saved === "object" ? saved : {};
}

async function saveHandovers(all) {
  await chrome.storage.session.set({ handovers: all });
}

async function handOver(args, relayTab, own, side, origins, chat = "", late = { on: false }) {
  const id = String(args.id || "").slice(0, 64);
  const need = OE.squeeze(String(args.need || ""), 140);
  if (!/^[0-9a-f]{8,64}$/.test(id) || !need) return { ok: false, error: "Say what they need to do." };
  if (!relayTab) return { ok: false, error: "The Open Executive tab isn't open." };
  const tab = await targetTab(own, side, chat);
  if (!tab) return { ok: false, error: "No page is open to hand over. Open it first." };
  if (OE.onConnected(tab.url, origins)) {
    return { ok: false, error: "That's Open Executive itself: tell them in chat what to do there." };
  }
  if (OE.blockedUrl(tab.url)) return { ok: false, error: "That page can't be used by the extension." };
  // In front of them (a workflow's own window, un-minimized, focused),
  // unless the chat they are in asks it (`front: false`): the page stays where
  // it is, and the chat's ask brings it up when they want (hand_over_show).
  if (args.front !== false) await bringUp(tab);
  const form = await pageHasSignIn(tab.id).catch(() => null);
  // Answered "didn't finish" already: no bar for a hand-over the Executive has left.
  if (late.on) return { ok: false, error: "Too late." };
  const all = await handovers();
  all[tab.id] = {
    id,
    need,
    origin: OE.originOf(relayTab.url),
    start: String(tab.url || ""),
    signIn: Boolean(form && form.signIn),
  };
  await saveHandovers(all);
  await sendToPage(tab.id, { type: "handover_show", id, need }).catch(() => undefined);
  // The server takes the page's own Done only for a sign-in hand-over.
  return { ok: true, done: true, url: tab.url, title: tab.title, sign_in: all[tab.id].signIn };
}

async function bringUp(tab) {
  const win = await chrome.windows.get(tab.windowId);
  if (win.state === "minimized") await chrome.windows.update(win.id, { state: "normal" });
  await chrome.tabs.update(tab.id, { active: true });
  await chrome.windows.update(tab.windowId, { focused: true });
}

// A page handed over in a chat, brought up in front of them when they ask
// ("Open it in my browser" on the chat's ask), by its hand-over's id.
async function showHandover(args, origins) {
  const id = String(args.id || "").slice(0, 64);
  const all = await handovers();
  const tabId = Number(Object.keys(all).find((t) => all[t] && all[t].id === id));
  if (!id || !Number.isInteger(tabId)) return { ok: false, error: "That one already finished." };
  const tab = await chrome.tabs.get(tabId).catch(() => null);
  if (!tab) return { ok: false, error: "That page was closed." };
  if (OE.onConnected(tab.url, origins) || OE.blockedUrl(tab.url)) {
    return { ok: false, error: "That page can't be used by the extension." };
  }
  await bringUp(tab);
  return { ok: true, done: true };
}

// The chat's sign-in form for a page handed over to them: the sign-in boxes
// of the page it was handed over on (by its hand-over's id), and what they
// typed in that form into them. Only on that tab, while the hand-over is
// open, and only on the site the form showed.
async function handoverForm(action, args, origins, late = { on: false }) {
  const id = String(args.id || "").slice(0, 64);
  const all = await handovers();
  const tabId = Number(Object.keys(all).find((t) => all[t] && all[t].id === id));
  if (!id || !Number.isInteger(tabId)) return { ok: false, error: "That sign-in already finished." };
  const tab = await chrome.tabs.get(tabId).catch(() => null);
  if (!tab) return { ok: false, error: "That page was closed." };
  if (OE.onConnected(tab.url, origins) || OE.blockedUrl(tab.url)) {
    return { ok: false, error: "That page can't be used by the extension." };
  }
  if (action === "signin_fields") {
    const out = await pageFields(tab.id).catch(() => null);
    if (out && typeof out === "object") delete out.last;
    return out && typeof out === "object" ? out : { ok: false, error: "The page didn't answer." };
  }
  const site = String(args.site || "").toLowerCase().replace(/^www\./, "");
  if (!OE.sameSite(tab.url, site)) return { ok: false, error: "The page moved to another site. Look at it again." };
  await shotsRestored;
  forgetShot(tab.id);
  // Answered "didn't finish" already: the form said so, so nothing is typed late.
  if (late.on) return { ok: false, error: "Too late." };
  // Typed by the person, so not held as the Executive's typing on a mail site.
  const fill = { fields: Array.isArray(args.fields) ? args.fields : [], site, submit: args.submit === true, send_ok: true };
  // Boxes in a frame (a sign-in another site embeds): typed in that frame,
  // and only while it is still on the site it was when its boxes were read.
  const inFrame = await Promise.all(fill.fields.map((f) => frameOfRef(tab.id, f && f.ref)));
  const frame = inFrame[0];
  if (inFrame.some((f) => (f && f.frameId) !== (frame && frame.frameId))) {
    return { ok: false, error: "The sign-in boxes on the page changed. Look at it again." };
  }
  if (frame && !sameOwner(frame.url, tab.url)) {
    return { ok: false, error: "Those boxes aren't the page's own site's. Look at it again." };
  }
  const out = frame
    ? await sendToFrame(tab.id, frame.frameId, { type: "act", action: "fill", args: { ...fill, frame_site: hostOf(frame.url) } }).catch(() => null)
    : await sendToPage(tab.id, { type: "act", action: "fill", args: fill }).catch(() => null);
  return out && typeof out === "object" ? out : { ok: false, error: "The page didn't answer." };
}

// Done or Stop: the bar comes down and the Open Executive site hears it,
// through one of its tabs (it's signed in there).
async function finishHandover(tabId, outcome) {
  const all = await handovers();
  const entry = all[tabId];
  if (!entry) return { ok: true, gone: true };
  const tabs = await chrome.tabs.query({});
  const site = tabs.find((t) => entry.origin && OE.originOf(t.url) === entry.origin && OE.onConnected(t.url, [entry.origin]));
  if (!site) return { ok: false, error: "Open an Open Executive tab, then press it again." };
  const out = await sendToPage(site.id, { type: "handover_post", id: entry.id, outcome }).catch(() => null);
  if (!out || !out.ok) return { ok: false, error: (out && out.error) || "Open Executive didn't answer. Try again." };
  // Its own Done (a sign-in left) when nothing waits any more: the bar stays.
  if (out.kept) return { ok: true, kept: true };
  const now = await handovers();
  delete now[tabId];
  await saveHandovers(now);
  await chrome.tabs.sendMessage(tabId, { type: "handover_hide" }).catch(() => undefined);
  return { ok: true, carried_on: out.carried_on === true, on_card: out.on_card === true };
}

// Said Done or Stop somewhere else (its card): just take the bar down.
async function endHandover(id) {
  const all = await handovers();
  const tabId = Object.keys(all).find((k) => all[k].id === id);
  if (tabId === undefined) return { ok: true, done: true };
  delete all[tabId];
  await saveHandovers(all);
  await chrome.tabs.sendMessage(Number(tabId), { type: "handover_hide" }).catch(() => undefined);
  return { ok: true, done: true };
}

// A page loaded in a handed-over tab: the bar again, and Done by itself once
// a sign-in page has been left for one with no sign-in form.
chrome.tabs.onUpdated.addListener((tabId, info, tab) => {
  if (info.status !== "complete") return;
  void (async () => {
    const entry = (await handovers())[tabId];
    if (!entry) return;
    if (entry.signIn) {
      // A moment for the page to draw its form.
      await new Promise((ok) => setTimeout(ok, 1500));
      const form = await pageHasSignIn(tabId).catch(() => null);
      const now = await chrome.tabs.get(tabId).catch(() => tab);
      if (form && OE.pastSignIn(entry.start, now.url, Boolean(form.signIn))) {
        // Only a hint from the page: the server takes it only while the
        // Executive is still waiting for it.
        const out = await finishHandover(tabId, "auto");
        if (out.ok && !out.kept) return;
      }
    }
    if ((await handovers())[tabId]) {
      await sendToPage(tabId, { type: "handover_show", id: entry.id, need: entry.need }).catch(() => undefined);
    }
  })().catch(() => undefined);
});

// A handed-over tab closed: that's a Stop.
chrome.tabs.onRemoved.addListener((tabId) => {
  void handovers()
    .then((all) => (all[tabId] ? finishHandover(tabId, "stop") : null))
    .then(async () => {
      const all = await handovers();
      if (all[tabId]) {
        delete all[tabId];
        await saveHandovers(all);
      }
    })
    .catch(() => undefined);
});

async function run(step, relayTab, late = { on: false }) {
  const { action } = step;
  let args = step.args || {};
  const origins = await connectedOrigins();
  const own = args.window === "own";
  const side = !own && args.window === "side";
  // The chat a step comes from (never set on a workflow's): a tab picked in
  // another window is only for that chat's steps.
  const chat = typeof args.chat === "string" ? args.chat.slice(0, 100) : "";
  const NO_PAGE = "Nothing is open in its own window yet. Open a page first (browser_open_tab).";
  // A workflow run ended: the tabs it opened close.
  if (action === "close_run") {
    if (typeof args.run !== "string" || !args.run) return { ok: false, error: "Say which run." };
    return { ok: true, done: true, closed: await closeTabsOf(tidyKey({ run: args.run })) };
  }
  const key = tidyKey(args);
  await noteStep(key);
  if (action === "hand_over") return await handOver(args, relayTab, own, side, origins, chat, late);
  if (action === "hand_over_end") return await endHandover(String(args.id || ""));
  if (action === "signin_fields" || action === "signin_fill") return await handoverForm(action, args, origins, late);
  if (action === "hand_over_show") return await showHandover(args, origins);
  if (action === "tabs") {
    const tab = await targetTab(own, side, chat);
    // From a chat: every window, so a page it opened (or one they point to)
    // is found after they moved to another window.
    if (args.every_window === true) return { ok: true, tabs: await everyTab(tab, origins) };
    if (!tab) return { ok: false, error: own ? NO_PAGE : "No browser window is open." };
    let tabs = await chrome.tabs.query({ windowId: tab.windowId });
    if (own) tabs = tabs.filter((t) => !t.pinned && !onMessages(t.url) && !OE.onConnected(t.url, origins));
    return {
      ok: true,
      tabs: tabs.map((t) => ({
        id: t.id,
        title: OE.squeeze(t.title, 100),
        url: OE.squeeze(t.url, 200),
        active: t.active,
        open_executive: OE.onConnected(t.url, origins),
      })),
    };
  }
  if (action === "switch_tab") {
    const tab = await chrome.tabs.get(Number(args.tab_id)).catch(() => null);
    if (!tab) return { ok: false, error: "No tab with that id. List the tabs again." };
    const ownId = await ownWindowId();
    if (tab.windowId === ownId && (tab.pinned || onMessages(tab.url))) {
      return { ok: false, error: "No tab with that id. List the tabs again." };
    }
    if (own) {
      // The person's view stays where it is.
      if (tab.windowId !== ownId) {
        // Only a chat's step reaches their windows (a workflow keeps to its own).
        if (args.every_window !== true || !chat) return { ok: false, error: "No tab with that id. List the tabs again." };
        await pick(tab, "own", chat);
        // In front in its window (never focused), so a look can show it.
        await chrome.tabs.update(tab.id, { active: true });
        return { ok: true, done: true, url: tab.url, title: tab.title };
      }
      await pick(null, "", chat);
      await chrome.tabs.update(tab.id, { active: true });
      return { ok: true, done: true, url: tab.url, title: tab.title };
    }
    if (side && tab.windowId !== (await sideWindowId())) {
      // A tab in another window: the next steps go there, and the chat
      // keeps the focus.
      await pick(tab, "side", chat);
      await chrome.tabs.update(tab.id, { active: true });
      return { ok: true, done: true, url: tab.url, title: tab.title };
    }
    await pick(null, "", chat);
    await chrome.tabs.update(tab.id, { active: true });
    // In the window beside the chat, the chat keeps the focus.
    if (!(side && tab.windowId === (await sideWindowId()))) await chrome.windows.update(tab.windowId, { focused: true });
    return { ok: true, done: true, url: tab.url, title: tab.title };
  }
  if (action === "show_page") {
    if (own) return { ok: false, error: "Open Executive's own pages can't be opened in its own window." };
    return await showPage(relayTab, args.path, args.new_window === true);
  }
  if (action === "open_tab" || action === "navigate") await pick(null, "", chat);
  if (own && (action === "open_tab" || action === "navigate")) {
    if (!OE.openableUrl(args.url) || OE.onConnected(args.url, origins)) {
      return { ok: false, error: "That address can't be opened from here." };
    }
    if (args.hold === true) {
      return { ok: false, held: true, url: String(args.url).trim().slice(0, 2048) };
    }
    const current = await ownTab();
    let tabId;
    if (action === "open_tab" || !current) {
      const id = await ownWindowId();
      if (id === null) {
        const win = await makeOwnWindow(args.url.trim());
        tabId = win.tabs[0].id;
      } else {
        tabId = (await chrome.tabs.create({ url: args.url.trim(), active: true, windowId: id })).id;
      }
      await noteStep(key, tabId);
      await intoGroup(await chrome.tabs.get(tabId)).catch(() => undefined);
    } else {
      await chrome.tabs.update(current.id, { url: args.url.trim() });
      tabId = current.id;
      await shareTab(key, tabId);
    }
    await noteOpened(tabId);
    await waitLoaded(tabId);
    const tab = await chrome.tabs.get(tabId);
    return { ok: true, done: true, url: tab.url, title: tab.title };
  }
  if ((action === "open_tab" || action === "navigate") && relayTab && OE.onConnected(args.url, origins)) {
    // Its own pages open in its own tab, never a second copy of it.
    const u = new URL(String(args.url).trim());
    if (u.origin !== OE.originOf(relayTab.url)) return { ok: false, error: "That address can't be opened from here." };
    return await showPage(relayTab, u.pathname + u.search + u.hash, args.new_window === true);
  }
  if (action === "open_tab" || action === "navigate") {
    if (!OE.openableUrl(args.url) || OE.onConnected(args.url, origins)) {
      return { ok: false, error: "That address can't be opened from here." };
    }
    if (side && args.new_window !== true) {
      // From a chat: in the window beside it, never over the chat.
      const tabId = await oneAtATime(async () => {
        const there = await sideTab();
        if (!there) {
          const win = await makeSideWindow(args.url.trim());
          const id = win.tabs[0].id;
          await noteStep(key, id);
          await intoGroup(await chrome.tabs.get(id)).catch(() => undefined);
          return id;
        }
        if (action === "open_tab") {
          const made = await chrome.tabs.create({ url: args.url.trim(), active: true, windowId: there.windowId });
          await noteStep(key, made.id);
          await intoGroup(made).catch(() => undefined);
          return made.id;
        }
        await chrome.tabs.update(there.id, { url: args.url.trim() });
        await shareTab(key, there.id);
        return there.id;
      });
      await noteOpened(tabId);
      await waitLoaded(tabId);
      const tab = await chrome.tabs.get(tabId);
      return { ok: true, done: true, url: tab.url, title: tab.title };
    }
    const current = await targetTab();
    let tabId;
    if (!current || (action === "open_tab" && args.new_window === true)) {
      // Asked for, or no window of theirs is open.
      tabId = await newWindowTab(args.url.trim());
      await noteStep(key, tabId);
      // In its group like any tab it opens, so tidying can tell it from one they took over.
      await intoGroup(await chrome.tabs.get(tabId)).catch(() => undefined);
    } else if (action === "open_tab") {
      // A new tab in the window they are in, in its Open Executive group.
      const made = await chrome.tabs.create({ url: args.url.trim(), active: true, windowId: current.windowId });
      tabId = made.id;
      await noteStep(key, tabId);
      await intoGroup(made).catch(() => undefined);
    } else {
      if (OE.onConnected(current.url, origins)) return { ok: false, error: NOT_HERE };
      await chrome.tabs.update(current.id, { url: args.url.trim() });
      tabId = current.id;
    }
    await noteOpened(tabId);
    await waitLoaded(tabId);
    const tab = await chrome.tabs.get(tabId);
    return { ok: true, done: true, url: tab.url, title: tab.title };
  }
  const tab = await targetTab(own, side, chat);
  if (!tab) return { ok: false, error: own ? NO_PAGE : "No browser window is open." };
  if (OE.onConnected(tab.url, origins)) {
    // Only its own site, the one asking: never another connected company's.
    if (!SHOWS.has(action) || !relayTab || OE.originOf(tab.url) !== OE.originOf(relayTab.url)) {
      return { ok: false, error: NOT_HERE };
    }
  }
  if (OE.blockedUrl(tab.url)) {
    return { ok: false, error: "That page can't be used by the extension (a browser page or an extension store)." };
  }
  if (action === "click_at") {
    const at = await pagePoint(tab, args);
    if (at.error) return { ok: false, error: at.error };
    args = { ...args, cx: at.cx, cy: at.cy };
  }
  if (!SHOWS.has(action) && args.hold === true) {
    // Waits for their OK first (a workflow's step): only name what it would
    // act on, for the question they are asked. Nothing is clicked or typed.
    const named = await nameOnPage(tab.id, action, args).catch(() => null);
    const held = { ok: false, held: true, url: String(tab.url || "").slice(0, 2048) };
    if (named && typeof named.element === "string") held.element = named.element.slice(0, 200);
    return held;
  }
  if (!SHOWS.has(action)) {
    const stop = OE.sendingStop(tab.url, args);
    if (stop && !stop.sending_site) return stop;
    if (stop) {
      // Name what it would have acted on, for the card it waits on. The
      // page only names it: nothing is clicked or typed.
      const named = await nameOnPage(tab.id, action, args).catch(() => null);
      if (named && typeof named.element === "string") stop.element = named.element.slice(0, 200);
      return stop;
    }
  }
  // Typing into the page's sign-in boxes comes only through handoverForm
  // (the person's own chat form), never as one of the Executive's steps.
  if (action === "fill") return { ok: false, error: "Unknown step." };
  if (action !== "look" && action !== "point" && action !== "fields") {
    // Anything that can move or change the page makes the last screenshot
    // stale: a click on it needs a new look first.
    await shotsRestored;
    forgetShot(tab.id);
  }
  // Answered "didn't finish" already: the Executive has moved on, so a step
  // that got this far late does nothing on the page.
  if (late.on) return { ok: false, error: "Too late." };
  const out = await actOnPage(tab.id, action, args);
  if (!out || typeof out !== "object") return { ok: false, error: "The page didn't answer. Look again." };
  if (action === "look" && out.ok) await lookInFrames(tab.id, out).catch(() => undefined);
  delete out.last;
  delete out.frames;
  if (action === "look" && out.ok) {
    // What is on screen, beside the text: never stops the look.
    // A tab picked in another window may be in a minimized one (its own,
    // or theirs): lifted just for the capture, as for an ask from away.
    const lift = (own && args.shot === true) || (side && tab.windowId !== (await sideWindowId()));
    // A page Chrome is slow to draw answers without its picture rather than
    // holding the look past its time.
    const cut = { on: false };
    const shot = await within(
      (lift ? ownScreenshot(tab, out.view, cut) : screenshot(tab, out.view, cut)).catch(() => null),
      SHOT_MS,
    );
    if (!shot) cut.on = true;
    if (shot) out.screenshot = shot;
  }
  return out;
}

// Every step answers within this long, even one stuck in Chrome, so the tab
// asking for steps goes on asking (the server waits a little longer).
const STEP_MS = 40000;

// `start(late)` runs the step; once it has answered "didn't finish", `late.on`
// tells it not to act on the page any more.
function withinStepTime(start) {
  const late = { on: false };
  let timer;
  const cut = new Promise((done) => {
    timer = setTimeout(() => {
      late.on = true;
      done({ ok: false, error: "The browser didn't finish that step in time. Look at the page again before going on." });
    }, STEP_MS);
  });
  return Promise.race([start(late), cut]).finally(() => clearTimeout(timer));
}

chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  if (!msg || typeof msg !== "object") return false;
  if (sender.id !== chrome.runtime.id) return false;
  if (msg.type === "step") {
    // Only a connected Open Executive tab's relay hands out steps.
    (async () => {
      const origins = await connectedOrigins();
      if (!sender.tab || !OE.onConnected(sender.url || sender.tab.url, origins)) {
        return { ok: false, error: "Not from a connected Open Executive site." };
      }
      try {
        const out = await withinStepTime((late) => run(msg.step || {}, sender.tab, late));
        if (out && (out.held === true || out.sending_site === true)) {
          // Waits on a card: its page stays open for the OK.
          await noteStep(tidyKey((msg.step && msg.step.args) || {}), null, true).catch(() => undefined);
        }
        return out;
      } catch (e) {
        return { ok: false, error: `The browser couldn't do that (${String(e && e.message ? e.message : e).slice(0, 120)}).` };
      }
    })().then(reply);
    return true;
  }
  if (msg.type === "texts_state") {
    // Each connected Open Executive site says whether Texts is on there.
    (async () => {
      const origins = await connectedOrigins();
      const url = sender.url || (sender.tab && sender.tab.url);
      if (!sender.tab || !OE.onConnected(url, origins)) return { ok: false };
      await setTextsOn(OE.originOf(url), msg.on === true, origins);
      return { ok: true };
    })().then(reply, () => reply({ ok: false }));
    return true;
  }
  if (msg.type === "texts_press") {
    // Only the Google Messages tab a send is running in asks for its press.
    if (!sender.tab || !onMessages(sender.url || sender.tab.url)) return false;
    pressInTab(sender.tab, Number(msg.x), Number(msg.y))
      .then(reply, () => reply({ ok: false }));
    return true;
  }
  if (msg.type === "texts_seen") {
    // Only the Google Messages page says what Google Messages shows.
    if (!sender.tab || !onMessages(sender.url || sender.tab.url)) return false;
    const away = msg.elsewhere === true;
    const body = {
      paired: !away && msg.paired === true,
      items: !away && Array.isArray(msg.items) ? msg.items.slice(0, 100) : [],
    };
    // Nothing leaves the browser while Texts is off. A tab showing Use here
    // speaks only when no tab here is live, so it never undoes a live one.
    chrome.storage.local
      .get("textsOn")
      .then(async (got) => {
        if (got.textsOn !== true) return { ok: false, off: true };
        if (away && (await liveMessagesTab()).tab) return { ok: true };
        return passOnTexts(body);
      })
      .then(reply, () => reply({ ok: false }));
    return true;
  }
  if (msg.type === "text_send") {
    // Only a connected Open Executive tab hands out texts to send.
    (async () => {
      const origins = await connectedOrigins();
      if (!sender.tab || !OE.onConnected(sender.url || sender.tab.url, origins)) {
        return { ok: false, error: "Not from a connected Open Executive site." };
      }
      return await sendText(msg.send || {});
    })().then(reply, (e) => reply({ ok: false, error: String(e && e.message ? e.message : e).slice(0, 200) }));
    return true;
  }
  if (msg.type === "handover") {
    // Done or Stop on a hand-over's bar: only from the tab it was handed over in.
    (async () => {
      if (!sender.tab) return { ok: false };
      const entry = (await handovers())[sender.tab.id];
      if (!entry || entry.id !== msg.id) return { ok: true, gone: true };
      return await finishHandover(sender.tab.id, msg.outcome === "stop" ? "stop" : "done");
    })().then(reply, () => reply({ ok: false }));
    return true;
  }
  return false;
});

