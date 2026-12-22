// Receipt check (RULES T, not security-audited). The browser holds receipt hashes (answer_form.js, L1 exception);
// the page downloads the WHOLE receipt list of a cycle and compares here, so the server never learns which receipt
// is checked (T5). No inline script (W5), no library: plain WebCrypto-free comparison of hex strings.

export const receiptKey = (rh, cycleId) => `sv-receipt:${rh}:${cycleId}`;

/** The cycles this reviewer holds receipts for on this browser: [{cycleId, list}]. */
export function storedReceipts(storage, rh) {
  const pre = `sv-receipt:${rh}:`, out = [];
  for (let i = 0; i < storage.length; i++) {
    const k = storage.key(i);
    if (!k.startsWith(pre)) continue;
    let list = [];
    try { list = JSON.parse(storage.getItem(k)).list; } catch { list = []; }
    if (Array.isArray(list) && list.length) out.push({ cycleId: k.slice(pre.length), list });
  }
  return out;
}

/** T6: one cycle. `answer` = the endpoint's {counted, receipts}. Receipts found are removed from the browser
 *  (the check was shown); a receipt not found stays, so the person can show it to HR. */
export function checkCycle(storage, rh, held, answer) {
  if (!answer || answer.counted !== true) return { state: "pending", found: 0, missing: held.list.length };
  const all = new Set(answer.receipts);
  const found = held.list.filter((h) => all.has(h)), missing = held.list.filter((h) => !all.has(h));
  const key = receiptKey(rh, held.cycleId);
  if (missing.length) storage.setItem(key, JSON.stringify({ list: missing }));
  else storage.removeItem(key);
  return { state: missing.length ? "missing" : "found", found: found.length, missing: missing.length };
}

export const TEXT = {
  none: "На цьому пристрої немає збережених доказів. З іншого пристрою перевірити не можна: доказ зберігається лише в цьому браузері.",
  found1: "✓ Ваш дозвіл враховано в підрахунку. Це не доводить, що саму відповідь зараховано.",
  pending: "Ще не підраховано: цикл ще не закрито або його відповіді ще не опрацьовано. Перевірте пізніше.",
  missing: "Дозвіл не знайдено серед врахованих. Можливо, пакет відповідей втрачено. Зверніться до HR. Доказ не видалено з цього браузера.",
  refused: "Перевірка для цього циклу зараз недоступна.",
  error: "Не вдалося отримати список. Спробуйте ще раз.",
};
const foundText = (n) => (n === 1 ? TEXT.found1 : `✓ ${n} ваших дозволів враховано в підрахунку. Це не доводить, що самі відповіді зараховано.`);
/** Mixed result: the person must see both numbers (found ones were removed from the browser, missing ones stay). */
export const mixedText = (found, missing) => `Знайдено: ${found}, не знайдено: ${missing}. ${TEXT.missing}`;

async function run(root) {
  const out = document.getElementById("rc-result");
  out.replaceChildren();
  const held = storedReceipts(window.localStorage, root.dataset.rh);
  const say = (name, text, cls) => {
    const p = document.createElement("div");
    p.className = "note " + cls; // "note" / "note warn" exist in surveys.css
    const b = document.createElement("b"); b.textContent = name ? name + ": " : "";
    p.append(b, text); out.append(p);
  };
  if (!held.length) return say("", TEXT.none, "");
  for (const h of held) {
    let r;
    try { r = await fetch(`/app/cycles/${encodeURIComponent(h.cycleId)}/receipts`, { headers: { accept: "application/json" } }); }
    catch { say("", TEXT.error, "warn"); continue; }
    if (r.status === 409) { // the server says why (a cycle this run mode does not act on)
      const why = await r.json().catch(() => null);
      say("", typeof why?.detail === "string" ? why.detail : TEXT.refused, "warn"); continue;
    }
    if (!r.ok) { say("", TEXT.error, "warn"); continue; }
    const answer = await r.json();
    if (typeof answer.no_anonymity === "string") say(answer.name || "", answer.no_anonymity, "bad"); // test keys (0057)
    const res = checkCycle(window.localStorage, root.dataset.rh, h, answer);
    say(answer.name || "", res.state === "found" ? foundText(res.found) : res.state === "pending" ? TEXT.pending
      : res.found ? mixedText(res.found, res.missing) : TEXT.missing,
      res.state === "found" ? "" : "warn");
  }
}

if (typeof document !== "undefined") {
  const root = document.getElementById("rc");
  if (root) document.getElementById("rc-check").addEventListener("click", () => run(root));
}
