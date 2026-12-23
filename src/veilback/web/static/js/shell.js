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
  // other cycle is dropped, and a moved deadline replaces the one in it. Runs at once, so before the form script reads
  // them. Every page also drops one whose deadline has passed.
  function syncCopies() {
    try {
      var meta = document.querySelector('meta[name="sv-open"]');
      var open = meta && JSON.parse(meta.getAttribute("data-kept-open"));
      var rh = meta && meta.getAttribute("data-rh");
      for (var i = window.localStorage.length - 1; i >= 0; i--) {
        var k = window.localStorage.key(i);
        var draft = k.indexOf("sv-draft:") === 0;
        if (!draft && k.indexOf("sv-ballot:") !== 0) continue;
        var st = JSON.parse(window.localStorage.getItem(k));
        if (!st || !(draft || st.sealed || st.answers)) continue;
        if (open && k.split(":")[1] === rh) {
          var cycle = k.split(":")[2];
          if (!Object.prototype.hasOwnProperty.call(open, cycle)) { window.localStorage.removeItem(k); continue; }
          if ((st.until || "") !== open[cycle]) {
            if (open[cycle]) st.until = open[cycle]; else delete st.until;
            window.localStorage.setItem(k, JSON.stringify(st));
          }
        }
        if (st.until && Date.parse(st.until) < Date.now()) window.localStorage.removeItem(k);
      }
    } catch (e) { /* storage blocked or a broken entry */ }
  }
  syncCopies();

  // A copy an earlier version kept in plain text is encrypted at the next visit, on whatever page that is, and the plain
  // text removed. Same format as answer_form.js (seal): key per person in IndexedDB, the entry's name as additional data.
  function done(request) {
    return new Promise(function (ok, no) {
      request.onsuccess = function () { ok(request.result); };
      request.onerror = function () { no(request.error); };
    });
  }
  function personKey(person) {
    var open = window.indexedDB.open("sv-seal", 1);
    open.onupgradeneeded = function () { open.result.createObjectStore("keys"); };
    return done(open).then(function (db) {
      // generated before the transaction: one cannot wait inside it
      return window.crypto.subtle.generateKey({ name: "AES-GCM", length: 256 }, false, ["encrypt", "decrypt"]).then(function (fresh) {
        var store = db.transaction("keys", "readwrite").objectStore("keys");
        return new Promise(function (ok, no) {
          var get = store.get(person);
          get.onerror = function () { no(get.error); };
          get.onsuccess = function () {
            if (get.result) { ok(get.result); return; }
            done(store.put(fresh, person)).then(function () { ok(fresh); }, no);
          };
        });
      }).then(function (key) { db.close(); return key; }, function (e) { db.close(); throw e; });
    });
  }
  function base64(bytes) {
    var s = "";
    for (var i = 0; i < bytes.length; i++) s += String.fromCharCode(bytes[i]);
    return window.btoa(s);
  }
  function sealOne(name) {
    var was = JSON.parse(window.localStorage.getItem(name));
    var plain = JSON.stringify(was.answers), iv = window.crypto.getRandomValues(new Uint8Array(12));
    return personKey(name.split(":")[1]).then(function (key) {
      var params = { name: "AES-GCM", iv: iv, additionalData: new TextEncoder().encode(name) };
      return window.crypto.subtle.encrypt(params, key, new TextEncoder().encode(plain));
    }).then(function (data) {
      var now = JSON.parse(window.localStorage.getItem(name) || "null"); // another tab may have changed it meanwhile
      if (!now || !now.answers || JSON.stringify(now.answers) !== plain) return;
      delete now.answers;
      now.sealed = { iv: base64(iv), data: base64(new Uint8Array(data)) };
      window.localStorage.setItem(name, JSON.stringify(now));
    });
  }
  // The form script waits for this before it reads a copy.
  function sealOldCopies() {
    var waits = [];
    try {
      for (var i = window.localStorage.length - 1; i >= 0; i--) {
        var k = window.localStorage.key(i);
        if (k.indexOf("sv-ballot:") !== 0) continue;
        var st = JSON.parse(window.localStorage.getItem(k));
        if (st && st.answers) waits.push(sealOne(k).catch(function () { /* no key store: left as it is */ }));
      }
    } catch (e) { /* storage blocked or a broken entry */ }
    return Promise.all(waits);
  }
  window.svSealed = sealOldCopies();

  // A form the page names as declined or sent keeps no draft.
  function dropDrafts() {
    all("[data-draft-drop]").forEach(function (el) {
      var k = el.getAttribute("data-draft-drop");
      if (k.indexOf("sv-draft:") !== 0) return;
      try { window.localStorage.removeItem(k); } catch (e) { /* storage blocked */ }
    });
  }

  // The lists show the "view or change" link only where this browser has a copy.
  function keptCopies() {
    var held = {};
    try {
      for (var i = window.localStorage.length - 1; i >= 0; i--) {
        var k = window.localStorage.key(i);
        if (k.indexOf("sv-ballot:") !== 0) continue;
        var st = JSON.parse(window.localStorage.getItem(k));
        if (st && (st.sealed || st.answers)) held[k] = true;
      }
    } catch (e) { /* storage blocked or a broken entry: no link is shown */ }
    showLinks(held);
  }

  function showLinks(held) {
    all("[data-edit-key]").forEach(function (el) {
      if (!held[el.getAttribute("data-edit-key")]) return;
      all("[data-edit-link]", el).forEach(function (a) { a.hidden = false; });
      all("[data-edit-none]", el).forEach(function (n) { n.hidden = true; });
    });
  }

  function init() {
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
      all("[data-tab]", bar).forEach(function (x) { x.classList.toggle("on", x.getAttribute("data-tab") === id); });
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
      warn.hidden = false;
      warn.scrollIntoView({ block: "center" });
    };
    all("form[data-needs-saved]").forEach(function (f) { f.addEventListener("submit", hold); });
    all("a[data-needs-saved]").forEach(function (a) { a.addEventListener("click", hold); });
  }

  all("form[data-warn-unsaved]").forEach(function (f) {
    var snapshot = function () { return new URLSearchParams(new FormData(f)).toString(); };
    var first = snapshot();
    warnOnLeave(f, function () { return f.hasAttribute("data-unsaved") || snapshot() !== first; });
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
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
})();
