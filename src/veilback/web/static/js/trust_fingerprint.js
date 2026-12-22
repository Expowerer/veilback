/* Trust page: "show the form-code fingerprint in my browser". Display only. The browser fetches the form scripts from
   this same server, hashes the bytes it got (SHA-256) and shows the result beside the value the server published.
   This is NOT independent verification: the server that serves this script serves the scripts it checks. No inline
   handlers, no third-party code (CSP, W5). */
(function () {
  var EN = typeof document !== "undefined" && !!document.documentElement && document.documentElement.lang === "en";
  var UK_TEXT = { ok: "збігається", differs: "НЕ збігається", failed: "не вдалося перевірити", noCrypto: "браузер без SubtleCrypto" };
  var EN_TEXT = { ok: "matches", differs: "does NOT match", failed: "could not check", noCrypto: "browser without SubtleCrypto" };
  var TEXT = EN ? EN_TEXT : UK_TEXT;
  function hex(buf) {
    return Array.prototype.map.call(new Uint8Array(buf), function (b) { return ("0" + b.toString(16)).slice(-2); }).join("");
  }
  function setState(row, text, cls) {
    var cell = row.querySelector("[data-fp-state]");
    cell.textContent = text;
    cell.className = cls;
  }
  function check(row) {
    var name = row.getAttribute("data-fp-file");
    var expected = row.getAttribute("data-fp-expected");
    var out = row.querySelector("[data-fp-got]");
    return fetch("/app/static/js/" + name, { cache: "no-store", credentials: "same-origin" })
      .then(function (r) { if (!r.ok) { throw new Error("http"); } return r.arrayBuffer(); })
      .then(function (bytes) { return window.crypto.subtle.digest("SHA-256", bytes); })
      .then(function (digest) {
        var got = hex(digest);
        out.textContent = got;
        if (got === expected) { setState(row, TEXT.ok, "chip ok"); } else { setState(row, TEXT.differs, "chip warn"); }
      })
      .catch(function () { out.textContent = "-"; setState(row, TEXT.failed, "chip warn"); });
  }
  function init() {
    var box = document.querySelector("[data-fingerprint]");
    if (!box) { return; }
    var btn = box.querySelector("[data-fp-run]");
    btn.addEventListener("click", function () {
      var table = box.querySelector("table");
      table.hidden = false;
      if (!window.crypto || !window.crypto.subtle) {
        Array.prototype.forEach.call(box.querySelectorAll("[data-fp-file]"), function (row) {
          setState(row, TEXT.noCrypto, "chip warn");
        });
        return;
      }
      Array.prototype.forEach.call(box.querySelectorAll("[data-fp-file]"), check);
    });
  }
  if (document.readyState === "loading") { document.addEventListener("DOMContentLoaded", init); } else { init(); }
})();
