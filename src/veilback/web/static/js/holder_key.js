// Key holder page (RULES K2, K3, K6, K8). Browser WebCrypto only, no library, no storage: the X25519 key pair is made here,
// the private key is sealed under the holder's passphrase (PBKDF2-SHA256 600k + AES-256-GCM) into a downloaded JSON file
// and is never sent anywhere or kept in localStorage/IndexedDB/cookies. Not security audited.
// File format: {v:1, email, public_key_b64, fingerprint, kdf:"PBKDF2-SHA256", iter:600000, salt_b64,
// iv_b64, sealed_private_b64}; fingerprint = full SHA-256 hex of the raw public key.
const PKCS8_X25519_PREFIX = Uint8Array.from([0x30, 0x2e, 0x02, 0x01, 0x00, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x6e, 0x04, 0x22, 0x04, 0x20]);
export const ITER = 600000;
const enc = new TextEncoder();
const EN = typeof document !== "undefined" && document.documentElement.lang === "en";

export const b64 = (u8) => btoa(String.fromCharCode(...u8));
export const unb64 = (s) => Uint8Array.from(atob(s), (c) => c.charCodeAt(0));
const hex = (u8) => [...u8].map((b) => b.toString(16).padStart(2, "0")).join("");

/** `<namespace>/v<N>/`: the deployment's crypto label prefix (veilback/core/protocol.py); the page hands the namespace
 *  over as data-ns, nothing is hardcoded here. */
export function labelPrefix(ns, version) {
  if (typeof ns !== "string" || !/^[a-z0-9-]{3,40}$/.test(ns)) throw new Error("protocol namespace missing or invalid");
  return `${ns}/v${version}/`;
}

// HPKE info for a wrapped share; byte-identical to veilback/core/hpke.py share_info().
export const shareInfo = (ns, cycleId, idx) => enc.encode(`${labelPrefix(ns, 1)}share/${cycleId}/${idx}`);

// HPKE info for the confirmation challenge; byte-identical to veilback/core/holder_pop.py info_for().
export const popInfo = (ns, email, fingerprint) => enc.encode(`${labelPrefix(ns, 1)}holder-pop/${email.toLowerCase()}/${fingerprint}`);

/** Proof of possession: open the server's HPKE-sealed challenge with the private key from the opened file and return the
 *  plaintext. Same suite as the key shares; the vendored library is loaded only here (the page's import map pins it). */
export async function openPopChallenge(privateRaw, sealedB64, ns, email, fingerprint) {
  const { CipherSuite, DhkemX25519HkdfSha256, HkdfSha256, Aes128Gcm } = await import("../vendor/hpke-core-1.10.1/esm/mod.js");
  const s = new CipherSuite({ kem: new DhkemX25519HkdfSha256(), kdf: new HkdfSha256(), aead: new Aes128Gcm() });
  const env = unb64(sealedB64);
  if (env[0] !== 1) throw new Error("unsupported suite");
  const recipientKey = await s.kem.deserializePrivateKey(privateRaw.buffer.slice(0));
  return new Uint8Array(await s.open({ recipientKey, enc: env.slice(1, 33), info: popInfo(ns, email, fingerprint) }, env.slice(33)));
}

export async function fingerprintHex(publicRaw) {
  return hex(new Uint8Array(await crypto.subtle.digest("SHA-256", publicRaw)));
}

export async function generateHolderKey() {
  const kp = await crypto.subtle.generateKey({ name: "X25519" }, true, ["deriveBits"]);
  const publicRaw = new Uint8Array(await crypto.subtle.exportKey("raw", kp.publicKey));
  const pkcs8 = new Uint8Array(await crypto.subtle.exportKey("pkcs8", kp.privateKey));
  if (pkcs8.length !== 48 || !PKCS8_X25519_PREFIX.every((b, i) => pkcs8[i] === b)) throw new Error("unexpected key encoding");
  return { publicRaw, privateRaw: pkcs8.slice(16) };
}

async function derivePublic(privateRaw) {
  const pkcs8 = new Uint8Array(48);
  pkcs8.set(PKCS8_X25519_PREFIX);
  pkcs8.set(privateRaw, 16);
  const key = await crypto.subtle.importKey("pkcs8", pkcs8, { name: "X25519" }, true, ["deriveBits"]);
  const jwk = await crypto.subtle.exportKey("jwk", key);
  return Uint8Array.from(atob(jwk.x.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
}

async function passphraseKey(passphrase, salt, iter) {
  const base = await crypto.subtle.importKey("raw", enc.encode(passphrase), "PBKDF2", false, ["deriveKey"]);
  return crypto.subtle.deriveKey({ name: "PBKDF2", hash: "SHA-256", salt, iterations: iter }, base,
    { name: "AES-GCM", length: 256 }, false, ["encrypt", "decrypt"]);
}

export async function sealKeyFile(email, publicRaw, privateRaw, passphrase) {
  const salt = crypto.getRandomValues(new Uint8Array(16));
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const key = await passphraseKey(passphrase, salt, ITER);
  const sealed = new Uint8Array(await crypto.subtle.encrypt({ name: "AES-GCM", iv }, key, privateRaw));
  return { v: 1, email, public_key_b64: b64(publicRaw), fingerprint: await fingerprintHex(publicRaw), kdf: "PBKDF2-SHA256",
    iter: ITER, salt_b64: b64(salt), iv_b64: b64(iv), sealed_private_b64: b64(sealed) };
}

// K3: open the file with the passphrase and check that the private key really belongs to the public key the file names.
export async function openKeyFile(file, passphrase) {
  if (file.v !== 1 || file.kdf !== "PBKDF2-SHA256" || file.iter !== ITER) throw new Error("unsupported file");
  const key = await passphraseKey(passphrase, unb64(file.salt_b64), file.iter);
  const privateRaw = new Uint8Array(await crypto.subtle.decrypt({ name: "AES-GCM", iv: unb64(file.iv_b64) }, key, unb64(file.sealed_private_b64)));
  const publicRaw = await derivePublic(privateRaw);
  if (b64(publicRaw) !== file.public_key_b64 || (await fingerprintHex(publicRaw)) !== file.fingerprint) throw new Error("file mismatch");
  return { publicRaw, privateRaw, fingerprint: file.fingerprint };
}

// ---- page wiring (only in a browser page that has the holder form)
async function post(path, body, csrf) {
  const r = await fetch(path, { method: "POST", headers: { "content-type": "application/json", "x-csrf-token": csrf },
    body: JSON.stringify(body) });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || (EN ? "Server error" : "Помилка сервера"));
  return data;
}

function wire(root) {
  const csrf = root.dataset.csrf;
  const say = (id, text, cls) => { const el = root.querySelector(id); el.textContent = text; el.className = "note " + (cls || ""); el.hidden = false; };
  root.querySelector("#make-key").addEventListener("click", async () => {
    const pass = root.querySelector("#pass1").value;
    if (pass.length < 12) return say("#make-msg", (EN ? "Passphrase: at least 12 characters." : "Парольна фраза: щонайменше 12 символів."), "warn");
    if (pass !== root.querySelector("#pass2").value) return say("#make-msg", (EN ? "The passphrases do not match." : "Фрази не збігаються."), "warn");
    try {
      const { publicRaw, privateRaw } = await generateHolderKey();
      const file = await sealKeyFile(root.dataset.email, publicRaw, privateRaw, pass);
      await post("/app/holder/key", { public_key_b64: file.public_key_b64, fingerprint: file.fingerprint }, csrf);
      const a = document.createElement("a");
      a.href = URL.createObjectURL(new Blob([JSON.stringify(file)], { type: "application/json" }));
      a.download = `holder-key-${root.dataset.email.split("@")[0]}-${file.fingerprint.slice(0, 8)}.json`;
      a.click();
      say("#make-msg", (EN ? "The key is created and the file downloaded. Now choose that file below to check it." : "Ключ створено, файл завантажено. Тепер оберіть цей файл нижче, щоб перевірити файл."), "ok");
      root.querySelector("#verify-fp").textContent = file.fingerprint.slice(0, 16).replace(/(.{4})/g, "$1 ").trim();
      root.dataset.pendingFp = file.fingerprint;
      root.querySelector("#verify-card").hidden = false;
    } catch (e) { say("#make-msg", (EN ? "Could not create the key: " : "Не вдалося створити ключ: ") + e.message, "bad"); }
  });
  const verify = root.querySelector("#verify-key");
  if (verify) verify.addEventListener("click", async () => {
    try {
      const f = root.querySelector("#key-file").files[0];
      if (!f) return say("#verify-msg", (EN ? "Choose the key file." : "Оберіть файл ключа."), "warn");
      const opened = await openKeyFile(JSON.parse(await f.text()), root.querySelector("#pass3").value);
      if (opened.fingerprint !== root.dataset.pendingFp) throw new Error((EN ? "this is not the key waiting for confirmation" : "це не той ключ, що очікує підтвердження"));
      const ch = await post("/app/holder/key/challenge", { fingerprint: opened.fingerprint }, csrf);
      let answer;
      try { answer = await openPopChallenge(opened.privateRaw, ch.sealed_b64, root.dataset.ns, root.dataset.email, opened.fingerprint); }
      finally { opened.privateRaw.fill(0); }
      await post("/app/holder/key/verify", { fingerprint: opened.fingerprint, token_b64: ch.token_b64, response_b64: b64(answer) }, csrf);
      say("#verify-msg", (EN ? "File checked: the key is active. Keep the file offline." : "Файл перевірено: ключ активний. Збережіть файл офлайн."), "ok");
    } catch (e) { say("#verify-msg", (EN ? "Not verified: " : "Не перевірено: ") + e.message, "bad"); }
  });
}

if (typeof document !== "undefined") {
  const root = document.getElementById("holder-key");
  if (root) wire(root);
}
