/* App shell: the phone menu button, the print button and the cycle builder's steps (the mock's tab behaviour).
   No network, no inline handlers (CSP, W5). The chosen step is kept per page in sessionStorage, so the list buttons
   (which post the form) return to the same step. */
(function () {
  // Theme: "light" | "dark" | "auto" (follow the OS). Kept in localStorage. This block runs first and the script tag is
  // not deferred, so data-theme is set before the first paint (no flash); CSP forbids an inline script.
  var mq = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
  function savedTheme() {
    try { var t = localStorage.getItem("sv-theme"); return t === "light" || t === "dark" ? t : "auto"; } catch (e) { return "auto"; }
  }
  function applyTheme(mode) {
    var dark = mode === "dark" || (mode === "auto" && !!mq && mq.matches);
    document.documentElement.setAttribute("data-theme", dark ? "dark" : "light");
    all("[data-theme-set]").forEach(function (b) {
      var on = b.getAttribute("data-theme-set") === mode;
      b.classList.toggle("on", on);
      b.setAttribute("aria-pressed", on ? "true" : "false");
    });
  }
  function setTheme(mode) {
    try { if (mode === "auto") localStorage.removeItem("sv-theme"); else localStorage.setItem("sv-theme", mode); } catch (e) { /* private mode: not remembered */ }
    applyTheme(mode);
  }
  function all(sel, ctx) { return Array.prototype.slice.call((ctx || document).querySelectorAll(sel)); }
  applyTheme(savedTheme());
  if (mq && mq.addEventListener) mq.addEventListener("change", function () { applyTheme(savedTheme()); });

  // Leaving with typed but unsent values asks first; sending that very form does not.
  function warnOnLeave(form, dirty) {
    if (!window.addEventListener) return;
    var sending = false;
    form.addEventListener("submit", function () { sending = true; });
    window.addEventListener("beforeunload", function (e) {
      if (sending || !dirty()) return;
      e.preventDefault();
      e.returnValue = "";
    });
  }

  // A page script or one of its imports did not load (a busy proxy, a lost connection): say so and load the page again,
  // up to 3 times. Files that did arrive are cached, so each try asks for fewer. Never reloads over typed values, and
  // never a page that answered a POST (data-posted): loading it again would send the command again. The count starts over
  // only when the whole page has loaded: one script that arrived says nothing about the next one.
  var RETRIES = 3, RETRY_MS = 3000;
  var EN = !!document.documentElement && document.documentElement.lang === "en";
  var RELOADING = EN ? "The page did not load completely. Loading it again…"
    : "Сторінка завантажилася не повністю. Завантажуємо ще раз…";
  var BROKEN = EN ? "The page did not load completely, so the buttons do not work. Wait a minute and refresh the page."
    : "Сторінка завантажилася не повністю, тому кнопки не працюють. Зачекайте хвилину й оновіть сторінку.";
  var POSTED = EN ? "The page did not load completely, so some buttons do not work. Do not refresh it: open the page again with a link."
    : "Сторінка завантажилася не повністю, тому частина кнопок не працює. Не оновлюйте її: відкрийте сторінку ще раз за посиланням.";
  function watchScripts() {
    if (!document.addEventListener) return;
    var typed = false, failed = false, key = "sv-reload:" + window.location.pathname;
    var posted = !!document.documentElement && document.documentElement.getAttribute("data-posted") !== null;
    function count(n) {
      try {
        if (n === undefined) return Number(sessionStorage.getItem(key)) || 0;
        if (n) sessionStorage.setItem(key, String(n)); else sessionStorage.removeItem(key);
        return n;
      } catch (e) { return RETRIES; } // no storage: no way to count, so no automatic reload
    }
    function isModule(ev) { return !!ev.target && ev.target.tagName === "SCRIPT" && ev.target.type === "module"; }
    function show(text) {
      var box = document.getElementById("load-failed"), page = document.querySelector("main.page");
      if (!box) {
        if (!page) return;
        box = document.createElement("div");
        box.id = "load-failed"; box.className = "note bad"; box.setAttribute("role", "alert");
        page.insertBefore(box, page.firstChild);
      }
      box.textContent = text;
    }
    function recover() {
      var again = !posted && count() < RETRIES && !typed;
      show(again ? RELOADING : posted ? POSTED : BROKEN);
      if (!again) return;
      window.setTimeout(function () {
        if (typed) { recover(); return; }
        count(count() + 1);
        window.location.reload();
      }, RETRY_MS);
    }
    document.addEventListener("input", function () { typed = true; }, true);
    document.addEventListener("error", function (ev) { // capture: resource errors do not bubble
      if (failed || !isModule(ev)) return;
      failed = true;
      if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", recover); else recover();
    }, true);
    // the window's load comes after every script of the page has either run or failed
    if (window.addEventListener) window.addEventListener("load", function () { if (!failed) count(0); });
  }
  watchScripts();

  // Kept copies of sent answers and drafts of unsent ones (answer_form.js). A signed-in page names the signed-in
  // person's open cycles and their deadlines (<meta name="sv-open">, above this script): their copy or draft of any
  // other cycle is dropped, and a moved deadline replaces the one in it. Every page also drops one whose deadline has
  // passed. An entry's stored name says nothing about its cycle, role or rated person (storedName below); one an
  // earlier version left under a plain name is tidied here at once and renamed right after.
  function openCycles() {
    var meta = document.querySelector('meta[name="sv-open"]');
    var open = meta && JSON.parse(meta.getAttribute("data-kept-open"));
    return open && { rh: meta.getAttribute("data-rh"), cycles: open };
  }
  // The entry under `k` (parsed as `st`) takes its cycle's deadline `until`, or goes when it is past it.
  function keep(k, st, until) {
    if (until !== undefined && (st.until || "") !== until) {
      if (until) st.until = until; else delete st.until;
      window.localStorage.setItem(k, JSON.stringify(st));
    }
    if (st.until && Date.parse(st.until) < Date.now()) window.localStorage.removeItem(k);
  }
  function entries(run) {
    for (var i = window.localStorage.length - 1; i >= 0; i--) {
      var k = window.localStorage.key(i);
      var draft = k.indexOf("sv-draft:") === 0;
      if (draft || k.indexOf("sv-ballot:") === 0) run(k, k.split(":"), draft);
    }
  }
  function syncCopies() {
    try {
      var mine = openCycles();
      entries(function (k, part, draft) {
        var st = JSON.parse(window.localStorage.getItem(k));
        if (!st || !(draft || st.sealed || st.answers)) return;
        var own = mine && part[1] === mine.rh;
        if (part.length === 3) { if (!own) keep(k, st); return; } // the signed-in person's own: syncStored
        if (own && !Object.prototype.hasOwnProperty.call(mine.cycles, part[2])) { window.localStorage.removeItem(k); return; }
        keep(k, st, own ? mine.cycles[part[2]] : undefined);
      });
    } catch (e) { /* storage blocked or a broken entry */ }
  }
  syncCopies();

  // The keys of one person in IndexedDB, as answer_form.js keeps them: AES-GCM for the content (under the person's
  // hash), HMAC for the stored names (under "name:" + the hash). Neither can be exported.
  function done(request) {
    return new Promise(function (ok, no) {
      request.onsuccess = function () { ok(request.result); };
      request.onerror = function () { no(request.error); };
    });
  }
  var asked = {}; // one request per key and page, however many entries wait for it
  function personKey(slot, algorithm, uses) {
    if (!asked[slot]) asked[slot] = storedKey(slot, algorithm, uses);
    return asked[slot];
  }
  function storedKey(slot, algorithm, uses) {
    var open = window.indexedDB.open("sv-seal", 1);
    open.onupgradeneeded = function () { open.result.createObjectStore("keys"); };
    return done(open).then(function (db) {
      // generated before the transaction: one cannot wait inside it
      return window.crypto.subtle.generateKey(algorithm, false, uses).then(function (fresh) {
        var store = db.transaction("keys", "readwrite").objectStore("keys");
        return new Promise(function (ok, no) {
          var get = store.get(slot);
          get.onerror = function () { no(get.error); };
          get.onsuccess = function () {
            if (get.result) { ok(get.result); return; }
            done(store.put(fresh, slot)).then(function () { ok(fresh); }, no);
          };
        });
      }).then(function (key) { db.close(); return key; }, function (e) { db.close(); throw e; });
    });
  }
  function mac(person, text) {
    return personKey("name:" + person, { name: "HMAC", hash: "SHA-256" }, ["sign"]).then(function (key) {
      return window.crypto.subtle.sign("HMAC", key, new TextEncoder().encode(text));
    }).then(function (data) {
      return Array.prototype.map.call(new Uint8Array(data), function (x) { return (x < 16 ? "0" : "") + x.toString(16); }).join("");
    });
  }
  // `sv-<kind>:<person>:<cycle>:<role>:<reviewee>` -> `sv-<kind>:<person>:<c>.<r>`, as answer_form.js storedName.
  function storedName(logical) {
    var part = logical.split(":");
    return Promise.all([mac(part[1], "c\n" + part[2]), mac(part[1], "r\n" + part.slice(2).join(":"))]).then(function (m) {
      return part[0] + ":" + part[1] + ":" + m[0].slice(0, 16) + "." + m[1].slice(0, 32);
    });
  }
  window.svName = storedName;

  function base64(bytes) {
    var s = "";
    for (var i = 0; i < bytes.length; i++) s += String.fromCharCode(bytes[i]);
    return window.btoa(s);
  }
  // The prepared message holds the cycle, the rated person and the role in clear: keep only what the form cannot
  // rebuild (answer_form.js packPrepared).
  function packPrepared(st, part) {
    if (!st.prepared) return;
    var raw = window.atob(st.prepared), info = "";
    [part[2], part.slice(4).join(":"), part[3]].forEach(function (s) {
      var u = new TextEncoder().encode(s);
      info += String.fromCharCode(u.length >> 8, u.length & 255);
      for (var i = 0; i < u.length; i++) info += String.fromCharCode(u[i]);
    });
    if (raw.length !== info.length + 64 || raw.slice(32, 32 + info.length) !== info) return;
    st.pre = window.btoa(raw.slice(0, 32) + raw.slice(32 + info.length));
    delete st.prepared;
  }
  // The plain text of a copy goes under the person's key, the entry's logical name as additional data (answer_form.js).
  function sealed(logical, st) {
    if (!st.answers) return Promise.resolve();
    var iv = window.crypto.getRandomValues(new Uint8Array(12));
    return personKey(logical.split(":")[1], { name: "AES-GCM", length: 256 }, ["encrypt", "decrypt"]).then(function (key) {
      var params = { name: "AES-GCM", iv: iv, additionalData: new TextEncoder().encode(logical) };
      return window.crypto.subtle.encrypt(params, key, new TextEncoder().encode(JSON.stringify(st.answers)));
    }).then(function (data) {
      delete st.answers;
      st.sealed = { iv: base64(iv), data: base64(new Uint8Array(data)) };
    });
  }
  function convert(name) {
    var raw = window.localStorage.getItem(name), st = JSON.parse(raw);
    return storedName(name).then(function (next) {
      if (name.indexOf("sv-ballot:") === 0) packPrepared(st, name.split(":"));
      return sealed(name, st).then(function () {
        if (window.localStorage.getItem(name) !== raw) return; // another tab changed it meanwhile
        // a newer version of this one is already there under the stored name: only the old one goes
        if (window.localStorage.getItem(next) === null) window.localStorage.setItem(next, JSON.stringify(st));
        window.localStorage.removeItem(name);
      });
    });
  }
  // The signed-in person's own entries under stored names: the same rule as syncCopies, by the name of each open cycle.
  function syncStored() {
    var mine = openCycles();
    if (!mine) return Promise.resolve();
    var held = [];
    entries(function (k, part) { if (part.length === 3 && part[1] === mine.rh) held.push(k); });
    if (!held.length) return Promise.resolve();
    var ids = Object.keys(mine.cycles);
    return Promise.all(ids.map(function (c) { return mac(mine.rh, "c\n" + c); })).then(function (tags) {
      var until = {};
      ids.forEach(function (c, i) { until[tags[i].slice(0, 16)] = mine.cycles[c]; });
      held.forEach(function (k) {
        var st = JSON.parse(window.localStorage.getItem(k));
        if (!st || !(k.indexOf("sv-draft:") === 0 || st.sealed || st.answers)) return;
        var c = k.split(":")[2].split(".")[0];
        if (Object.prototype.hasOwnProperty.call(until, c)) keep(k, st, until[c]); else window.localStorage.removeItem(k);
      });
    });
  }
  // The form script waits for this before it reads a copy or a draft.
  function tidyStored() {
    var waits = [], none = function () { /* no key store: left as it is */ };
    try {
      entries(function (k, part) { if (part.length > 3) waits.push(convert(k).catch(none)); });
    } catch (e) { /* storage blocked or a broken entry */ }
    return Promise.all(waits).then(syncStored).catch(none);
  }
  window.svSealed = tidyStored();

  // A form the page names as declined or sent keeps no draft.
  function dropDrafts() {
    all("[data-draft-drop]").forEach(function (el) {
      var k = el.getAttribute("data-draft-drop");
      if (k.indexOf("sv-draft:") !== 0) return;
      try { window.localStorage.removeItem(k); } catch (e) { /* storage blocked */ }
      window.svSealed.then(function () { return storedName(k); })
        .then(function (name) { window.localStorage.removeItem(name); }).catch(function () { /* no key store */ });
    });
  }

  // The lists show the "view or change" link only where this browser has a copy.
  function hasCopy(k) {
    try {
      var st = JSON.parse(window.localStorage.getItem(k));
      return !!(st && (st.sealed || st.answers));
    } catch (e) { return false; } // storage blocked or a broken entry: no link is shown
  }
  function showLink(el) {
    all("[data-edit-link]", el).forEach(function (a) { a.hidden = false; });
    all("[data-edit-none]", el).forEach(function (n) { n.hidden = true; });
  }
  function keptCopies() {
    all("[data-edit-key]").forEach(function (el) {
      var k = el.getAttribute("data-edit-key");
      if (hasCopy(k)) { showLink(el); return; }
      window.svSealed.then(function () { return storedName(k); })
        .then(function (name) { if (hasCopy(name)) showLink(el); }).catch(function () { /* no key store */ });
    });
  }

  // «Saved» comes to the top of the screen and leaves after 5 seconds. The live region is in the page before the text,
  // so a screen reader announces it. Errors are never a toast: they stay.
  var TOAST_MS = 5000;
  function toast(text) {
    var box = document.getElementById("sv-toasts");
    if (!box) {
      box = document.createElement("div");
      box.id = "sv-toasts";
      box.className = "toasts";
      box.setAttribute("role", "status");
      document.body.appendChild(box);
    }
    setTimeout(function () {
      var note = document.createElement("div");
      note.className = "note ok";
      note.textContent = text;
      box.appendChild(note);
      setTimeout(function () { note.remove(); }, TOAST_MS);
    }, 100);
  }
  var TOAST = "sv-toast";
  function toasts() {
    all("[data-toast]").forEach(function (n) { n.hidden = true; toast(String(n.textContent).trim()); });
    var kept = null;
    try { kept = sessionStorage.getItem(TOAST); sessionStorage.removeItem(TOAST); } catch (e) { kept = null; }
    if (kept) toast(kept);
  }

  // One window for everything that opens over a page: a native <dialog> (the browser keeps the focus inside, Esc
  // closes). `a[data-window]` shows the part `[data-window-body]` of the page it leads to; without JavaScript, or when
  // that page cannot be fetched, it is an ordinary link. Unsaved typing asks in a window of the same kind.
  function windowWords() {
    return EN ? { close: "Close", save: "Save", title: "Unsaved changes", text: "You changed something and have not saved it." }
      : { close: "Закрити", save: "Зберегти", title: "Незбережені зміни", text: "Ви щось змінили й не зберегли." };
  }
  function make(tag, cls, text) {
    var el = document.createElement(tag);
    if (cls) el.className = cls;
    if (text) el.textContent = text;
    return el;
  }
  function newWindow() {
    var d = make("dialog", "window");
    d.addEventListener("close", function () { d.remove(); });
    document.body.appendChild(d);
    return d;
  }
  function formState(d) {
    return all("form", d).map(function (f) { return new URLSearchParams(new FormData(f)).toString(); }).join("|");
  }
  function send(d, form, button) {
    var data = new URLSearchParams(new FormData(form));
    if (button && button.name) data.append(button.name, button.value);
    var whole = !button || !button.name || button.value === "save";
    all("button", form).forEach(function (b) { b.disabled = true; });
    window.fetch(form.getAttribute("action"), { method: "POST", credentials: "same-origin", body: data })
      .then(function (res) {
        return res.text().then(function (html) {
          if (res.ok && whole) {
            try {
              sessionStorage.setItem(TOAST, EN ? "Saved." : "Збережено.");
              sessionStorage.setItem(PLACE, JSON.stringify({ path: location.pathname, y: window.pageYOffset, at: Date.now(), texts: [], ids: [] }));
            } catch (e) { /* private mode */ }
            d.close();
            location.assign(location.pathname + location.search);
            return;
          }
          // a refused save (the server says why, with what was typed), or a button that keeps the window open
          if (!fill(d, html, form.getAttribute("action"))) location.assign(form.getAttribute("action"));
          else if (!res.ok) d.dataset.dirty = "1";
        });
      }, function () { all("button", form).forEach(function (b) { b.disabled = false; }); });
  }
  function fill(d, html, href) {
    var body = new DOMParser().parseFromString(html, "text/html").querySelector("[data-window-body]");
    if (!body) return false;
    d.textContent = "";
    delete d.dataset.dirty;
    var head = make("div", "window-head");
    var title = make("h2", "", body.getAttribute("data-window-title"));
    title.id = "window-title";
    d.setAttribute("aria-labelledby", "window-title");
    var x = make("button", "btn sm", "×");
    x.type = "button";
    x.setAttribute("aria-label", windowWords().close);
    x.setAttribute("data-close", "");
    head.appendChild(title);
    head.appendChild(x);
    d.appendChild(head);
    d.appendChild(document.importNode(body, true));
    pickers(d);
    var first = formState(d);
    d.dirty = function () { return d.dataset.dirty === "1" || formState(d) !== first; };
    all("form", d).forEach(function (f) {
      f.addEventListener("submit", function (e) { e.preventDefault(); send(d, f, e.submitter); });
    });
    return true;
  }
  function leave(d) {
    if (!d.dirty || !d.dirty()) { d.close(); return; }
    var words = windowWords(), ask = newWindow();
    ask.appendChild(make("h2", "", words.title));
    ask.appendChild(make("p", "", words.text));
    var row = make("div", "row actions"), no = make("button", "btn", words.close), yes = make("button", "btn primary", words.save);
    no.type = yes.type = "button";
    no.addEventListener("click", function () { ask.close(); d.close(); });
    yes.addEventListener("click", function () {
      ask.close();
      var form = d.querySelector("form");
      send(d, form, form.querySelector('button[value="save"]:not([hidden])'));
    });
    row.appendChild(no);
    row.appendChild(yes);
    ask.appendChild(row);
    ask.showModal();
  }
  function openWindow(href) {
    window.fetch(href, { credentials: "same-origin" }).then(function (res) {
      return res.ok ? res.text() : Promise.reject(new Error("no page"));
    }).then(function (html) {
      var d = newWindow();
      if (!fill(d, html, href)) { d.remove(); location.assign(href); return; }
      d.addEventListener("cancel", function (e) { if (d.dirty()) { e.preventDefault(); leave(d); } });
      d.showModal();
    }).catch(function () { location.assign(href); });
  }
  function windowClick(e) {
    var t = e.target && e.target.closest ? e.target : null;
    if (!t || e.defaultPrevented) return;
    var closer = t.closest("[data-close]"), d = t.closest("dialog");
    if (closer && d) {
      e.preventDefault();
      if (d.dirty) leave(d); else if (d.close) d.close(); else d.removeAttribute("open");
      return;
    }
    var link = t.closest("a[data-window]");
    if (!link || !window.fetch || !window.DOMParser || !window.HTMLDialogElement || e.button || e.ctrlKey || e.metaKey || e.shiftKey) return;
    e.preventDefault();
    openWindow(link.getAttribute("href"));
  }

  // Search, ticks and «+ Додати». `[data-adder]` is an ordinary block without JavaScript; here it folds into a button
  // that opens the block in a window (the fields stay inside their form). `data-open` = show it at once.
  function pickers(root) {
    all("select[data-picks]", root).forEach(function (s) {
      s.addEventListener("change", function () {
        var names = Array.prototype.filter.call(s.options, function (o) { return o.selected; })
          .map(function (o) { return o.textContent; });
        var out = s.closest("details").querySelector("[data-picked]");
        out.textContent = names.join(", ") || "—";
      });
    });
    all("[data-find]", root).forEach(function (input) {
      var box = input.parentNode;
      input.addEventListener("input", function () {
        var needle = input.value.trim().toLocaleLowerCase();
        all("label.pick", box).forEach(function (label) {
          label.hidden = !label.querySelector("input").checked && label.textContent.toLocaleLowerCase().indexOf(needle) < 0;
        });
      });
      input.addEventListener("keydown", function (e) { if (e.key === "Enter") e.preventDefault(); });
    });
    if (!window.HTMLDialogElement) return;
    all("[data-adder]", root).forEach(function (el) {
      var label = el.getAttribute("data-adder"), d = make("dialog", "window");
      var head = make("div", "window-head"), x = make("button", "btn sm", "×"), open = make("button", "btn sm", "+ " + label);
      x.type = open.type = "button";
      x.setAttribute("aria-label", windowWords().close);
      x.setAttribute("data-close", "");
      head.appendChild(make("h2", "", label));
      head.appendChild(x);
      d.setAttribute("aria-label", label);
      d.appendChild(head);
      while (el.firstChild) d.appendChild(el.firstChild);
      open.addEventListener("click", function () { d.showModal(); });
      el.appendChild(open);
      el.appendChild(d);
      if (el.getAttribute("data-open") !== null) d.showModal();
    });
  }

  // A sent form brings the person back to the same place, once: the page at the same path keeps the scroll position.
  // A new error or success message (or the field the server focused) wins when it would be out of sight, and an address
  // with #block keeps its own choice. Note texts are kept as short hashes only.
  var PLACE = "sv-place", PLACE_MS = 120000, fresh = [];
  var MESSAGES = [".note.bad", "[autofocus]", ".note.warn, [role=alert]", ".note.ok"];
  function textKey(el) {
    var s = String(el.textContent || "").replace(/\s+/g, " ").trim(), h = 0;
    for (var i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) | 0;
    return h;
  }
  function keepPlace(e) {
    var f = e.target;
    if (e.defaultPrevented || !f || !f.getAttribute || f.getAttribute("target")
      || String(f.getAttribute("method")).toLowerCase() !== "post") return;
    var notes = all(".note, [role=alert]").filter(function (n) { return fresh.indexOf(n) < 0; });
    try {
      sessionStorage.setItem(PLACE, JSON.stringify({ path: location.pathname, y: window.pageYOffset, at: Date.now(),
        texts: notes.map(textKey), ids: notes.map(function (n) { return n.id; }).filter(Boolean) }));
    } catch (err) { /* private mode: the page opens at the top */ }
  }
  function restorePlace() {
    var was = null;
    try {
      was = JSON.parse(sessionStorage.getItem(PLACE));
      sessionStorage.removeItem(PLACE);
    } catch (e) { return; }
    if (!was || was.path !== location.pathname || Date.now() - was.at > PLACE_MS) return;
    var target = null;
    MESSAGES.forEach(function (selector) {
      all(selector).forEach(function (n) {
        var field = selector === "[autofocus]";
        if (!field) {
          if (was.texts.indexOf(textKey(n)) >= 0) return;
          // a standing warning whose count changed is not a message
          if (n.id && was.ids.indexOf(n.id) >= 0 && /\bwarn\b/.test(n.className)) return;
          fresh.push(n);
        }
        if (!target && n.getClientRects().length) target = n; // not in a closed step
      });
    });
    if (location.hash) return;
    window.scrollTo({ top: was.y, behavior: "instant" });
    if (!target) return;
    var box = target.getBoundingClientRect();
    if (box.top >= 0 && box.bottom <= window.innerHeight) return;
    // «saved» asks for nothing: the person stays where they were and the message comes to them
    if (/\bok\b/.test(target.className)) showHere(target);
    else target.scrollIntoView({ block: "center", behavior: "instant" });
  }

  function showHere(note) {
    var copy = note.cloneNode(true), gone = function () { copy.remove(); };
    copy.removeAttribute("id");
    copy.classList.add("note-float");
    copy.setAttribute("aria-hidden", "true"); // the message itself is on the page
    copy.addEventListener("click", gone);
    fresh.push(copy); // not part of what a later send remembers
    document.body.appendChild(copy);
    setTimeout(gone, TOAST_MS);
  }

  // Pop-ups (`details.pop`, `details.more`), the message that comes to the person and the phone menu: Esc and a click
  // outside close them. They open and close by keyboard as any <summary> does.
  var POPS = "details.pop[open], details.more[open]";
  function closePops(keep) {
    all(POPS).forEach(function (d) { if (!keep || !d.contains(keep)) d.open = false; });
    all(".note-float").forEach(function (n) { n.remove(); });
    var side = document.querySelector(".side.open");
    if (side && (!keep || (!side.contains(keep) && !(keep.closest && keep.closest("[data-menu]"))))) side.classList.remove("open");
  }
  function popups() {
    if (!document.addEventListener) return; // the script checks run this file on a bare document
    document.addEventListener("keydown", function (e) {
      if (e.key !== "Escape") return;
      var inside = e.target.closest && e.target.closest(POPS);
      closePops(null);
      if (inside) inside.querySelector("summary").focus();
    });
    document.addEventListener("click", function (e) {
      if (e.target.isConnected) closePops(e.target);
    });
    // a folded list of people says who is picked
    pickers(document);
  }

  function init() {
  popups();
  keptCopies();
  dropDrafts();
  all("[data-theme-set]").forEach(function (b) {
    b.addEventListener("click", function () { setTheme(b.getAttribute("data-theme-set")); });
  });
  applyTheme(savedTheme());
  all("[data-theme-toggle]").forEach(function (b) {
    b.addEventListener("click", function () {
      setTheme(document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark");
    });
  });

  // Language: a cookie the server reads (veilback/i18n.py); the page is rendered again in the chosen language. A
  // signed-in person's choice is also saved in their account (for their mails); only their pages have the sign-out form.
  all("[data-lang-set]").forEach(function (b) {
    b.addEventListener("click", function () {
      var lang = b.getAttribute("data-lang-set");
      document.cookie = "sv-lang=" + lang + "; path=/app; max-age=31536000; samesite=lax"
        + (location.protocol === "https:" ? "; secure" : "");
      var reload = function () { location.reload(); };
      var token = document.querySelector('form[action="/app/logout"] input[name="csrf"]');
      if (!token || !window.fetch) { reload(); return; }
      window.setTimeout(reload, 3000); // a post that never answers must not keep the old page
      window.fetch("/app/account/language", {
        method: "POST", credentials: "same-origin", headers: { "x-csrf-token": token.value },
        body: new URLSearchParams({ lang: lang })
      }).then(reload, reload);
    });
  });

  all("[data-menu]").forEach(function (b) {
    b.addEventListener("click", function () {
      var side = document.getElementById(b.getAttribute("data-menu"));
      if (side) side.classList.toggle("open");
    });
  });
  all("[data-print]").forEach(function (b) {
    b.addEventListener("click", function () { window.print(); });
  });

  all("[data-tabs]").forEach(function (bar) {
    var group = bar.getAttribute("data-tabs"), key = "sv-tab:" + location.pathname + ":" + group;
    function show(id) {
      all("[data-tab]", bar).forEach(function (x) {
        var on = x.getAttribute("data-tab") === id;
        x.classList.toggle("on", on);
        if (on) x.setAttribute("aria-current", "page"); else x.removeAttribute("aria-current");
      });
      all('[data-pane][data-group="' + group + '"]').forEach(function (p) { p.classList.toggle("on", p.getAttribute("data-pane") === id); });
      all("input[data-at]").forEach(function (i) { i.value = id; });
      try { sessionStorage.setItem(key, id); } catch (e) { /* private mode: the step is just not remembered */ }
    }
    all("[data-tab]", bar).forEach(function (b) {
      b.addEventListener("click", function (e) { e.preventDefault(); show(b.getAttribute("data-tab")); });
    });
    all('[data-go]').forEach(function (b) {
      b.addEventListener("click", function (e) { e.preventDefault(); show(b.getAttribute("data-go")); window.scrollTo({ top: 0 }); });
    });
    var saved = null;
    try { saved = sessionStorage.getItem(key); } catch (e) { saved = null; }
    // An address that names a step (a link "set the deadline", the way back from a page) wins over the remembered one.
    var named = /[?&]step=([a-z]+)/.exec(location.search || "");
    if (named && bar.querySelector('[data-tab="' + named[1] + '"]')) saved = named[1];
    if (saved && bar.querySelector('[data-tab="' + saved + '"]')) show(saved);
  });

  // Cycle setup: the participant buttons are separate forms, so sending one would drop what is typed but not saved in the
  // settings form. Hold the action and offer «Зберегти» instead. data-unsaved = the server showed values it has not saved.
  var setup = document.querySelector("form[data-setup-form]");
  if (setup) {
    var snapshot = function () {
      var data = new URLSearchParams(new FormData(setup));
      data.delete("at"); // which step is open is not a setting
      return data.toString();
    };
    var saved = snapshot();
    var dirty = function () { return setup.hasAttribute("data-unsaved") || snapshot() !== saved; };
    warnOnLeave(setup, dirty);

    // «Далі» of the participants step: with nothing to save, just go on (a chosen but not yet added list stays).
    all("[data-keep]").forEach(function (b) {
      b.addEventListener("click", function (e) {
        if (dirty()) return;
        e.preventDefault();
        all('[data-tab="' + b.getAttribute("data-keep") + '"]').forEach(function (t) { t.click(); });
        window.scrollTo({ top: 0 });
      });
    });

    // A comment or an open question while free text is off: ask at once, one press switches it on.
    var freeText = all('input[name="free_text"]'), prompt = all("[data-text-prompt]");
    if (freeText.length && prompt.length) {
      var types = all('select[name="q_type"]');
      var ask = function () {
        prompt[0].hidden = freeText[0].checked || !types.some(function (s) { return s.value !== "score"; });
      };
      types.concat(freeText).forEach(function (x) { x.addEventListener("change", ask); });
      all("button", prompt[0]).forEach(function (b) {
        b.addEventListener("click", function (e) { e.preventDefault(); freeText[0].checked = true; ask(); });
      });
    }

    var hold = function (e) {
      if (!dirty()) return;
      e.preventDefault();
      var warn = document.getElementById("unsaved-warn");
      if (warn.showModal) { if (!warn.open) warn.showModal(); } else { warn.setAttribute("open", ""); }
    };
    all("form[data-needs-saved]").forEach(function (f) { f.addEventListener("submit", hold); });
    all("a[data-needs-saved]").forEach(function (a) { a.addEventListener("click", hold); });
  }

  all("form[data-warn-unsaved]").forEach(function (f) {
    var snapshot = function () { return new URLSearchParams(new FormData(f)).toString(); };
    var first = snapshot();
    warnOnLeave(f, function () { return f.hasAttribute("data-unsaved") || snapshot() !== first; });
  });

  // Launch: a chosen key holder who is rated in this cycle (data-rated on the option) asks once more. A warning only.
  all("form[data-rated-one]").forEach(function (f) {
    f.addEventListener("submit", function (e) {
      var rated = all("select", f).filter(function (s) {
        var o = s.options[s.selectedIndex];
        return !!o && o.getAttribute("data-rated") !== null;
      }).length;
      if (!rated || window.confirm(f.getAttribute(rated > 1 ? "data-rated-two" : "data-rated-one"))) return;
      e.preventDefault();
      e.stopImmediatePropagation(); // nothing is sent: the button stays usable
    });
  });

  // A slow POST (the launch takes up to a minute): on submit, disable the button and show the form's own wait text
  // (data-busy-submit on the form, data-busy-text = the message, data-busy-note = the element that shows it).
  all("form[data-busy-submit]").forEach(function (f) {
    f.addEventListener("submit", function () {
      all("button[type=submit]", f).forEach(function (b) { b.disabled = true; });
      var note = document.getElementById(f.getAttribute("data-busy-note"));
      if (note) { note.textContent = f.getAttribute("data-busy-text"); note.hidden = false; }
    });
  });

  // Last: the steps are already shown, and a form another script held back has already said so (defaultPrevented).
  if (document.addEventListener) {
    document.addEventListener("submit", keepPlace);
    document.addEventListener("click", windowClick);
  }
  toasts(); // before the place is restored: a toasted note is not one to scroll to
  restorePlace();
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
})();
