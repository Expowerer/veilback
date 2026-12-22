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

  function init() {
  all("[data-theme-set]").forEach(function (b) {
    b.addEventListener("click", function () { setTheme(b.getAttribute("data-theme-set")); });
  });
  applyTheme(savedTheme());
  all("[data-theme-toggle]").forEach(function (b) {
    b.addEventListener("click", function () {
      setTheme(document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark");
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
