// "Моя участь": fills the "in this browser" note per form. Read-only: only looks whether the answer form stored a
// ballot attempt (key written by answer_form.js ballotKey) and never reads its content.
const EN = typeof document !== "undefined" && document.documentElement?.lang === "en";
for (const el of document.querySelectorAll("[data-browser-key]")) show(el);
async function show(el) {
  const key = el.dataset.browserKey;
  let stored = false;
  try {
    await window.svSealed; // shell.js renames an entry an earlier version left
    let name = key;
    try { name = await window.svName(key); } catch { /* no key store: the plain name */ }
    stored = !!(window.localStorage.getItem(name) || window.localStorage.getItem(key));
  } catch { /* storage blocked: shown as "no" */ }
  el.textContent = EN
    ? (stored ? "This browser holds an answer that is not sent" : "")
    : (stored ? "У цьому браузері є ненадіслана відповідь" : "");
}
