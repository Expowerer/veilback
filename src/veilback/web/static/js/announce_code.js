// The link a key holder posts for all staff: `/app/reviews#c=<cycle id>&k=<code>`. Loaded by the signed-out landing page,
// the home page and the reviews page. It keeps the code per cycle in this browser BEFORE sign-in (the identity provider's
// redirect drops the fragment) and takes it out of the address bar. A fragment never reaches the server, and nothing is sent.
// The code is only kept here, not trusted: answer_form.js (settleCode) checks it against the served keys before any use.
// Imports nothing: these pages have no import map. The key format is repeated in answer_form.js; a test compares the two.

export const announcedKey = (cycleId) => `sv-announced:${cycleId}`;
const LINK = /^#c=([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})&k=([0-9a-f]{64})$/;

/** Any fragment that names a cycle or a code leaves the address bar first. The result is {cycleId, code} for exactly the link
 *  above, {bad: true} for a damaged one, and null when no cycle is named (nothing to keep a code for). */
export function takeAnnounced(loc, hist) {
  const hash = loc.hash || "";
  if (!/[#&](c|k)(=|%3d)/i.test(hash)) return null;
  hist.replaceState(null, "", loc.pathname + loc.search);
  const m = LINK.exec(hash);
  if (m) return { cycleId: m[1], code: m[2] };
  return /[#&]c(=|%3d)/i.test(hash) ? { bad: true } : null;
}

/** Keeps the code. A different code for the same cycle never replaces the first one: both stay (space-separated), and the
 *  form refuses to send while there are two. Also reports a code that differs from one a form here already accepted. */
export function keepAnnounced(storage, { cycleId, code }) {
  const key = announcedKey(cycleId), kept = storage.getItem(key);
  if (!kept) storage.setItem(key, code);
  else if (!kept.split(" ").includes(code) && !kept.includes(" ")) storage.setItem(key, `${kept} ${code}`);
  let conflict = storage.getItem(key) !== code;
  for (let i = 0; i < storage.length; i++) {
    const k = storage.key(i);
    if (k.startsWith("sv-code:") && k.endsWith(`:${cycleId}`) && storage.getItem(k) !== code) conflict = true;
  }
  return conflict ? "conflict" : "kept";
}

export const TEXT = {
  kept: "Код циклу збережено в цьому браузері. Форма сама звірить його з ключами, вставляти нічого не потрібно.",
  conflict: "Це посилання містить інший код, ніж той, що вже збережено для цього циклу. Старий код не замінено. Повідомте HR.",
  bad: "Посилання з кодом циклу неповне або пошкоджене. Відкрийте його ще раз із повідомлення тримачів ключів або вставте код у формі.",
  blocked: "Браузер не дозволив зберегти код циклу. Вставте код у формі вручну.",
};

/** One page load or one link opened in this tab: the state for the note, or null. */
export function capture(loc, hist, getStorage) {
  const got = takeAnnounced(loc, hist);
  if (!got) return null;
  if (got.bad) return "bad";
  try { return keepAnnounced(getStorage(), got); } catch { return "blocked"; }
}

if (typeof document !== "undefined") {
  const run = () => {
    const state = capture(window.location, window.history, () => window.localStorage);
    const note = document.getElementById("announced-note");
    if (!state || !note) return;
    note.textContent = TEXT[state];
    note.className = state === "kept" ? "note" : "note warn";
    note.hidden = false;
  };
  run();
  window.addEventListener("hashchange", run); // the link opened in a tab that already shows this page
}
