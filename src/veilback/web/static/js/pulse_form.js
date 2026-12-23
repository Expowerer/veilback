// Pulse answer form (pulse slice 1; RULES F1-F4, F6, L1, T2 as in 360). ES module. The crypto is the 360 form's own code
// (answer_form.js: ballot message, partially blind ballot, HPKE envelope, padding, relay body, receipt), imported, not
// copied; this file only adds what differs for a pulse wave: one `pulse` signing key, the fixed target, payload
// v1-pulse (veilback/core/pulse_schema.py) and no "done" call. Nothing leaves the browser in plaintext: the answer is
// HPKE-encrypted and the ballot blind-signed before any call that carries them. Pure functions are exported for
// tests/test_pulse_form.py (node).
import {
  FlowError, b64, unb64, sha256hex, displayFingerprint, keyMatchesFingerprint, normCode, x25519Supported,
  ballotInfo, ballotMessage, blindBallot, finalizeBallot, encryptAnswer, relayBody, takeFragmentCode, codeInputError,
  receiptHash, addReceipt,
} from "./answer_form.js";

/** core/pulse_schema.py PULSE_TARGET and the wave's one key role (core/blind_ballot.py BALLOT_ROLES). */
export const PULSE_TARGET = "pulse", PULSE_ROLE = "pulse";
const enc = new TextEncoder();

/** F2 for a wave: SHA-256 over the SHA-256 digests of "pulse-keyset", the signing key (DER SPKI) and the HPKE key.
 *  Python: veilback/core/blind_ballot.py pulse_keyset_code. */
export async function pulseKeysetCode(signDer, hpkeRaw) {
  const parts = [enc.encode("pulse-keyset"), signDer, hpkeRaw];
  const all = new Uint8Array(32 * parts.length);
  for (let i = 0; i < parts.length; i++) all.set(new Uint8Array(await crypto.subtle.digest("SHA-256", parts[i])), 32 * i);
  return sha256hex(all);
}

/** core/pulse_schema.py TEXT_PAD_BYTES: the one size of every answer of a wave with an open question. */
export const TEXT_PAD_BYTES = 8 * 1024;

/** Payload v1-pulse, exactly what parse_pulse_answer accepts: scores are ints or null, no comment, `seg` empty or (a wave
 *  with segments) the person's own frozen label under the wave's dimension, `salt` = the base64 salt the relay derives the
 *  commitment from. `text` undefined: the wave has no open question. Otherwise (a string or null) it is sent and the
 *  payload is padded with spaces to one size, so writing something cannot be seen from the length. */
export function buildPulseAnswer(items, salt, attempt, label, dim, text) {
  const answers = items.map((i) => ({ q: String(i.q), score: Number.isInteger(i.score) ? i.score : null }));
  const seg = label ? { [dim || "department"]: label } : {};
  if (text === undefined) return JSON.stringify({ v: 1, kind: "pulse", salt, attempt, answers, seg });
  const json = JSON.stringify({ v: 1, kind: "pulse", salt, attempt, answers, seg, text });
  return json + " ".repeat(Math.max(0, TEXT_PAD_BYTES - enc.encode(json).length));
}

/** The scored questions of the form: {items, touched}. The open question is a fieldset too, but has no `data-q`: it is
 *  not an answer row (one row without a code makes the whole answer unreadable for the job). A blank is null; `touched`
 *  = at least one question got a choice, «no answer» included. */
export function readScores(sets) {
  let touched = false;
  const items = [...sets].filter((fs) => fs.dataset.q).map((fs) => {
    const picked = fs.querySelector("input[type=radio]:checked");
    touched = touched || Boolean(picked);
    return { q: fs.dataset.q, score: picked && picked.value !== "" ? Number(picked.value) : null };
  });
  return { items, touched };
}

/** F1: fetch the wave's two keys, check them against their fingerprints, compute the code. */
export async function verifyPulseKeys(cfg, io) {
  const k = await io.getJson(cfg.keysUrl);
  const sign = unb64(k.sign.public_key), hpke = unb64(k.hpke.public_key);
  if (!(await keyMatchesFingerprint(sign, k.sign.fingerprint))) throw new FlowError("keys-mismatch");
  if (hpke.length !== 32 || !(await keyMatchesFingerprint(hpke, k.hpke.fingerprint))) throw new FlowError("keys-mismatch");
  const code = await pulseKeysetCode(sign, hpke);
  return { sign, hpke, code, shown: [{ label: "pulse", fingerprint: k.sign.fingerprint },
    { label: "answers", fingerprint: k.hpke.fingerprint }, { label: "keys", fingerprint: displayFingerprint(code) }] };
}

// F6: per signed-in person (rh) and wave. Own prefixes, so the 360 page's clean-up (sv-ballot / sv-code) never touches
// them and this page never touches the 360 entries; receipts share the 360 key (one list per person and cycle).
export const pulseKey = (cfg) => `sv-pulse:${cfg.rh}:${cfg.cycleId}`;
export const pulseCodeKey = (cfg) => `sv-pcode:${cfg.rh}:${cfg.cycleId}`;
const load = (st, key) => { const v = st.getItem(key); return v ? JSON.parse(v) : {}; };
// The ballot in progress (prepared and blinded message, blinding inverse, signature, salt), by `pulseKey` in the tab's
// sessionStorage (`io.session`): it survives a reload of this tab and goes when the tab closes. Never in localStorage, never
// the answer itself. The server issues no second ballot (P21), so without it a reload would cost the person their vote.
/** Drops from this tab's storage every ballot of another person or of a wave that is no longer open for this one. */
export function wipeStaleBallots(session, rh, openCycles) {
  const keep = new Set(openCycles.map((c) => `sv-pulse:${rh}:${c}`));
  for (let i = session.length - 1; i >= 0; i--) {
    const k = session.key(i);
    if (k.startsWith("sv-pulse:") && !keep.has(k)) session.removeItem(k);
  }
}

/** Drops this person's pulse entries of waves that are no longer open for them (`openCycles` = launched wave ids), and
 *  any entry in which an older build of this page kept ballot secrets. */
export function wipeStalePulse(storage, rh, openCycles) {
  const open = new Set(openCycles), own = `sv-pulse:${rh}:`;
  for (let i = storage.length - 1; i >= 0; i--) {
    const k = storage.key(i);
    for (const p of [`sv-pulse:${rh}:`, `sv-pcode:${rh}:`]) if (k.startsWith(p) && !open.has(k.slice(p.length))) storage.removeItem(k);
    if (k.startsWith(own)) { const st = load(storage, k); if (!st.sent && !st.failed) storage.removeItem(k); }
  }
}

export function requirePulseCode(cfg, io, code) {
  const want = io.storage.getItem(pulseCodeKey(cfg));
  if (!want) throw new FlowError("need-code");
  if (normCode(want) !== code) throw new FlowError("keys-mismatch");
}

/** F4 for a wave. The blinded message, the signature and the salt are stored for this tab BEFORE the call that needs them, so
 *  a retry, also after a reload, sends the same blinded message (the server answers it with the same signature, 0058), the
 *  same ballot and the same commitment; the answer is encrypted afresh each try. L1: localStorage only ever holds `sent` or
 *  `failed`; the ballot is removed with either, and when the server refuses it because it issued another one. */
export function runPulseSubmit(cfg, items, io) {
  return io.withLock(pulseKey(cfg), () => submitLocked(cfg, items, io));
}
async function submitLocked(cfg, items, io) {
  const key = pulseKey(cfg);
  const drop = () => io.session.removeItem(key);
  const finish = (state) => { io.storage.setItem(key, JSON.stringify(state)); drop(); };
  const past = load(io.storage, key);
  if (past.sent || past.failed) drop(); // finished in another tab: a copy of the ballot here is of no use
  if (past.sent) return;
  if (past.failed) throw new FlowError("not-accepted");
  const k = await verifyPulseKeys(cfg, io); // F1: before anything is blinded or encrypted
  requirePulseCode(cfg, io, k.code);
  const info = ballotInfo(cfg.cycleId, PULSE_TARGET, PULSE_ROLE); // B7: the metadata the server signs for
  const st = load(io.session, key);
  const keep = () => io.session.setItem(key, JSON.stringify(st));
  if (!st.sig) {
    if (!st.blinded) {
      const msg = ballotMessage(cfg.cycleId, PULSE_TARGET, PULSE_ROLE, crypto.getRandomValues(new Uint8Array(32)));
      const { prepared, blindedMsg, inv } = await blindBallot(k.sign, msg, info);
      Object.assign(st, { prepared: b64(prepared), blinded: b64(blindedMsg), inv: b64(inv) });
      keep(); // before the call: if this fails, no ballot has been issued yet
    }
    let blindSig;
    try {
      blindSig = await io.postIssue(cfg.issueUrl, { blinded: st.blinded });
    } catch (e) {
      if (e.code === "already-issued") drop(); // another message was signed: this one never will be
      throw e;
    }
    st.sig = b64(await finalizeBallot(k.sign, unb64(st.prepared), info, unb64(blindSig), unb64(st.inv)));
    st.salt = b64(crypto.getRandomValues(new Uint8Array(32)));
    delete st.blinded; delete st.inv; // not needed once the signature is there
    keep();
  }
  const ciphertext = await encryptAnswer(k.hpke, cfg.ns, cfg.cycleId, buildPulseAnswer(items, st.salt, 0, cfg.seg, cfg.dim, cfg.open ? cfg.text || null : undefined));
  const receipt = cfg.receipt ? await receiptHash(unb64(st.prepared), cfg.ns) : null; // T2, TEST waves only (T7)
  try {
    await io.postSubmit(relayBody({
      cycleId: cfg.cycleId, reviewee: PULSE_TARGET, role: PULSE_ROLE, salt: unb64(st.salt),
      prepared: unb64(st.prepared), sig: unb64(st.sig), ciphertext,
    }));
  } catch (e) {
    if (e.code === "not-accepted") finish({ failed: true });
    throw e;
  }
  if (receipt) addReceipt(io.storage, cfg.rh, cfg.cycleId, receipt); // the hash only (T4)
  finish({ sent: true }); // L1
}

// --- browser wiring (not run under node)
const UK_MESSAGES = {
  "keys-mismatch": "Не вдалося перевірити захист опитування — нічого не надіслано. Повідомте HR.",
  "need-code": "Спершу вставте код ключів із повідомлення про запуск.",
  "network": "Немає звʼязку із сервером. Натисніть «Надіслати» ще раз. Не закривайте цю вкладку: бюлетень зберігається лише в ній. Після оновлення сторінки позначте відповіді знову.",
  "server": "Сервер тимчасово недоступний. Натисніть «Надіслати» ще раз за хвилину. Не закривайте цю вкладку: бюлетень зберігається лише в ній. Після оновлення сторінки позначте відповіді знову.",
  "not-allowed": "Для цього опитування немає дозволу, або його вже закрито. Оновіть сторінку.",
  "already-issued": "Бюлетень для цього опитування вже видано, повторно його не видають. Якщо ви починали в іншій вкладці, завершіть там.",
  "bad-signature": "Не вдалося підтвердити бюлетень. Нічого не надіслано. Повідомте HR.",
  "not-accepted": "Відповідь не прийнято. Повторно бюлетень для пульсу не видають.",
  "busy": "Ця відповідь уже надсилається в іншій вкладці.",
  "code-format": "Код має містити 64 шістнадцяткові символи (пробіли можна лишити).",
};

const EN_MESSAGES = {
  "keys-mismatch": "Could not verify the protection of the survey — nothing was sent. Tell HR.",
  "need-code": "First paste the key code from the launch message.",
  "network": "No connection to the server. Press “Send” again. Do not close this tab: the ballot is kept only there. After the page reloads, mark your answers again.",
  "server": "The server is temporarily unavailable. Press “Send” again in a minute. Do not close this tab: the ballot is kept only there. After the page reloads, mark your answers again.",
  "not-allowed": "There is no permission for this survey, or it is already closed. Refresh the page.",
  "already-issued": "A ballot for this survey has already been issued, it is not issued again. If you started in another tab, finish there.",
  "bad-signature": "Could not confirm the ballot. Nothing was sent. Tell HR.",
  "not-accepted": "The answer was not accepted. A pulse ballot is not issued again.",
  "busy": "This answer is already being sent in another tab.",
  "code-format": "The code must contain 64 hexadecimal characters (spaces may stay).",
};
const EN = typeof document !== "undefined" && document.documentElement?.lang === "en"; // tests stub `document`
const MESSAGES = EN ? EN_MESSAGES : UK_MESSAGES;
const SENT = EN ? "Your answer has been sent." : "Вашу відповідь надіслано.";

function browserIo(cfg) {
  const net = async (p) => { try { return await p; } catch { throw new FlowError("network"); } };
  const call = (url, init) => net(fetch(url, init));
  return {
    storage: window.localStorage,
    session: window.sessionStorage, // this tab only
    withLock(name, fn) {
      if (!navigator.locks) return fn();
      return navigator.locks.request("sv:" + name, { ifAvailable: true }, (lock) => {
        if (!lock) throw new FlowError("busy");
        return fn();
      });
    },
    async getJson(url) {
      const r = await call(url, { headers: { accept: "application/json" } });
      if (r.status === 403) throw new FlowError("not-allowed");
      if (!r.ok) throw new FlowError("server");
      return r.json();
    },
    async postIssue(url, payload) {
      const r = await call(url, { method: "POST", headers: { "x-csrf-token": cfg.csrf, "content-type": "application/json" }, body: JSON.stringify(payload) });
      if (r.status === 409) throw new FlowError("already-issued");
      if (r.status === 403) throw new FlowError("not-allowed");
      if (!r.ok) throw new FlowError("server");
      return (await net(r.text())).trim(); // the connection can also drop inside the body
    },
    async postSubmit(body) { // G1: no cookies to the relay
      const r = await call("/b/submit", { method: "POST", credentials: "omit", headers: { "content-type": "application/json" }, body });
      if (r.status === 400) throw new FlowError("not-accepted");
      if (!r.ok) throw new FlowError("server");
      const j = await net(r.json());
      if (j.status !== "stored" && j.status !== "already_stored") throw new FlowError("server");
    },
  };
}

async function init() {
  const root = document.getElementById("pf");
  if (!root) return;
  const d = root.dataset;
  const cfg = { ns: d.ns, cycleId: d.cycleId, csrf: d.csrf, rh: d.rh, receipt: d.receipt === "1", seg: d.seg ? JSON.parse(d.seg) : null,
    dim: d.dim, open: !!document.getElementById("pf-text"),
    keysUrl: `/app/pulse/answer/${d.cycleId}/keys`, issueUrl: `/app/pulse/answer/${d.cycleId}/ballot` };
  const form = document.getElementById("pf-form"), send = document.getElementById("pf-send"), status = document.getElementById("pf-status");
  const say = (text, cls) => { status.textContent = text; status.className = "small " + (cls || ""); };
  const lock = (on) => { for (const el of form.elements) if (el !== send) el.disabled = on; };
  const io = browserIo(cfg);

  const fragCode = takeFragmentCode(window.location, window.history); // first: the code leaves the address bar
  const open = JSON.parse(d.open || "[]");
  wipeStalePulse(io.storage, cfg.rh, open);
  wipeStaleBallots(io.session, cfg.rh, open);
  const st = load(io.storage, pulseKey(cfg));
  if (st.sent || st.failed) io.session.removeItem(pulseKey(cfg));
  if (st.sent) { lock(true); send.disabled = true; say(SENT); return; }
  if (!(await x25519Supported())) { // F3: no fallback
    document.getElementById("pf-unsupported").hidden = false;
    form.hidden = true;
    return;
  }
  let keys;
  try {
    keys = await verifyPulseKeys(cfg, io);
    document.getElementById("pf-fp-list").replaceChildren(...keys.shown.map((s) => {
      const li = document.createElement("li"), code = document.createElement("code");
      code.textContent = s.fingerprint; li.append(`${s.label}: `, code); return li;
    }));
    if (fragCode !== null) {
      if (fragCode !== keys.code) throw new FlowError("keys-mismatch");
      io.storage.setItem(pulseCodeKey(cfg), keys.code);
    } else if (io.storage.getItem(pulseCodeKey(cfg))) requirePulseCode(cfg, io, keys.code);
  } catch (e) { send.disabled = true; say(MESSAGES[e.code] || MESSAGES.server, "err"); return; }

  const ask = document.getElementById("pf-ask"), input = document.getElementById("pf-code"), msg = document.getElementById("pf-code-msg");
  const matched = () => { ask.hidden = true; msg.textContent = ""; send.disabled = false; document.getElementById("pf-secure").hidden = false; };
  if (io.storage.getItem(pulseCodeKey(cfg))) matched(); else { ask.hidden = false; send.disabled = true; }
  document.getElementById("pf-code-ok").addEventListener("click", () => {
    const bad = codeInputError(input.value, keys.code);
    if (bad) { msg.className = "small err"; msg.textContent = MESSAGES[bad]; return; }
    io.storage.setItem(pulseCodeKey(cfg), keys.code);
    matched();
  });
  if (st.failed) { lock(true); send.disabled = true; say(MESSAGES["not-accepted"], "err"); return; }

  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const { items, touched } = readScores(form.querySelectorAll("fieldset.q"));
    cfg.text = document.getElementById("pf-text")?.value.trim() || null;
    if (!touched && !cfg.text) {
      say(EN ? "You have not answered any question yet." : "Ви ще не відповіли на жодне питання.", "err");
      return;
    }
    send.disabled = true; lock(true); say(EN ? "Sending…" : "Надсилаємо…");
    try {
      await runPulseSubmit(cfg, items, io);
      say(SENT);
    } catch (e) {
      say(MESSAGES[e.code] || MESSAGES.server, "err");
      if (e.code === "network" || e.code === "server" || e.code === "busy") { send.disabled = false; lock(false); }
    }
  });
}

if (typeof document !== "undefined") init();
