// "Вхід і участь": fills the "in this browser" cell per form. Read-only: only looks whether the answer form stored a
// ballot attempt (key written by answer_form.js ballotKey) and never reads its content.
for (const el of document.querySelectorAll("[data-browser-key]")) {
  let stored = false;
  try { stored = !!window.localStorage.getItem(el.dataset.browserKey); } catch { /* storage blocked: shown as "no" */ }
  el.textContent = stored ? "Зашифровану спробу збережено в цьому браузері" : "Спроби в цьому браузері немає";
}
