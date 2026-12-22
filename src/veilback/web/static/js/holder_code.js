// «Код циклу» (key holders). The code is computed HERE, from the served public keys, with the answer form's own functions,
// so a holder publishes what a respondent's form will compare. The server sends keys, never a code. No storage is used.
import { displayFingerprint, verifyKeys } from "./answer_form.js";

const EN = typeof document !== "undefined" && document.documentElement.lang === "en";
/** The one link every employee gets; the code is in the fragment, which never reaches the server. */
export const announceLink = (base, cycleId, code) => `${base}/app/reviews#c=${cycleId}&k=${code}`;

/** `body` = GET /app/holder/code/<id>/keys: {keys: [...], hpke: {...}}. Throws when a key does not match its fingerprint. */
export async function codeOf(body) {
  const io = { getJson: async (part) => (part === "keys" ? { keys: body.keys } : body.hpke) };
  return (await verifyKeys({ keysUrl: "keys", hpkeUrl: "hpke" }, io)).code;
}

async function show(card, base) {
  const part = (name) => card.querySelector(`[data-part="${name}"]`);
  const say = (text, cls) => { const m = part("msg"); m.textContent = text; m.className = "note " + cls; m.hidden = false; };
  try {
    const r = await fetch(`/app/holder/code/${card.dataset.cycle}/keys`, { headers: { accept: "application/json" }, cache: "no-store" });
    if (!r.ok) throw new Error("http");
    const code = await codeOf(await r.json());
    const link = part("link"), copy = part("copy");
    part("short").textContent = displayFingerprint(code);
    part("full").textContent = code;
    link.value = announceLink(base, card.dataset.cycle, code);
    copy.disabled = false;
    copy.addEventListener("click", async () => {
      try { await navigator.clipboard.writeText(link.value); say((EN ? "Link copied." : "Посилання скопійовано."), ""); }
      catch { link.focus(); link.select(); say((EN ? "Could not copy automatically. The link is selected: copy it by hand." : "Не вдалося скопіювати автоматично. Посилання виділено: скопіюйте його вручну."), "warn"); }
    });
  } catch {
    say((EN ? "Could not calculate the code: the keys were not received or do not match their fingerprints. Publish nothing and tell HR." : "Не вдалося обчислити код: ключі не отримано або вони не збігаються зі своїми відбитками. Нічого не публікуйте й повідомте HR."), "bad");
  }
}

if (typeof document !== "undefined") {
  const root = document.getElementById("holder-code");
  if (root) for (const card of root.querySelectorAll("[data-cycle]")) show(card, root.dataset.base);
}
