// Open Executive browser extension: the script on every page.
//
// On a connected Open Executive site it is the relay: it asks the site for the
// next step the Executive wants done (signed in as the person, same origin),
// hands it to the background, and posts back what happened. On any page it
// does the steps the background sends it (look, click, type, pick, key,
// scroll). A step handed over to the person shows the "Waiting on you" bar
// until they press Done or Stop.

(function () {
  // In a frame inside a page (a sign-in box another site embeds), only the
  // steps run, each asked of that frame alone (`frame: true`); the relay,
  // texts and the hand-over bar belong to the page itself.
  const TOP = window.top === window;
  // A copy from before an update is cut off from the extension and does
  // nothing any more: the new one (injected on update) takes over.
  if (globalThis.__oeLoaded && globalThis.__oeAlive?.()) return;
  globalThis.__oeLoaded = true;
  globalThis.__oeAlive = () => {
    try {
      return Boolean(chrome.runtime?.id);
    } catch {
      return false;
    }
  };
  const OE = globalThis.OE;

  // ---- The relay (connected Open Executive sites only) ----

  const API = "/api/backend/browser";
  let relaying = false;

  // The popup's sites and any set by the browser's administrator.
  const connectedOrigins = () => OE.connectedOrigins();

  const pause = (ms) => new Promise((ok) => setTimeout(ok, ms));

  // Whether "Stay connected" is ticked, so Settings → Browser can say
  // whether their workflows can use this browser.
  async function stayParam() {
    try {
      const { stayConnected } = await chrome.storage.local.get("stayConnected");
      return stayConnected === false ? "0" : "1";
    } catch {
      return "1";
    }
  }

  async function relay() {
    if (relaying) return;
    relaying = true;
    let backoff = 1000;
    try {
      while (OE.onConnected(location.href, await connectedOrigins())) {
        let res;
        try {
          res = await fetch(`${API}/steps?wait=20&stay=${await stayParam()}`, { cache: "no-store", credentials: "same-origin" });
        } catch {
          await pause(backoff);
          backoff = Math.min(backoff * 2, 30000);
          continue;
        }
        if (!res.ok) {
          // Signed out, or not on the team: try again now and then.
          await pause(res.status === 401 || res.status === 403 ? 30000 : backoff);
          backoff = Math.min(backoff * 2, 30000);
          continue;
        }
        backoff = 1000;
        const { step } = await res.json().catch(() => ({ step: null }));
        if (!step || typeof step.id !== "string") continue;
        let result;
        try {
          result = await chrome.runtime.sendMessage({ type: "step", step });
        } catch {
          result = { ok: false, error: "The browser extension didn't answer. Ask them to reload this tab." };
        }
        await fetch(`${API}/steps/${encodeURIComponent(step.id)}`, {
          method: "POST",
          credentials: "same-origin",
          headers: { "content-type": "application/json" },
          body: JSON.stringify(result || { ok: false, error: "No answer from the browser." }),
        }).catch(() => undefined);
      }
    } finally {
      relaying = false;
    }
  }

  if (TOP) {
    chrome.storage.onChanged.addListener((changes) => {
      if (changes.origins) {
        void relay();
        void textsLoop();
      }
    });
    void relay();
  }

  // ---- Texts (connected Open Executive sites only) ----
  //
  // Asks the site for the next text to send (texts the person's Approvals
  // let go), has the background send it in Google Messages, and says how it
  // went. Also says whether the person has Texts on, so the background keeps
  // Google Messages open (``textsOn``).

  const TEXTS = "/api/backend/delegation/texts";
  let texting = false;

  async function textsLoop() {
    if (texting) return;
    texting = true;
    let backoff = 1000;
    try {
      while (OE.onConnected(location.href, await connectedOrigins())) {
        let res;
        try {
          res = await fetch(`${TEXTS}/next?wait=20`, { cache: "no-store", credentials: "same-origin" });
        } catch {
          await pause(backoff);
          backoff = Math.min(backoff * 2, 30000);
          continue;
        }
        if (!res.ok) {
          // Not here (texts off for the install), signed out, or not theirs.
          if (res.status === 404 || res.status === 403) await textsState(false);
          await pause(res.status === 401 || res.status === 403 || res.status === 404 ? 60000 : backoff);
          backoff = Math.min(backoff * 2, 30000);
          continue;
        }
        backoff = 1000;
        const body = await res.json().catch(() => ({}));
        const on = body.enabled === true;
        await textsState(on);
        if (!on) {
          await pause(60000);
          continue;
        }
        const send = body.send;
        if (!send || !Number.isInteger(send.id)) continue;
        let result;
        try {
          result = await chrome.runtime.sendMessage({ type: "text_send", send });
        } catch {
          result = { ok: false, unsure: true, error: "The browser extension didn't answer" };
        }
        const ok = Boolean(result && result.ok);
        const unsure = !ok && Boolean(result && result.unsure);
        await fetch(`${TEXTS}/sends/${send.id}`, {
          method: "POST",
          credentials: "same-origin",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({
            status: ok ? "sent" : unsure ? "unsure" : "failed",
            error: ok ? "" : String((result && result.error) || "No answer from the browser.").slice(0, 300),
            conversation: ok && typeof result.conversation === "string" ? result.conversation.slice(0, 300) : "",
          }),
        }).catch(() => undefined);
      }
    } finally {
      texting = false;
    }
  }
  if (TOP) void textsLoop();

  // Whether Texts is on for the person signed in on this site. The
  // background keeps one answer per site: on while any site says on.
  async function textsState(on) {
    try {
      await chrome.runtime.sendMessage({ type: "texts_state", on: on === true });
    } catch {
      // The background is starting: the next answer tells it.
    }
  }

  // What Google Messages shows, from the background: told to the site as
  // the person signed in here.
  async function postTexts(body) {
    if (!OE.onConnected(location.href, await connectedOrigins())) return { ok: false };
    try {
      const res = await fetch(`${TEXTS}/seen`, {
        method: "POST",
        credentials: "same-origin",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(body),
      });
      if (!res.ok) return { ok: false };
      // An install with Texts off for them answers enabled: false: try the next tab.
      const answer = await res.json().catch(() => ({}));
      return { ok: answer.enabled === true };
    } catch {
      return { ok: false };
    }
  }

  async function hello() {
    try {
      const res = await fetch(`${API}/hello`, { cache: "no-store", credentials: "same-origin" });
      if (res.status === 401) return { ok: false, signedOut: true };
      if (!res.ok) return { ok: false };
      const body = await res.json();
      if (typeof body.exec_name !== "string") return { ok: false };
      const protocol = Number.isInteger(body.protocol) ? body.protocol : null;
      return {
        ok: true,
        origin: OE.originOf(location.href),
        exec_name: OE.squeeze(body.exec_name, 40),
        first_name: OE.squeeze(body.first_name || "", 40),
        protocol,
      };
    } catch {
      return { ok: false };
    }
  }

  // ---- Doing steps on this page ----

  let refs = new Map();
  // A frame numbers its elements after the page's own and earlier frames'
  // (`base`), so one number names one element across the whole page.
  let refBase = 0;

  function visible(el) {
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return false;
    const s = getComputedStyle(el);
    return s.visibility !== "hidden" && s.display !== "none" && Number(s.opacity) > 0.05;
  }

  function attrs(el) {
    return {
      type: el.getAttribute("type"),
      autocomplete: el.getAttribute("autocomplete"),
      name: el.getAttribute("name"),
      id: el.id,
      ariaLabel: el.getAttribute("aria-label"),
      placeholder: el.getAttribute("placeholder"),
      label: el.labels ? Array.from(el.labels).map((l) => l.innerText).join(" ") : "",
    };
  }

  function labelOf(el) {
    const aria = el.getAttribute("aria-label");
    if (aria) return aria;
    const by = el.getAttribute("aria-labelledby");
    if (by) {
      const t = by.split(/\s+/).map((id) => (el.getRootNode()?.getElementById?.(id) || document.getElementById(id))?.innerText || "").join(" ").trim();
      if (t) return t;
    }
    if (el.labels && el.labels.length) return Array.from(el.labels).map((l) => l.innerText).join(" ");
    // A box inside a component: the component often carries the label. The
    // box's own placeholder comes first, as one component may hold several
    // boxes; a button in a component keeps its own text.
    const box = el.tagName === "INPUT" || el.tagName === "TEXTAREA";
    const host = box && el.getRootNode && el.getRootNode().host;
    const hostLabel = host && (host.getAttribute("label") || host.getAttribute("aria-label"));
    return (
      el.getAttribute("placeholder") ||
      hostLabel ||
      el.innerText ||
      el.getAttribute("title") ||
      el.getAttribute("alt") ||
      el.getAttribute("name") ||
      // A button's value is its label; a field's value is never one.
      (el.tagName === "INPUT" && ["submit", "button", "reset"].includes((el.getAttribute("type") || "").toLowerCase())
        ? el.value
        : "") ||
      ""
    );
  }

  /** What an element is and its label: the name a held step's card shows,
   * and what an approved step checks is still the element it acts on. */
  function nameOf(el) {
    const tag = el.tagName.toLowerCase();
    const role = el.getAttribute("role");
    const type = (el.getAttribute("type") || "").toLowerCase();
    let kind = role || tag;
    if (tag === "input") kind = type ? `${type} field` : "field";
    if (tag === "textarea") kind = "text box";
    if (tag === "a") kind = "link";
    if (el.isContentEditable && tag !== "input" && tag !== "textarea") kind = "editable text";
    return `${kind} ${JSON.stringify(OE.squeeze(labelOf(el), 80).replace(/\n/g, " "))}`;
  }

  function describe(el) {
    const tag = el.tagName.toLowerCase();
    const role = el.getAttribute("role");
    const type = (el.getAttribute("type") || "").toLowerCase();
    const parts = [nameOf(el)];
    if (OE.sensitiveField(attrs(el))) {
      parts.push("(sensitive: they fill this one)");
    } else if ((tag === "input" && !["checkbox", "radio", "submit", "button"].includes(type)) || tag === "textarea") {
      if (el.value && !el.readOnly) parts.push(`value=${JSON.stringify(OE.squeeze(el.value, 60))}`);
    }
    if (tag === "select") {
      const opt = el.options[el.selectedIndex];
      parts.push(`selected=${JSON.stringify(opt ? opt.text.trim() : "")}`);
      const list = Array.from(el.options).slice(0, 12).map((o) => o.text.trim());
      parts.push(`options=${JSON.stringify(list)}${el.options.length > 12 ? "…" : ""}`);
    }
    if (type === "checkbox" || type === "radio" || role === "checkbox" || role === "switch") {
      parts.push(el.checked || el.getAttribute("aria-checked") === "true" ? "checked" : "not checked");
    }
    if (el.disabled || el.getAttribute("aria-disabled") === "true") parts.push("disabled");
    if (tag === "a" && el.href) parts.push(`-> ${OE.squeeze(el.href, 100)}`);
    return parts.join(" ");
  }

  const INTERACTIVE = [
    "a[href]", "button", "input:not([type=hidden])", "select", "textarea", "summary",
    "[role=button]", "[role=link]", "[role=checkbox]", "[role=radio]", "[role=tab]", "[role=menuitem]",
    "[role=option]", "[role=combobox]", "[role=switch]", "[role=textbox]", "[contenteditable='']",
    "[contenteditable='true']",
  ].join(",");
  const MAX_ELEMENTS = 300;

  function look(base = 0) {
    refs = new Map();
    refBase = TOP ? 0 : Math.max(0, Number(base) || 0);
    const lines = [];
    let n = refBase;
    let more = false;
    for (const el of document.querySelectorAll(INTERACTIVE)) {
      if (!visible(el)) continue;
      if (n - refBase >= MAX_ELEMENTS) {
        more = true;
        break;
      }
      n += 1;
      refs.set(n, el);
      lines.push(`[${n}] ${describe(el)}`);
    }
    return {
      ok: true,
      url: location.href,
      title: document.title,
      text: OE.squeeze(document.body ? document.body.innerText : "", 12000),
      elements: lines.join("\n") + (more ? `\n(more below: scroll down and look again)` : ""),
      scrolled: Math.round((window.scrollY / Math.max(1, document.documentElement.scrollHeight - innerHeight)) * 100),
      // The last number given, for the next frame to number after.
      last: n,
      // Embedded parts big enough to hold something (a sign-in box), for the
      // background to read too.
      frames: TOP ? framesShown() : 0,
      // The visible area, so the background can map its screenshot to the page.
      view: viewNow(),
    };
  }

  // A page's sign-in fields: each one's number (a click on it puts the
  // cursor there), its label and its kind, never what is in it. Only the
  // fields of the form that holds a password or a sign-in code (OE.
  // signInFieldKind: a card or bank field is never one); for a password
  // outside any form, the fields around it. A server can then ask the person
  // for each one in its own form and type it in for them. Numbers a look
  // gave stay as they were: a field the last look didn't number gets the
  // next free one. `focused` is the number of the listed field the keyboard
  // types into now, null when it is elsewhere (another field, the address
  // bar), so a server types only once the cursor is really there.
  // How many embedded frames the page shows big enough to hold a box,
  // payment providers' left out (never read or typed in).
  function framesShown() {
    let n = 0;
    for (const el of OE.deepFind(document.documentElement, (x) => x.tagName === "IFRAME" || x.tagName === "FRAME", 50)) {
      if (OE.paymentFrame(el.src, el.title || el.name) || !visible(el)) continue;
      const r = el.getBoundingClientRect();
      if (r.width >= 80 && r.height >= 40) n += 1;
    }
    return n;
  }

  const TEXTLIKE = new Set(["", "text", "email", "tel", "password", "number"]);
  const MAX_FIELDS = 6;

  function refOf(el) {
    let last = refBase;
    for (const [n, known] of refs) {
      if (known === el) return n;
      if (n > last) last = n;
    }
    refs.set(last + 1, el);
    return last + 1;
  }

  function signInFields() {
    const inputs = [];
    // Inside components too: some sites keep their sign-in boxes in them.
    for (const el of OE.deepFind(document.documentElement, (x) => x.tagName === "INPUT", Infinity)) {
      if (el.disabled || el.readOnly || !visible(el)) continue;
      if (!TEXTLIKE.has(String(el.getAttribute("type") || "").toLowerCase())) continue;
      const kind = OE.signInFieldKind(attrs(el));
      const user = /\b(username|webauthn)\b/i.test(el.getAttribute("autocomplete") || "");
      if (kind) inputs.push({ el, kind, user });
    }
    const secrets = inputs.filter((f) => f.kind === "password" || f.kind === "code");
    // A sign-in that asks who you are first (the password comes next): its
    // email, phone or username box stands for the form.
    const anchors = secrets.length ? secrets : OE.signInAnchor(inputs);
    if (!anchors.length) return { fields: [], focused: null };
    // Its form, or for one outside any form the fields right around it.
    const all = inputs.map((f) => f.el);
    const areas = anchors.map((f) => f.el.form || OE.signInAreaOf(f.el, all, document.body)).filter(Boolean);
    // A box inside a component has no form (el.form stays null across a
    // shadow root), so a form around the components is an area like any box.
    const inArea = (el) => (el.form ? areas.includes(el.form) : areas.some((a) => OE.composedContains(a, el)));
    const picked = OE.pickSignInFields(inputs.filter((f) => inArea(f.el)), MAX_FIELDS);
    const typingIn = document.hasFocus() ? OE.deepActive(document) : null;
    const here = picked.find((f) => f.el === typingIn);
    return {
      fields: picked.map((f) => ({
        ref: refOf(f.el),
        label: OE.squeeze(labelOf(f.el), 60).replace(/\n/g, " "),
        kind: f.kind,
      })),
      focused: here ? refOf(here.el) : null,
    };
  }

  // What a step acts on: the focused element for a key, the element at a
  // point of the screenshot for click_at, else the one with that number.
  function targetOf(action, args) {
    if (action === "key") return OE.deepActive(document);
    if (action === "click_at") return elementAt(args.cx, args.cy);
    return element(args.ref);
  }

  // The viewport's size and scroll, in CSS pixels.
  function viewNow() {
    return { width: innerWidth, height: innerHeight, x: Math.round(scrollX), y: Math.round(scrollY) };
  }

  // The page's element at a point.
  function elementAt(x, y) {
    if (!Number.isFinite(x) || !Number.isFinite(y)) return null;
    // A page built of components keeps its controls inside their shadow
    // roots: the document only names the component, and a click on it
    // never reaches the button inside. Go down to the element itself.
    let el = document.elementFromPoint(x, y);
    while (el && el.shadowRoot) {
      const inner = el.shadowRoot.elementFromPoint(x, y);
      if (!inner || inner === el) break;
      el = inner;
    }
    return el;
  }

  function element(ref) {
    const el = refs.get(Number(ref));
    if (!el || !el.isConnected) return null;
    return el;
  }

  const GONE = { ok: false, error: "That element isn't on the page any more. Look again." };

  // What the person typed in the chat's sign-in form, into the page's own
  // sign-in boxes (each matched again by number, label and kind, so a page
  // that moved on gets nothing), then Enter. Only the person's own form
  // sends this, never the Executive's steps; what is typed isn't answered back.
  function fillSignIn(args) {
    // Checked again here: the tab may have moved to another site since.
    // A frame checks its own site (the one it had when its boxes were read);
    // the background has checked the page's.
    if (!OE.sameSite(location.href, TOP ? args.site : args.frame_site)) {
      return { now: { ok: false, error: "The page moved to another site. Look at it again." } };
    }
    const given = Array.isArray(args.fields) ? args.fields : [];
    const pairs = OE.matchSignInFields(given, signInFields().fields, MAX_FIELDS)
      .map((p) => ({ el: element(p.ref), value: p.value }));
    // Every box or none: a sign-in is never sent half filled.
    if (!given.length || given.length > MAX_FIELDS || pairs.length !== given.length || pairs.some((p) => !p.el)) {
      return { now: { ok: false, error: "The sign-in boxes on the page changed. Look at it again." } };
    }
    let last = null;
    let filled = 0;
    for (const { el, value } of pairs) {
      el.focus();
      setValue(el, value);
      last = el;
      filled += 1;
    }
    if (!filled) return { now: { ok: false, error: "The sign-in boxes on the page changed. Look at it again." } };
    const done = { ok: true, done: true, filled };
    return args.submit === true ? { now: done, after: () => sendForm(last) } : { now: done };
  }

  // Send what was typed in a sign-in box: Enter for a box its form owns. A box
  // inside a component often has no form, and Enter does nothing there: the
  // nearest box around it (a few levels up) with a button that sends it, else
  // Enter for the component to hear. A button with a written type="submit"
  // first (a bare <button> counts as submit in HTML, so a "Show password" eye
  // would too), else one that says it signs in; never one that signs in
  // another way ("Continue with Google", "Use a passkey") or does something
  // else ("Show", "Forgot password?", "Back").
  function sendForm(el) {
    if (el.form) {
      pressEnter(el);
      return;
    }
    const other = /\b(with|google|apple|microsoft|facebook|passkey|sso|single sign|show|hide|forgot|reset|back|cancel|shop|shopping|cart|checkout|resend|send (a )?new|sign ?up|register|create)\b/i;
    const says = (b) => /sign in|log ?in|continue|next|submit|verify/i.test(labelOf(b)) && !other.test(labelOf(b));
    const sends = (b) => b.getAttribute("type") === "submit" && !other.test(labelOf(b));
    // Never a button of some other form on the page (a search box, a newsletter).
    const buttons = (box) => OE.deepFind(box, (x) => x.matches("button, input[type=submit], [role=button]") && !x.form && visible(x), 50);
    let box = OE.composedParent(el);
    for (let depth = 0; box && box !== document.body && depth < 6; depth += 1) {
      const all = buttons(box);
      // A button that only says it signs in counts near the box (four levels).
      const go = all.find(sends) || (depth < 4 ? all.find(says) : undefined);
      if (go) {
        // A component may enable its button only once it re-renders with
        // what was typed: wait a moment, and press Enter if it still can't.
        const off = () => go.disabled === true || go.getAttribute("aria-disabled") === "true";
        if (off()) setTimeout(() => (off() ? pressEnter(el) : click(go)), 300);
        else click(go);
        return;
      }
      box = OE.composedParent(box);
    }
    pressEnter(el);
  }

  function setValue(el, text) {
    const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
    if (setter) setter.call(el, text);
    else el.value = text;
    // composed: a box inside a component is heard outside it, as typing is.
    el.dispatchEvent(new Event("input", { bubbles: true, composed: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function pressEnter(el) {
    const opts = { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true, composed: true };
    const go = el.dispatchEvent(new KeyboardEvent("keydown", opts));
    el.dispatchEvent(new KeyboardEvent("keypress", opts));
    el.dispatchEvent(new KeyboardEvent("keyup", opts));
    // Only a box the form owns is sent here, as the browser does for a key a
    // person presses. A box inside a component has no form of its own: the
    // component hears Enter (composed) and sends the form itself, so sending
    // it here too would send it twice.
    if (go && el.form && el.tagName === "INPUT") el.form.requestSubmit();
  }

  function click(el) {
    el.scrollIntoView({ block: "center", inline: "center" });
    const r = el.getBoundingClientRect();
    const at = { bubbles: true, cancelable: true, composed: true, clientX: r.left + r.width / 2, clientY: r.top + r.height / 2, view: window };
    el.dispatchEvent(new PointerEvent("pointerdown", at));
    el.dispatchEvent(new MouseEvent("mousedown", at));
    if (typeof el.focus === "function") el.focus({ preventScroll: true });
    el.dispatchEvent(new PointerEvent("pointerup", at));
    el.dispatchEvent(new MouseEvent("mouseup", at));
    el.click();
  }

  // A click at a point of the page, on the element there.
  function clickAt(el, x, y) {
    // composed: the click is heard outside the component it lands in, as a person's is.
    const at = { bubbles: true, cancelable: true, composed: true, clientX: x, clientY: y, view: window };
    el.dispatchEvent(new PointerEvent("pointerdown", at));
    el.dispatchEvent(new MouseEvent("mousedown", at));
    if (typeof el.focus === "function") el.focus({ preventScroll: true });
    el.dispatchEvent(new PointerEvent("pointerup", at));
    el.dispatchEvent(new MouseEvent("mouseup", at));
    el.dispatchEvent(new MouseEvent("click", at));
  }

  // Steps that may leave the page answer first, then act: the page may be
  // gone before an answer could be sent.
  function act(msg) {
    const { action, args = {} } = msg;
    if (action === "look") return { now: look(args.base) };
    if (action === "fields") {
      // A frame numbers in the block the background gave it.
      const base = Math.max(0, Number(args.base) || 0);
      if (!TOP && refBase !== base) {
        refs = new Map();
        refBase = base;
      }
      const found = signInFields();
      let last = refBase;
      for (const n of refs.keys()) last = Math.max(last, n);
      return { now: { ok: true, url: location.href, ...found, last } };
    }
    if (action === "fill") return fillSignIn(args);
    if (action === "scroll") {
      if (args.ref != null) {
        const el = element(args.ref);
        if (!el) return { now: GONE };
        el.scrollIntoView({ block: "center" });
      } else {
        window.scrollBy({ top: (args.direction === "up" ? -1 : 1) * innerHeight * 0.8 });
      }
      return { now: { ok: true, done: true } };
    }
    if (action === "key") {
      const el = OE.deepActive(document) || document.body;
      // The cursor is in an embedded frame: the background sends the key there
      // (from a frame, the page itself asks which frame has it).
      if (el.tagName === "IFRAME" || el.tagName === "FRAME") {
        return { now: TOP ? { ok: false, in_frame: true, frame_src: String(el.src || "") } : { ok: false, error: "Click the box first, then press the key." } };
      }
      if (args.key === "Enter") return { now: { ok: true, done: true }, after: () => pressEnter(el) };
      if (args.key === "Backspace" && (el.tagName === "INPUT" || el.tagName === "TEXTAREA")) {
        if (OE.sensitiveField(attrs(el))) return { now: { ok: false, error: "That's a sensitive field. Ask them to do it." } };
        setValue(el, String(el.value || "").slice(0, -1));
        return { now: { ok: true, done: true } };
      }
      if (args.key === "Tab") {
        // In page order, boxes inside components too, as a person's Tab goes.
        const all = OE.deepFind(document.documentElement, (x) => x.matches(INTERACTIVE) && visible(x), Infinity);
        const i = all.indexOf(el);
        all[(i + 1) % Math.max(1, all.length)]?.focus();
        return { now: { ok: true, done: true } };
      }
      const opts = { key: args.key, code: args.key, bubbles: true, cancelable: true, composed: true };
      el.dispatchEvent(new KeyboardEvent("keydown", opts));
      el.dispatchEvent(new KeyboardEvent("keyup", opts));
      return { now: { ok: true, done: true } };
    }
    if (action === "click_at") {
      const at = elementAt(args.cx, args.cy);
      if (!at || at === document.documentElement || at === document.body) {
        return { now: { ok: false, error: "Nothing to click there. Look again." } };
      }
      if (at.tagName === "IFRAME" || at.tagName === "FRAME") {
        return { now: { ok: false, error: "That's inside an embedded part of the page: look again and use its numbered element there." } };
      }
      return {
        now: { ok: true, done: true, clicked: OE.squeeze(labelOf(at), 80) },
        after: () => clickAt(at, args.cx, args.cy),
      };
    }
    const el = element(args.ref);
    if (!el) return { now: GONE };
    if (action === "point") {
      point(el);
      return { now: { ok: true, done: true, pointed: OE.squeeze(labelOf(el), 80) } };
    }
    if (action === "click") {
      return { now: { ok: true, done: true, clicked: OE.squeeze(labelOf(el), 80) }, after: () => click(el) };
    }
    if (action === "type") {
      if (OE.sensitiveField(attrs(el))) {
        return { now: { ok: false, error: "That's a password, card or similar field. Ask them to fill it in themselves." } };
      }
      const text = String(args.text || "");
      el.scrollIntoView({ block: "center" });
      el.focus();
      if (el.tagName === "INPUT" || el.tagName === "TEXTAREA") {
        setValue(el, text);
      } else if (el.isContentEditable) {
        document.execCommand("selectAll", false);
        document.execCommand("insertText", false, text);
      } else {
        return { now: { ok: false, error: "That isn't a field you can type in. Look again for the field." } };
      }
      if (args.submit) return { now: { ok: true, done: true }, after: () => pressEnter(el) };
      return { now: { ok: true, done: true } };
    }
    if (action === "select") {
      if (el.tagName !== "SELECT") {
        return { now: { ok: false, error: "That isn't a plain dropdown. Click it, look, then click the option." } };
      }
      const i = OE.pickOption(Array.from(el.options).map((o) => o.text), args.option);
      if (i < 0) return { now: { ok: false, error: "No option with that text. Look at its options again." } };
      el.selectedIndex = i;
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
      return { now: { ok: true, done: true, picked: el.options[i].text.trim() } };
    }
    return { now: { ok: false, error: "Unknown step." } };
  }

  // ---- Pointing something out ----

  let ring = null;
  let ringTimer = 0;

  // A ring around `el` for a few seconds, so the person sees what's meant.
  function point(el) {
    el.scrollIntoView({ block: "center", behavior: "smooth" });
    ring?.remove();
    const host = document.createElement("div");
    host.style.cssText = "all:initial;position:fixed;z-index:2147483646;pointer-events:none;";
    const root = host.attachShadow({ mode: "closed" });
    root.innerHTML = `
      <style>
        .r{position:fixed;border:3px solid #14b8a6;border-radius:10px;box-shadow:0 0 0 6px rgba(20,184,166,.25);
           transition:all .2s ease;animation:p 1s ease-in-out infinite;}
        @keyframes p{50%{box-shadow:0 0 0 12px rgba(20,184,166,.12);}}
      </style><div class="r"></div>`;
    const box = root.querySelector(".r");
    const place = () => {
      const r = el.getBoundingClientRect();
      box.style.left = `${r.left - 6}px`;
      box.style.top = `${r.top - 6}px`;
      box.style.width = `${r.width + 12}px`;
      box.style.height = `${r.height + 12}px`;
    };
    place();
    document.documentElement.appendChild(host);
    ring = host;
    const follow = setInterval(place, 100);
    clearTimeout(ringTimer);
    ringTimer = setTimeout(() => {
      clearInterval(follow);
      host.remove();
      if (ring === host) ring = null;
    }, POINT_MS);
  }

  const POINT_MS = 6000;

  // ---- Opening an Open Executive page (its own tab only) ----

  // The page opens it in place (so whatever runs in this tab never
  // reloads) and says so; no answer means this page can't.
  function goTo(path) {
    return new Promise((done) => {
      const timer = setTimeout(() => finish({ ok: false, error: "Open Executive couldn't open that page here. Give them the link instead." }), 2500);
      function finish(out) {
        clearTimeout(timer);
        window.removeEventListener("message", heard);
        done(out);
      }
      function heard(e) {
        if (e.source !== window || e.origin !== location.origin) return;
        const d = e.data;
        if (!d || d.__oe !== "went" || d.path !== path) return;
        finish(d.ok ? { ok: true, done: true, path, title: OE.squeeze(document.title, 100) } : { ok: false, error: "There's no page there. Look up the right one." });
      }
      window.addEventListener("message", heard);
      window.postMessage({ __oe: "go", path }, location.origin);
    });
  }

  /** Where the password, card and code fields (and payment providers'
   * frames) are on screen, in CSS pixels: never shown in a screenshot. */
  function masks() {
    const out = [];
    const add = (el) => {
      const r = el.getBoundingClientRect();
      if (r.width < 1 || r.height < 1 || r.bottom < 0 || r.right < 0) return;
      if (r.top > innerHeight || r.left > innerWidth) return;
      out.push({ x: r.left - 2, y: r.top - 2, w: r.width + 4, h: r.height + 4 });
    };
    // Inside components too, as the sign-in list finds them.
    // No cap: a mask must reach every field, however long the page.
    for (const el of OE.deepFind(document.documentElement, (x) => x.tagName === "INPUT" || x.tagName === "TEXTAREA", Infinity)) {
      if (OE.sensitiveField(attrs(el))) add(el);
    }
    for (const el of OE.deepFind(document.documentElement, (x) => x.tagName === "IFRAME", Infinity)) {
      if (OE.paymentFrame(el.src, el.title || el.name)) add(el);
    }
    return out.slice(0, 200);
  }

  /** The page's frames on screen, in CSS pixels, with the address each was
   * given: the background blacks out one whose page shows a password, card
   * or code box. */
  function frameBoxes() {
    const out = [];
    for (const el of OE.deepFind(document.documentElement, (x) => x.tagName === "IFRAME" || x.tagName === "FRAME", Infinity)) {
      const r = el.getBoundingClientRect();
      if (r.width < 1 || r.height < 1 || r.bottom < 0 || r.right < 0) continue;
      if (r.top > innerHeight || r.left > innerWidth) continue;
      out.push({ x: r.left - 2, y: r.top - 2, w: r.width + 4, h: r.height + 4, src: String(el.src || "") });
    }
    return out.slice(0, 200);
  }

  // ---- Waiting on you: a step handed over to the person ----

  /** Whether a sign-in form is on the page now (a password, a code, an
   * account name a sign-in asks for first). */
  function hasSignIn() {
    for (const el of OE.deepFind(document.documentElement, (x) => x.tagName === "INPUT", Infinity)) {
      if (String(el.getAttribute("type") || "").toLowerCase() === "hidden") continue;
      if (visible(el) && OE.signInField(attrs(el))) return true;
    }
    return false;
  }

  let handBar = null;

  function hideHandBar() {
    handBar?.remove();
    handBar = null;
  }

  /** The bar that stays until they press Done or Stop: what the Executive
   * is waiting on them for. `need` is shown as text, never as markup. */
  function showHandBar(id, need) {
    hideHandBar();
    const host = document.createElement("div");
    host.style.cssText = "all:initial;position:fixed;top:0;left:0;right:0;z-index:2147483647;";
    const root = host.attachShadow({ mode: "closed" });
    const style = document.createElement("style");
    style.textContent = `
      .b{display:flex;flex-wrap:wrap;align-items:center;justify-content:center;gap:10px;padding:8px 12px;
         background:#b45309;color:#fff;font:600 14px/1.4 system-ui,sans-serif;}
      .t{max-width:70vw;}
      .n{font-weight:400;opacity:.9;}
      button{all:unset;cursor:pointer;border-radius:999px;padding:5px 16px;font:600 13px system-ui,sans-serif;}
      .done{background:#fff;color:#7c2d12;}
      .stop{background:transparent;color:#fff;border:1px solid rgba(255,255,255,.7);}`;
    const box = document.createElement("div");
    box.className = "b";
    box.setAttribute("role", "status");
    const text = document.createElement("span");
    text.className = "t";
    text.textContent = `Waiting on you: ${OE.squeeze(need, 140)}`;
    const note = document.createElement("span");
    note.className = "n";
    note.textContent = "Press Done when you've finished.";
    const done = document.createElement("button");
    done.type = "button";
    done.className = "done";
    done.textContent = "Done";
    const stop = document.createElement("button");
    stop.type = "button";
    stop.className = "stop";
    stop.textContent = "Stop";
    const send = (outcome) => {
      done.disabled = stop.disabled = true;
      note.textContent = outcome === "done" ? "Carrying on…" : "Stopping…";
      void chrome.runtime
        .sendMessage({ type: "handover", id, outcome })
        .catch(() => ({ ok: false }))
        .then((out) => {
          if (out && out.ok && out.on_card) {
            // The Executive stopped waiting: it carries on from the card,
            // where they see what it will do.
            done.remove();
            stop.remove();
            note.textContent = "Thanks. Press Done on the card in Open Executive to carry on.";
            setTimeout(hideHandBar, 8000);
            return;
          }
          if (out && out.ok) {
            hideHandBar();
            return;
          }
          done.disabled = stop.disabled = false;
          note.textContent =
            (out && out.error) || "Open Executive didn't answer. Keep an Open Executive tab open and try again.";
        });
    };
    done.addEventListener("click", () => send("done"));
    stop.addEventListener("click", () => send("stop"));
    box.append(text, note, done, stop);
    root.append(style, box);
    handBar = host;
    document.documentElement.appendChild(host);
  }

  /** On the Open Executive site: tell it they pressed Done or Stop. */
  async function postHandover(id, outcome) {
    try {
      const res = await fetch(`${API}/hand-over/${encodeURIComponent(id)}`, {
        method: "POST",
        credentials: "same-origin",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ outcome }),
      });
      if (res.status === 404) return { ok: true, gone: true };
      if (!res.ok) return { ok: false, error: "Open Executive couldn't take that. Try again." };
      const body = await res.json().catch(() => ({}));
      return { ok: true, carried_on: body.carried_on === true, kept: body.kept === true, on_card: body.on_card === true };
    } catch {
      return { ok: false, error: "Open Executive didn't answer. Try again." };
    }
  }

  chrome.runtime.onMessage.addListener((msg, _sender, reply) => {
    // A frame answers only what is asked of it alone, and only steps: a
    // message to the whole tab is the page's to answer.
    if (TOP ? msg && msg.frame === true : !msg || msg.frame !== true || !["act", "name", "signin", "focus"].includes(msg.type)) {
      return false;
    }
    if (msg.type === "focus") {
      // Only the background asks: whether the cursor is in this frame.
      if (_sender.id !== chrome.runtime.id || _sender.tab) return false;
      const at = OE.deepActive(document);
      const onFrame = Boolean(at && (at.tagName === "IFRAME" || at.tagName === "FRAME"));
      reply({ focused: document.hasFocus(), on_frame: onFrame, frame_src: onFrame ? String(at.src || "") : "" });
      return false;
    }
    if (msg && msg.type === "texts_post") {
      if (_sender.id !== chrome.runtime.id || _sender.tab) return false;
      postTexts(msg.body || {}).then(reply, () => reply({ ok: false }));
      return true;
    }
    if (!msg || typeof msg !== "object") return false;
    if (msg.type === "hello") {
      void hello().then(reply);
      return true;
    }
    if (msg.type === "signin") {
      // Only the background asks: whether a sign-in form is on the page.
      if (_sender.id !== chrome.runtime.id || _sender.tab) return false;
      reply({ signIn: hasSignIn() });
      return false;
    }
    if (msg.type === "handover_show" || msg.type === "handover_hide") {
      if (_sender.id !== chrome.runtime.id || _sender.tab) return false;
      if (msg.type === "handover_show") showHandBar(String(msg.id || ""), String(msg.need || ""));
      else hideHandBar();
      reply({ ok: true });
      return false;
    }
    if (msg.type === "handover_post") {
      // Only the background asks, and only on a connected Open Executive site.
      if (_sender.id !== chrome.runtime.id || _sender.tab) return false;
      void (async () => {
        if (!OE.onConnected(location.href, await connectedOrigins())) return { ok: false };
        const outcome = msg.outcome === "stop" ? "stop" : msg.outcome === "auto" ? "auto" : "done";
        return postHandover(String(msg.id || ""), outcome);
      })().then(reply);
      return true;
    }
    if (msg.type === "go") {
      if (_sender.id !== chrome.runtime.id || _sender.tab) return false;
      void (async () => {
        if (!OE.onConnected(location.href, await connectedOrigins())) {
          return { ok: false, error: "That isn't the Open Executive tab." };
        }
        return goTo(String(msg.path || ""));
      })().then(reply);
      return true;
    }
    if (msg.type === "snap") {
      // Only the background asks, before a screenshot.
      if (_sender.id !== chrome.runtime.id || _sender.tab) return false;
      // A frame for the page to settle before the screenshot, and
      // where its password, card and code fields are, for the background to
      // black out in the picture. A page Chrome isn't drawing (a window
      // behind others, a locked screen) gets no frame: it answers anyway.
      let answered = false;
      const answer = () => {
        if (answered) return;
        answered = true;
        reply({ ok: true, view: viewNow(), masks: msg.masks ? masks() : [], frames: msg.masks ? frameBoxes() : [] });
      };
      requestAnimationFrame(() => setTimeout(answer, 30));
      setTimeout(answer, 300);
      return true;
    }
    if (msg.type === "view") {
      // Only the background asks: where the page is now, to tell whether
      // the last screenshot still matches it.
      if (_sender.id !== chrome.runtime.id || _sender.tab) return false;
      reply({ ok: true, view: viewNow() });
      return false;
    }
    if (msg.type === "name") {
      // Only the background asks: what a held step would act on, by name.
      if (_sender.id !== chrome.runtime.id || _sender.tab) return false;
      const target = targetOf(msg.action, msg.args || {});
      // The cursor is in an embedded frame: the background names it there.
      if (TOP && msg.action === "key" && target && (target.tagName === "IFRAME" || target.tagName === "FRAME")) {
        reply({ element: null, in_frame: true, frame_src: String(target.src || "") });
        return false;
      }
      reply({ element: target && target !== document.body ? nameOf(target) : null });
      return false;
    }
    if (msg.type !== "act") return false;
    // Only the background hands out steps.
    if (_sender.id !== chrome.runtime.id || _sender.tab) return false;
    void (async () => {
      // Checked again here: the tab may have moved on since the background looked.
      const here = location.href;
      const shows = msg.action === "look" || msg.action === "scroll" || msg.action === "point" || msg.action === "fields";
      if (!shows && OE.onConnected(here, await connectedOrigins())) {
        return { now: { ok: false, error: "That's Open Executive itself: point to what to press, and they press it." } };
      }
      if (OE.blockedUrl(here)) return { now: { ok: false, error: "That page can't be used by the extension." } };
      if (!shows) {
        const stop = OE.sendingStop(here, msg.args);
        if (stop) return { now: stop };
        // A step approved on a card acts only on the element it was approved for.
        const expected = (msg.args || {}).element;
        if (typeof expected === "string" && expected) {
          const target = targetOf(msg.action, msg.args || {});
          // A key for a box in a frame: that frame checks it.
          if (TOP && msg.action === "key" && target && (target.tagName === "IFRAME" || target.tagName === "FRAME")) {
            return { now: { ok: false, in_frame: true, frame_src: String(target.src || "") } };
          }
          if (!target || nameOf(target) !== expected) {
            return { now: { ok: false, error: "The page changed since this was approved. Look again." } };
          }
        }
      }
      try {
        return act(msg);
      } catch (e) {
        return { now: { ok: false, error: `That didn't work on this page (${String(e && e.message ? e.message : e).slice(0, 120)}).` } };
      }
    })().then((out) => {
      reply(out.now);
      if (out.after) {
        setTimeout(() => {
          try {
            out.after();
          } catch {
            // Already answered; the next look shows what happened.
          }
        }, 0);
      }
    });
    return true;
  });
})();
