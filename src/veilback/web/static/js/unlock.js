// Unlock confirmation (RULES U2, U4, U5, K6). ES module; imports ONLY the vendored HPKE files, holder_key.js and
// service_pin.js (SRI in the page's import map). A window signed by the unlock service (0102) is checked against the
// fingerprint this holder pinned, and must be the open window the page shows. Where a service key is registered an unsigned
// window is refused; only without one the holder types the window fingerprint they got from the operator. Then the holder selects their key file,
// the browser opens it (K12), unwraps their K4 share in memory, checks it (U4) and encrypts it to the worker's one-time key
// (U5). Only that ciphertext is posted. No inline script, no key or share leaves this module in plaintext.
// Not security audited.
import { CipherSuite, DhkemX25519HkdfSha256, HkdfSha256, Aes128Gcm } from "../vendor/hpke-core-1.10.1/esm/mod.js";
import { openKeyFile, shareInfo, labelPrefix, unb64, b64, fingerprintHex,
  windowMessage, verifyWindow, cleanPin, pinMatches } from "./holder_key.js";
import { readPin } from "./service_pin.js";

const SUITE_BYTE = 0x01;
const enc = new TextEncoder();
const dec = new TextDecoder("ascii");
const EN = typeof document !== "undefined" && document.documentElement.lang === "en";

// HPKE info for a share sent to the worker; byte-identical to veilback/core/hpke.py unlock_info().
export const unlockInfo = (ns, cycleId, windowId, idx) => enc.encode(`${labelPrefix(ns, 1)}unlock/${cycleId}/${windowId}/${idx}`);
export const display4x4 = (hex) => hex.slice(0, 16).replace(/(.{4})/g, "$1 ").trim();
const suite = () => new CipherSuite({ kem: new DhkemX25519HkdfSha256(), kdf: new HkdfSha256(), aead: new Aes128Gcm() });

export class UnlockError extends Error {}

const untrusted = () => new UnlockError((EN
  ? "This window is not trusted: it has no valid signature of the unlock service. Nothing was sent. Tell the person who runs the server and the survey administrator."
  : "Цьому вікну не можна довіряти: немає дійсного підпису службової програми. Нічого не надіслано. Повідомте того, хто обслуговує сервер, і адміністратора опитувань."));

/** The service's signature over this window (0102), checked against the PINNED fingerprint, and that it is the window of
 * this cycle that the page shows as open: an older window stays correctly signed until it expires. Throws on anything wrong. */
async function checkSigned({ win, ns, pin, cycle, shownWindow, now }) {
  if (!pin) throw new UnlockError((EN ? "First save the service fingerprint (the card above). Nothing was sent." : "Спершу збережіть відбиток службової програми (картка вище). Нічого не надіслано."));
  if (!(await pinMatches(pin, win.service_key_b64))) throw new UnlockError((EN ? "The service key does not match your saved fingerprint: it was changed or replaced. Nothing was sent." : "Ключ службової програми не збігається зі збереженим відбитком: його змінили або підмінили. Нічого не надіслано."));
  const message = windowMessage(ns, win.cycle_id, win.window_id, win.worker_public_key_b64, win.expires, win.worker_image);
  if (!(await verifyWindow(win.service_key_b64, win.signature_b64, message))) throw untrusted();
  if (!cycle || win.cycle_id !== cycle || !shownWindow || win.window_id !== shownWindow) {
    throw new UnlockError((EN ? "The server sent another window than the open one this page shows. Nothing was sent. Reload the page; if it repeats, tell the person who runs the server." : "Сервер надіслав не те відкрите вікно, яке показує ця сторінка. Нічого не надіслано. Оновіть сторінку; якщо це повториться, повідомте того, хто обслуговує сервер."));
  }
  if (!(win.expires * 1000 > now)) throw new UnlockError((EN ? "This window has expired. Nothing was sent." : "Це вікно вже минуло. Нічого не надіслано."));
}

/** U4 + U5. `win` is the server's GET /app/unlock/<cycle>/window JSON; `pin` the fingerprint saved in this browser (the key
 * file's own is used when there is none); `cycle` and `shownWindow` the cycle and the open window the page shows;
 * `serviceRegistered` what the page said about a registered service key (the typed code is then refused). Returns what to show and the ciphertext to post;
 * throws UnlockError (nothing is sent) on any mismatch. */
export async function prepareConfirmation({ file, passphrase, typedCode, win, ns, pin = null, cycle = null, shownWindow = null,
  serviceRegistered = false, now = Date.now() }) {
  const workerPub = unb64(win.worker_public_key_b64);
  if (win.signature_b64) {
    if (workerPub.length !== 32) throw new UnlockError((EN ? "The window key is not valid. Nothing was sent." : "Ключ вікна некоректний. Нічого не надіслано."));
    await checkSigned({ win, ns, pin: pin || cleanPin(file.service_fingerprint), cycle, shownWindow, now });
  } else if (serviceRegistered || win.service_registered) {
    throw untrusted();
  } else {
    const code = (typedCode || "").replace(/\s+/g, "").toLowerCase();
    if (!/^[0-9a-f]{16}$/.test(code)) throw new UnlockError((EN ? "No signature of the service: type the operator's window fingerprint, 16 characters (4 × 4). Nothing was sent." : "Підпису службової програми немає: введіть відбиток вікна від оператора, 16 символів (4 × 4). Нічого не надіслано."));
    if (workerPub.length !== 32 || !(await fingerprintHex(workerPub)).startsWith(code)) {
      throw new UnlockError((EN ? "The fingerprint does not match the window key. Nothing was sent." : "Відбиток не збігається з ключем вікна. Нічого не надіслано."));
    }
  }
  const opened = await openKeyFile(file, passphrase);
  const s = suite();
  let text;
  try {
    const env = unb64(win.wrapped_share_b64);
    if (env[0] !== SUITE_BYTE) throw new Error("suite");
    const recipientKey = await s.kem.deserializePrivateKey(opened.privateRaw.buffer.slice(0));
    const pt = await s.open({ recipientKey, enc: env.slice(1, 33), info: shareInfo(ns, win.cycle_id, win.idx) }, env.slice(33));
    text = dec.decode(new Uint8Array(pt));
  } catch (e) {
    throw new UnlockError((EN ? `This file (fingerprint ${opened.fingerprint.slice(0, 8)}) does not decrypt your key share of this cycle. The fingerprint needed for this cycle is shown on the “Holder key” page; you may need an older file.` : `Цей файл (відбиток ${opened.fingerprint.slice(0, 8)}) не розшифровує вашу частину ключа цього циклу. Потрібний відбиток цього циклу вказано на сторінці «Ключ тримача»; можливо, потрібен старіший файл.`));
  } finally {
    opened.privateRaw.fill(0);
  }
  const p = text.split(":");
  if (p.length !== 5 || p[0] !== "fps1" || !/^[0-9a-f]{1,32}$/.test(p[1]) || String(Number(p[2])) !== p[2]
      || Number(p[2]) !== win.idx || p[4] !== win.cycle_fingerprint) {
    throw new UnlockError((EN ? "The key share does not match your seat or the published fingerprint of the cycle. Nothing was sent." : "Частина ключа не відповідає вашому місцю або опублікованому відбитку циклу. Нічого не надіслано."));
  }
  const pk = await s.kem.deserializePublicKey(workerPub.buffer.slice(0));
  const { enc: e, ct } = await s.seal({ recipientPublicKey: pk, info: unlockInfo(ns, win.cycle_id, win.window_id, win.idx) },
    enc.encode(text));
  const out = new Uint8Array(1 + e.byteLength + ct.byteLength);
  out[0] = SUITE_BYTE; out.set(new Uint8Array(e), 1); out.set(new Uint8Array(ct), 1 + e.byteLength);
  return { display: display4x4(p[4]), splitId: p[1], idx: win.idx, windowId: win.window_id, ciphertextB64: b64(out) };
}

// ---- page wiring (only in a browser page that has the unlock forms)
async function call(method, path, body, csrf) {
  const r = await fetch(path, { method, headers: { "content-type": "application/json", "x-csrf-token": csrf },
    body: body ? JSON.stringify(body) : undefined });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new UnlockError(data.error || (EN ? "Server error" : "Помилка сервера"));
  return data;
}

function wire(root) {
  const csrf = root.dataset.csrf;
  for (const form of root.querySelectorAll(".unlock-form")) {
    const q = (c) => form.querySelector(c);
    const say = (el, text, cls) => { el.textContent = text; el.className = (el.className.split(" ")[0] || "note") + " " + (cls || ""); el.hidden = false; };
    let prepared = null;
    q(".u-check").addEventListener("click", async () => {
      prepared = null; q(".u-send").hidden = true;
      try {
        const f = q(".u-file").files[0];
        if (!f) throw new UnlockError((EN ? "Choose the key file." : "Оберіть файл ключа."));
        const win = await call("GET", `/app/unlock/${form.dataset.cycle}/window`, null, csrf);
        prepared = await prepareConfirmation({ file: JSON.parse(await f.text()), passphrase: q(".u-pass").value,
          typedCode: q(".u-code")?.value, win, ns: root.dataset.ns, cycle: form.dataset.cycle,
          shownWindow: form.dataset.window, serviceRegistered: root.dataset.service === "1",
          pin: readPin(root.dataset.ns, root.dataset.email) });
        q(".u-pass").value = "";
        say(q(".u-fp"), (EN ? `Cycle key fingerprint: ${prepared.display} · seat ${prepared.idx} · split ${prepared.splitId}. Your file matches this cycle; there is nothing to compare by hand.` : `Відбиток ключа циклу: ${prepared.display} · місце ${prepared.idx} · розділення ${prepared.splitId}. Ваш файл підходить до цього циклу; звіряти вручну нічого не треба.`), "ok");
        q(".u-send").hidden = false;
        q(".u-msg").hidden = true;
      } catch (e) { say(q(".u-msg"), (EN ? "Not verified: " : "Не перевірено: ") + (e instanceof UnlockError ? e.message : (EN ? "the file or the passphrase did not work." : "файл або парольна фраза не підійшли.")), "bad"); }
    });
    q(".u-send").addEventListener("click", async () => {
      if (!prepared) return;
      try {
        await call("POST", `/app/unlock/${form.dataset.cycle}/share`, { window_id: prepared.windowId, ciphertext_b64: prepared.ciphertextB64 }, csrf);
        prepared = null;
        say(q(".u-msg"), (EN ? "Confirmed: the encrypted key share was accepted." : "Підтверджено: зашифровану частину ключа прийнято."), "ok");
        q(".u-send").hidden = true;
        setTimeout(() => location.reload(), 800);
      } catch (e) { say(q(".u-msg"), (EN ? "Not sent: " : "Не надіслано: ") + e.message, "bad"); }
    });
  }
}

if (typeof document !== "undefined") {
  const root = document.getElementById("unlock-root");
  if (root) wire(root);
}
