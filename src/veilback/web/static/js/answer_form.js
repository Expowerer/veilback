// Answer form (RULES F1-F8, L1). ES module; imports ONLY the vendored files (SRI in vendor/MANIFEST.json, import map
// for @hpke/common in the page). Nothing leaves the browser in plaintext: the answer is HPKE-encrypted
// (H1/H2) and the ballot is blind-signed (B1/B6) before any network call that carries them.
// The pure functions are exported so tests/test_surveys_answer_form.py can run them under node.
import { CipherSuite, DhkemX25519HkdfSha256, HkdfSha256, Aes128Gcm } from "../vendor/hpke-core-1.10.1/esm/mod.js";
import { RSAPBSSA } from "../vendor/blindrsa-ts-0.4.6/lib/src/index.js";

/** `<namespace>/v<N>/`: the deployment's crypto label prefix (veilback/core/protocol.py). The page hands the namespace
 *  over as data-ns; nothing is hardcoded here. */
export function labelPrefix(ns, version) {
  if (typeof ns !== "string" || !/^[a-z0-9-]{3,40}$/.test(ns)) throw new Error("protocol namespace missing or invalid");
  return `${ns}/v${version}/`;
}
const SUITE_BYTE = 0x01; // H1
const enc = new TextEncoder(), dec = new TextDecoder();

export class FlowError extends Error {
  constructor(code) { super(code); this.code = code; }
}

export const b64 = (u8) => { let s = ""; for (const x of u8) s += String.fromCharCode(x); return btoa(s); };
export const unb64 = (s) => Uint8Array.from(atob(s), (c) => c.charCodeAt(0));
const hex = (u8) => [...u8].map((x) => x.toString(16).padStart(2, "0")).join("");

// --- what the browser keeps of the person's own answer (the draft of an unsent form, the copy of a sent one) is
// encrypted: AES-GCM with a non-extractable WebCrypto key kept in IndexedDB, one key per signed-in person, a new random
// nonce every time, the logical name of the entry (person, cycle, role, reviewee) as additional data. The name an entry
// is STORED under holds none of the last three (storedName below). It guards the stored text
// against a casual look and reading the browser's storage, not against whoever uses the same browser profile: the key is
// in that profile too. shell.js writes the same format when it converts an old plain copy; a test compares the two.
/** The key store in IndexedDB. `add` keeps the key that is already there, so two tabs end up with the same one. */
export function idbKeys(factory = globalThis.indexedDB) {
  const request = (r) => new Promise((ok, no) => { r.onsuccess = () => ok(r.result); r.onerror = () => no(r.error); });
  async function inStore(mode, run) {
    const open = factory.open("sv-seal", 1);
    open.onupgradeneeded = () => open.result.createObjectStore("keys");
    const db = await request(open);
    try { return await run(db.transaction("keys", mode).objectStore("keys")); } finally { db.close(); }
  }
  return {
    get: (name) => inStore("readonly", (s) => request(s.get(name))),
    add: (name, key) => inStore("readwrite", async (s) => {
      const held = await request(s.get(name));
      if (held) return held;
      await request(s.put(key, name));
      return key;
    }),
  };
}

export function makeVault(keys) {
  const params = (iv, aad) => ({ name: "AES-GCM", iv, additionalData: enc.encode(aad) });
  return {
    async seal(person, aad, value) {
      const key = (await keys.get(person))
        || (await keys.add(person, await crypto.subtle.generateKey({ name: "AES-GCM", length: 256 }, false, ["encrypt", "decrypt"])));
      const iv = crypto.getRandomValues(new Uint8Array(12));
      const data = await crypto.subtle.encrypt(params(iv, aad), key, enc.encode(JSON.stringify(value)));
      return { iv: b64(iv), data: b64(new Uint8Array(data)) };
    },
    /** The value, or null when it cannot be read (no key, another entry's data, changed data). Throws only when the key
     *  store itself does not answer, so that a passing fault does not delete anything. */
    async open(person, aad, box) {
      const key = await keys.get(person);
      if (!key) return null;
      try {
        return JSON.parse(dec.decode(await crypto.subtle.decrypt(params(unb64(box.iv), aad), key, unb64(box.data))));
      } catch { return null; }
    },
  };
}

export const browserVault = () => makeVault(idbKeys());

// --- the names of the draft and of the kept copy in the browser's storage. The logical name
// `sv-<kind>:<person>:<cycle>:<role>:<reviewee>` is stored as `sv-<kind>:<person>:<c>.<r>`: two HMACs (of the cycle and of
// the row) under a second non-extractable key of the same person, so the names say nothing about the cycle's kind, the
// role or the rated person. shell.js does the same; a test compares the two.
/** `{ row, cycle }`: what a row ("cycle:role:reviewee") and a cycle id are called in stored names. */
export async function nameTags(keys, person, rows, cycles) {
  const slot = `name:${person}`;
  const key = (await keys.get(slot))
    || (await keys.add(slot, await crypto.subtle.generateKey({ name: "HMAC", hash: "SHA-256" }, false, ["sign"])));
  const mac = async (text) => hex(new Uint8Array(await crypto.subtle.sign("HMAC", key, enc.encode(text))));
  const byCycle = new Map(), byRow = new Map();
  for (const c of new Set([...cycles, ...rows.map((r) => r.split(":")[0])])) byCycle.set(c, (await mac(`c\n${c}`)).slice(0, 16));
  for (const r of new Set(rows)) byRow.set(r, `${byCycle.get(r.split(":")[0])}.${(await mac(`r\n${r}`)).slice(0, 32)}`);
  return { hashed: true, row: (r) => byRow.get(r) ?? r, cycle: (c) => byCycle.get(c) ?? c };
}
/** No key store (then no draft and no copy is kept either): names stay as they are. */
export const PLAIN_NAMES = { hashed: false, row: (r) => r, cycle: (c) => c };
export async function storedName(keys, logical) {
  const [kind, person, ...rest] = logical.split(":"), row = rest.join(":");
  return `${kind}:${person}:${(await nameTags(keys, person, [row], [])).row(row)}`;
}
/** The browser storage with the given logical names (logical -> stored) redirected. An entry an earlier version left
 *  under its logical name is still read, and goes when the entry is next written or removed. */
export function namedStorage(raw, names) {
  return {
    getItem: (k) => (names.has(k) ? raw.getItem(names.get(k)) ?? raw.getItem(k) : raw.getItem(k)),
    setItem: (k, v) => { raw.setItem(names.get(k) ?? k, v); if (names.has(k)) raw.removeItem(k); },
    removeItem: (k) => { if (names.has(k)) raw.removeItem(names.get(k)); raw.removeItem(k); },
    get length() { return raw.length; },
    key: (i) => raw.key(i),
    nameOf: (k) => names.get(k) ?? k,
  };
}
/** Page load: the names this page works with. Puts `io.storage` behind them and returns the tags for the clean-up. */
export async function useStoredNames(cfg, io, rows, cycles) {
  const mine = `${cfg.cycleId}:${cfg.role}:${cfg.reviewee}`, raw = io.storage;
  const codes = `sv-code:${cfg.rh}:`;
  for (let i = 0; i < raw.length; i++) if (raw.key(i).startsWith(codes)) cycles = [...cycles, raw.key(i).slice(codes.length)];
  let tags;
  try { tags = await nameTags(io.keys, cfg.rh, [...rows, mine], cycles); } catch { return PLAIN_NAMES; }
  io.storage = namedStorage(raw, new Map([ballotKey(cfg), draftKey(cfg)].map((k) => [k, k.replace(mine, tags.row(mine))])));
  return tags;
}

/** True if this browser can encrypt, keep the key and read it back. */
export async function vaultWorks(vault) {
  try { return (await vault.open("probe", "probe", await vault.seal("probe", "probe", 1))) === 1; } catch { return false; }
}

// --- F1/F2: fingerprints (S2 display: first 16 hex chars of SHA-256 as 4 groups of 4)
export async function sha256hex(bytes) { return hex(new Uint8Array(await crypto.subtle.digest("SHA-256", bytes))); }
export const displayFingerprint = (h) => h.slice(0, 16).match(/.{4}/g).join(" ");
const norm = (s) => s.replace(/\s+/g, "").toLowerCase();
/** True iff the key bytes (DER SPKI for role keys, raw 32 bytes for the HPKE key) hash to the fingerprint. */
export async function keyMatchesFingerprint(keyBytes, fingerprint) {
  const full = await sha256hex(keyBytes), given = norm(String(fingerprint));
  // canonical stored form is the full SHA-256 hex (aggregate/unlock compare it); the 4x4 display form is also accepted
  return given.length === 64 ? given === full : given === norm(displayFingerprint(full));
}

// F2 (amended): the expected code comes from the launch announcement, not from the key endpoint. It is the FULL
// SHA-256 over the SHA-256 digests of the four role keys (DER SPKI, order below) and the HPKE key; the 4x4 form is
// display only. Python: veilback/core/blind_ballot.py keyset_code.
const ROLE_ORDER = ["self", "manager", "peer", "report"];
export const normCode = (s) => String(s).replace(/[\s:-]+/g, "").toLowerCase();
export const isFullCode = (s) => /^[0-9a-f]{64}$/.test(normCode(s));
export async function keysetCode(roleKeys, hpkeRaw) {
  const digests = [];
  for (const r of ROLE_ORDER) digests.push(new Uint8Array(await crypto.subtle.digest("SHA-256", roleKeys[r])));
  digests.push(new Uint8Array(await crypto.subtle.digest("SHA-256", hpkeRaw)));
  const all = new Uint8Array(32 * digests.length);
  digests.forEach((d, i) => all.set(d, 32 * i));
  return sha256hex(all);
}

/** F3: X25519 must exist in WebCrypto; there is no fallback. */
export async function x25519Supported() {
  try {
    await crypto.subtle.generateKey({ name: "X25519" }, false, ["deriveBits"]);
    return true;
  } catch { return false; }
}

// --- B6 message, B7 partially blind: blind, finalize
const cat = (parts) => {
  const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
  let at = 0;
  for (const p of parts) { out.set(p, at); at += p.length; }
  return out;
};
/** B7: the public metadata = len2||cycle || len2||reviewee || len2||role (veilback/core/blind_ballot.py ballot_info). */
export function ballotInfo(cycle, reviewee, role) {
  return cat([cycle, reviewee, role].flatMap((s) => {
    const raw = enc.encode(s);
    return [Uint8Array.of(raw.length >> 8, raw.length & 255), raw];
  }));
}
/** B6: the message = info || 32-byte nonce. */
export function ballotMessage(cycle, reviewee, role, nonce) {
  if (nonce.length !== 32) throw new Error("nonce must be 32 bytes");
  return cat([ballotInfo(cycle, reviewee, role), nonce]);
}
/** The prepared message is 32 random bytes || info || nonce. The info holds the cycle, the rated person and the role, and
 *  the page knows all three, so the browser keeps only the other 64 bytes (`pre`). Older entries hold `prepared`. */
export function packPrepared(prepared, info) {
  const fits = prepared.length === info.length + 64 && info.every((x, i) => prepared[32 + i] === x);
  return fits ? { pre: b64(cat([prepared.slice(0, 32), prepared.slice(32 + info.length)])) } : { prepared: b64(prepared) };
}
export function preparedOf(cfg, st) {
  if (!st.pre) return unb64(st.prepared);
  const pre = unb64(st.pre);
  return cat([pre.slice(0, 32), ballotInfo(cfg.cycleId, cfg.reviewee, cfg.role), pre.slice(32)]);
}
// RSAPBSSA-SHA384-PSS-Randomized, draft-irtf-cfrg-partially-blind-rsa-02 (vendored partially_blindrsa.js)
const rsa = () => RSAPBSSA.SHA384.PSS.Randomized();
const importRolePublicKey = (spki) =>
  crypto.subtle.importKey("spki", spki, { name: "RSA-PSS", hash: "SHA-384" }, true, ["verify"]);

export async function blindBallot(spki, message, info) {
  const prepared = rsa().prepare(message);
  const { blindedMsg, inv } = await rsa().blind(await importRolePublicKey(spki), prepared, info);
  return { prepared, blindedMsg, inv };
}

// Finalize + verify without WebCrypto RSA verify: the draft's derived public exponent is ~n/2 bits, which some
// engines (BoringSSL: 33-bit limit) refuse. BigInt does the one modular power; PSS is checked here (RFC 8017 9.1.2).
const toBig = (u8) => BigInt("0x" + (hex(u8) || "0"));
const fromBig = (x, len) => Uint8Array.from(x.toString(16).padStart(len * 2, "0").match(/../g).map((h) => parseInt(h, 16)));
function modPow(b, e, m) {
  let r = 1n; b %= m;
  for (; e > 0n; e >>= 1n, b = (b * b) % m) if (e & 1n) r = (r * b) % m;
  return r;
}
const sha384 = async (u8) => new Uint8Array(await crypto.subtle.digest("SHA-384", u8));
async function pbExponent(nBytes, info) { // draft 4.6 DerivePublicKey
  const lam = nBytes.length >> 1;
  const key = await crypto.subtle.importKey("raw", cat([enc.encode("key"), info, Uint8Array.of(0)]), "HKDF", false, ["deriveBits"]);
  const okm = new Uint8Array(await crypto.subtle.deriveBits(
    { name: "HKDF", hash: "SHA-384", salt: nBytes, info: enc.encode("PBRSA") }, key, (lam + 16) * 8));
  okm[0] &= 0x3f; okm[lam - 1] |= 1;
  return toBig(okm.slice(0, lam));
}
async function pssVerify(msg, em, emBits) { // SHA-384, MGF1-SHA-384, 48-byte salt
  const emLen = Math.ceil(emBits / 8), top = 8 * emLen - emBits;
  if (em.length < emLen || em.slice(0, em.length - emLen).some(Boolean)) return false;
  em = em.slice(em.length - emLen);
  if (emLen < 98 || em[emLen - 1] !== 0xbc) return false;
  const masked = em.slice(0, emLen - 49), h = em.slice(emLen - 49, emLen - 1);
  if (top && masked[0] >> (8 - top)) return false;
  let mask = new Uint8Array(0);
  for (let c = 0; mask.length < masked.length; c++) mask = cat([mask, await sha384(cat([h, Uint8Array.of(0, 0, c >> 8, c & 255)]))]);
  const db = masked.map((x, i) => x ^ mask[i]);
  db[0] &= 0xff >> top;
  const pad = emLen - 98;
  if (db.slice(0, pad).some(Boolean) || db[pad] !== 1) return false;
  const again = await sha384(cat([new Uint8Array(8), await sha384(msg), db.slice(pad + 1)]));
  return again.every((x, i) => x === h[i]);
}
export async function finalizeBallot(spki, prepared, info, blindSig, inv) {
  try {
    const jwk = await crypto.subtle.exportKey("jwk", await importRolePublicKey(spki));
    const nBytes = unb64(jwk.n.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - (jwk.n.length % 4)) % 4));
    const n = toBig(nBytes), k = nBytes.length;
    if (blindSig.length !== k || inv.length !== k) throw new Error("size");
    const s = (toBig(blindSig) * toBig(inv)) % n; // unblind
    const em = fromBig(modPow(s, await pbExponent(nBytes, info), n), k);
    if (await pssVerify(cat([enc.encode("msg"), Uint8Array.of(info.length >>> 24, (info.length >> 16) & 255, (info.length >> 8) & 255, info.length & 255), info, prepared]), em, 8 * k - 1)) {
      return fromBig(s, k);
    }
  } catch { /* falls through to the one error */ }
  throw new FlowError("bad-signature");
}

// --- answer plaintext (veilback/core/answer_schema.py) and HPKE envelope (H1/H2)
// Schema v2: the target and a per-answer salt live only inside the encrypted payload; the stored row
// holds SHA-256(cycle|reviewee|role|salt) that the relay derives from the same salt. `salt` is base64 of 32 bytes.
export function buildAnswer(reviewee, role, items, salt, attempt, edit) {
  const answers = items.map((i) => {
    const a = { q: i.q, score: i.score };
    const c = (i.comment ?? "").trim();
    if (c) a.comment = c;
    return a;
  });
  // v3: an answer that can be changed also says which ballot it is and which version (both encrypted with it)
  return JSON.stringify(edit ? { v: 3, reviewee, role, salt, ballot: edit.ballot, version: edit.version, attempt, answers }
    : { v: 2, reviewee, role, salt, attempt, answers });
}

// --- a changeable ballot: veilback/core/edit_ballot.py has the same labels and layouts
export const MAX_VERSIONS = 50;
const ECDSA = { name: "ECDSA", namedCurve: "P-256" };
const sha256 = async (u8) => new Uint8Array(await crypto.subtle.digest("SHA-256", u8));
const editLabel = (ns, name) => enc.encode(`${labelPrefix(ns, 2)}${name}\u0000`);
export const editNonce = (ns, publicKey) => sha256(cat([editLabel(ns, "edit-key"), publicKey]));
export const editBallotId = (ns, prepared) => sha256(cat([editLabel(ns, "edit-id"), prepared]));
/** The ballot's own one-time key pair: the public half is hashed into the ballot, the private half signs each version. */
export async function newEditKey() {
  const pair = await crypto.subtle.generateKey(ECDSA, true, ["sign", "verify"]);
  const raw = async (format, key) => new Uint8Array(await crypto.subtle.exportKey(format, key));
  return { key: b64(await raw("pkcs8", pair.privateKey)), pub: b64(await raw("raw", pair.publicKey)) };
}
export async function signVersion(ns, pkcs8, prepared, version, salt, ciphertext) {
  const data = cat([editLabel(ns, "edit-sig"), await sha384(prepared), Uint8Array.of(version), salt, await sha256(ciphertext)]);
  const key = await crypto.subtle.importKey("pkcs8", pkcs8, ECDSA, false, ["sign"]);
  return new Uint8Array(await crypto.subtle.sign({ name: "ECDSA", hash: "SHA-256" }, key, data));
}
/** H5: trailing spaces up to the next bucket (veilback/core/answer_schema.py PAD_BUCKETS; 46 KiB on top, as 48 KiB can't fit the relay body). */
export const PAD_BUCKETS = [2, 4, 8, 16, 32, 46].map((k) => k * 1024);
export function padBytes(u8) {
  const size = PAD_BUCKETS.find((n) => u8.length <= n);
  if (size === undefined) return u8;
  const out = new Uint8Array(size).fill(0x20);
  out.set(u8);
  return out;
}
export async function encryptAnswer(hpkeRaw, ns, cycleId, plaintext) {
  if (hpkeRaw.length !== 32) throw new FlowError("keys-mismatch");
  const suite = new CipherSuite({ kem: new DhkemX25519HkdfSha256(), kdf: new HkdfSha256(), aead: new Aes128Gcm() });
  const pk = await suite.kem.deserializePublicKey(hpkeRaw);
  const { enc: e, ct } = await suite.seal({ recipientPublicKey: pk, info: enc.encode(labelPrefix(ns, 1) + cycleId) }, padBytes(enc.encode(plaintext)));
  const out = new Uint8Array(1 + e.byteLength + ct.byteLength);
  out[0] = SUITE_BYTE; out.set(new Uint8Array(e), 1); out.set(new Uint8Array(ct), 1 + e.byteLength);
  return out;
}
/** Relay body (veilback/web/relay.py docstring); `message` is the prepared message the signature covers. `edit`
 *  ({publicKey, version, signature}) makes it the body of a changeable ballot, the same on the first send and later. */
export function relayBody({ cycleId, reviewee, role, salt, prepared, sig, ciphertext, edit }) {
  return JSON.stringify({
    cycle_id: cycleId, reviewee, role, salt: b64(salt), message: b64(prepared), signature: b64(sig),
    ciphertext: b64(ciphertext),
    ...(edit ? { key: b64(edit.publicKey), version: edit.version, version_signature: b64(edit.signature) } : {}),
  });
}

// --- F1/F2: fetch + check the keys; the caller shows `shown`
export async function verifyKeys(cfg, io) {
  const [kr, hr] = await Promise.all([io.getJson(cfg.keysUrl), io.getJson(cfg.hpkeUrl)]);
  const roleKeys = {}, shown = [];
  for (const k of kr.keys) {
    const der = unb64(k.public_key);
    if (!(await keyMatchesFingerprint(der, k.fingerprint))) throw new FlowError("keys-mismatch");
    roleKeys[k.role] = der; shown.push({ label: k.role, fingerprint: k.fingerprint });
  }
  const hpke = unb64(hr.public_key);
  if (hpke.length !== 32 || !(await keyMatchesFingerprint(hpke, hr.fingerprint))) throw new FlowError("keys-mismatch");
  shown.push({ label: "answers", fingerprint: hr.fingerprint });
  if (!ROLE_ORDER.every((r) => roleKeys[r])) throw new FlowError("keys-mismatch");
  const code = await keysetCode(roleKeys, hpke);
  shown.push({ label: "keys", fingerprint: displayFingerprint(code) });
  return { roleKeys, hpke, shown, code };
}
/** F2: the keys must hash to the code the person pasted from the announcement (stored once per cycle). */
export function requireCode(cfg, io, code) {
  const want = io.storage.getItem(codeKey(cfg));
  if (!want) throw new FlowError("need-code");
  if (normCode(want) !== code) throw new FlowError("keys-mismatch");
  if (announcedCodes(cfg, io).some((c) => c !== code)) throw new FlowError("code-conflict"); // a link opened since the page load
}

/** F2: the launch link carries the code in its URL fragment (`#k=<64 hex>`; a fragment never reaches
 *  the server). Read it and remove it from the address bar before anything else; returns the normalised code, "" when
 *  the fragment carries a `k` that is not a full code, or null when there is no `#k=`. */
export function takeFragmentCode(loc, hist) {
  const m = /(?:^#|&)k=([^&]*)/.exec(loc.hash || "");
  if (!m) return null;
  hist.replaceState(null, "", loc.pathname + loc.search);
  return isFullCode(m[1]) ? normCode(m[1]) : "";
}
/** The page takes a code from its own link (`#k=`) only in test and dev, where the template says so. In a real cycle the code
 *  comes from the holders' link or is pasted: a redirect to this page with a code must not count as one. */
export const ownLinkCode = (dataset, fragCode) => (dataset.codeLink === "1" ? fragCode : null);
/** The fragment code is stored (same key as a pasted one) only if the keys hash to it; otherwise it is the one error. */
export function adoptFragmentCode(cfg, io, fragCode, keysCode) {
  if (fragCode !== keysCode) throw new FlowError("keys-mismatch");
  io.storage.setItem(codeKey(cfg), keysCode);
}

/** The code(s) of the holders' link that announce_code.js kept for this cycle: none, one, or two different ones. */
export const announcedKey = (cycleId) => `sv-announced:${cycleId}`;
const announcedCodes = (cfg, io) => (io.storage.getItem(announcedKey(cfg.cycleId)) || "").split(" ").filter(Boolean);

/** Page load, before anything can be sent: every code this browser holds for the cycle (accepted earlier, from the holders'
 *  link, from this page's fragment) must be one and the same, and the keys must hash to it. Two different codes are a
 *  conflict even if one of them fits the keys: neither replaces the other. Returns false when there is no code yet. */
export function settleCode(cfg, io, fragCode, keysCode) {
  const accepted = io.storage.getItem(codeKey(cfg));
  const codes = new Set([...(accepted ? [normCode(accepted)] : []), ...announcedCodes(cfg, io), ...(fragCode ? [fragCode] : [])]);
  if (codes.size > 1) throw new FlowError("code-conflict");
  if (!codes.size && fragCode === null) return false;
  adoptFragmentCode(cfg, io, fragCode === "" ? "" : [...codes][0], keysCode);
  return true;
}
/** Only on the person's own click: drop every code held for this cycle and ask again. */
export function forgetCode(cfg, io) {
  io.storage.removeItem(codeKey(cfg));
  io.storage.removeItem(announcedKey(cfg.cycleId));
}

/** The code box: the MESSAGES key for what is wrong with the pasted text, or null when it equals the keys' code. */
export function codeInputError(text, keysCode) {
  if (!isFullCode(text)) return "code-format";
  return normCode(text) === keysCode ? null : "keys-mismatch";
}

const load = (st, key) => { const v = st.getItem(key); return v ? JSON.parse(v) : {}; };
// F6: browser state is per signed-in reviewer (rh = the server's hash of the reviewer).
export const ballotKey = (cfg) => `sv-ballot:${cfg.rh}:${cfg.cycleId}:${cfg.role}:${cfg.reviewee}`;
export const codeKey = (cfg) => `sv-code:${cfg.rh}:${cfg.cycleId}`;
const wipe = (st) => { for (const f of Object.keys(st)) delete st[f]; };
/** An entry holds a copy of the sent answer: encrypted (`sealed`), or in plain text as an earlier version left it. */
const hasCopy = (st) => !!(st.sealed || st.answers);
/** The answers, encrypted for this entry, or null when this browser cannot do it (then no copy is kept). */
async function sealFor(cfg, io, answers) {
  try { return await io.vault.seal(cfg.rh, ballotKey(cfg), answers); } catch { return null; }
}
/** The answers of the kept copy, or null when there is none or it cannot be read. */
export async function openCopy(cfg, io) {
  const st = load(io.storage, ballotKey(cfg));
  if (!st.sealed) return st.answers || null;
  try { return await io.vault.open(cfg.rh, ballotKey(cfg), st.sealed); } catch { return null; }
}

/** A copy of a sent answer that is past the cycle's deadline is not kept (shell.js does the same on every page). */
const expired = (st) => !!st.until && Date.parse(st.until) < Date.now();

/** A deadline can move after an answer was sent: the drafts and kept copies of this reviewer take the date the page carries now
 *  (`deadlines` = cycle id -> ISO date), before anything is judged as past it. */
export function moveDeadlines(storage, rh, deadlines, tags = PLAIN_NAMES) {
  const byCycle = {};
  for (const [c, until] of Object.entries(deadlines)) byCycle[c] = byCycle[tags.cycle(c)] = until;
  for (let i = storage.length - 1; i >= 0; i--) {
    const k = storage.key(i), draft = k.startsWith(`sv-draft:${rh}:`);
    if (!draft && !k.startsWith(`sv-ballot:${rh}:`)) continue;
    const st = load(storage, k), until = byCycle[k.split(":")[2].split(".")[0]];
    if ((draft || hasCopy(st)) && until && st.until !== until) storage.setItem(k, JSON.stringify({ ...st, until }));
  }
}

/** F6: page load. Drops this reviewer's entries of rows that are done (except a kept copy of the answer, until its
 *  deadline) or whose cycle is not launched (`openRows` / `sentRows` = "cycle:role:reviewee" of the launched rows
 *  that are not done / done). */
export function wipeStale(storage, rh, openRows, sentRows = [], tags = PLAIN_NAMES) {
  const both = (rows) => new Set([...rows, ...rows.map(tags.row)]); // an entry may still be under its logical name
  const open = both(openRows), sent = both(sentRows), cycles = new Set(openRows.map((r) => r.split(":")[0]));
  const prefix = `sv-ballot:${rh}:`, drafts = `sv-draft:${rh}:`;
  // without the names key a stored name cannot be told from a stale one: leave it (the deadline still clears it)
  const unknown = (row) => !tags.hashed && !row.includes(":");
  let skipped = false;
  for (let i = storage.length - 1; i >= 0; i--) {
    const k = storage.key(i);
    const draft = k.startsWith(drafts);
    if (!draft && !k.startsWith(prefix)) continue;
    const row = k.slice((draft ? drafts : prefix).length);
    if (unknown(row)) {
      skipped = true;
      if (expired(load(storage, k))) storage.removeItem(k);
      continue;
    }
    // a draft goes once its row is sent, not open any more, or the deadline has passed
    if (draft) { if (!open.has(row) || expired(load(storage, k))) storage.removeItem(k); continue; }
    const st = open.has(row) || sent.has(row) ? load(storage, k) : null;
    const copy = !!st && hasCopy(st);
    if (copy && !expired(st)) cycles.add(row.split(/[.:]/)[0]); // its cycle's code is still needed to change it
    if (!st || (copy ? expired(st) : !open.has(row))) storage.removeItem(k);
  }
  for (let i = storage.length - 1; i >= 0; i--) {
    const k = storage.key(i), cycle = k.slice(`sv-code:${rh}:`.length);
    if (k.startsWith(`sv-code:${rh}:`) && !skipped && !cycles.has(cycle) && !cycles.has(tags.cycle(cycle))) storage.removeItem(k);
  }
}
/** T2: receipt of one ballot = SHA-256("<namespace>/v1/receipt/" + SHA-384(finalized message)), hex.
 *  The relay's spent token is that SHA-384 (B3). */
export async function receiptHash(prepared, ns) {
  const token = new Uint8Array(await crypto.subtle.digest("SHA-384", prepared));
  const pre = new TextEncoder().encode(labelPrefix(ns, 1) + "receipt/");
  const msg = new Uint8Array(pre.length + token.length); msg.set(pre); msg.set(token, pre.length);
  return [...new Uint8Array(await crypto.subtle.digest("SHA-256", msg))].map((x) => x.toString(16).padStart(2, "0")).join("");
}
/** L1/T4 exception: its own per-reviewer, per-cycle key; unlabeled (a sorted list of hashes, no reviewee, role or
 *  question). wipeStale never touches it; receipt.js removes entries once the check found them. */
export const receiptKey = (rh, cycleId) => `sv-receipt:${rh}:${cycleId}`;
export function addReceipt(storage, rh, cycleId, hash) {
  const k = receiptKey(rh, cycleId), list = new Set(load(storage, k).list || []);
  list.add(hash);
  storage.setItem(k, JSON.stringify({ list: [...list].sort() })); // sorted: the order does not tell when each was sent
}
/** F6: "discard this attempt". */
export const discardAttempt = (storage, cfg) => storage.removeItem(ballotKey(cfg));

/** F4. Retry-safe: the blinded message, the signature, the ballot's key and the salt are stored before the call that
 *  needs them, so a retry sends the SAME ballot. Each try is a new version and is encrypted afresh; the version is
 *  saved before the send, so no two different answers ever carry the same one.
 *  F6: one send at a time (Web Lock), "not accepted" is final, a re-issued ballot starts clean.
 *  L1: the answer is never stored before the relay has it. After "stored" everything but `sent` is wiped, before
 *  "done" is called; only with `cfg.keep` (the person's choice) a copy of the answer and what is needed to send a
 *  later version stays until the deadline, the close or "remove from this device". */
export function runSubmit(cfg, items, io) {
  return io.withLock(ballotKey(cfg), () => submitLocked(cfg, items, io));
}

/** One version, encrypted and posted. `st` has the ballot (prepared, sig, salt; key, pub, n for a changeable one). */
async function sendVersion(cfg, st, items, hpke, io) {
  const prepared = preparedOf(cfg, st), salt = unb64(st.salt), edit = st.key ? { version: st.n } : null;
  if (edit) edit.ballot = b64(await editBallotId(cfg.ns, prepared));
  // J8: attempt = ballot generation; re-encrypted on every try, held in memory only
  const ciphertext = await encryptAnswer(hpke, cfg.ns, cfg.cycleId,
    buildAnswer(cfg.reviewee, cfg.role, items, st.salt, Number(cfg.gen) || 0, edit));
  if (edit) {
    edit.publicKey = unb64(st.pub);
    edit.signature = await signVersion(cfg.ns, unb64(st.key), prepared, st.n, salt, ciphertext);
  }
  return io.postSubmit(relayBody({
    cycleId: cfg.cycleId, reviewee: cfg.reviewee, role: cfg.role, salt, prepared, sig: unb64(st.sig), ciphertext, edit,
  }));
}

/** The kept copy of this ballot's sent answer, or null (none, or of an earlier ballot generation). */
export function keptCopy(storage, cfg) {
  const st = load(storage, ballotKey(cfg));
  return st.sent && hasCopy(st) && st.key && st.gen === cfg.gen && !expired(st) ? st : null;
}

/** A later version of a sent answer, from this browser's copy. No new permit, and "done" is not called again. The keys
 *  checked at page load (`cfg.keys`; a launched cycle's keys are fixed) are used again, so saving sends nothing to the
 *  web server: only the relay, without cookies, hears of it. */
export function runEdit(cfg, items, io) {
  return io.withLock(ballotKey(cfg), () => editLocked(cfg, items, io));
}
async function editLocked(cfg, items, io) {
  const key = ballotKey(cfg), st = keptCopy(io.storage, cfg);
  if (!st) throw new FlowError("no-copy");
  if (st.n >= MAX_VERSIONS) throw new FlowError("too-many");
  const k = cfg.keys || await verifyKeys(cfg, io);
  requireCode(cfg, io, k.code);
  const sealed = await sealFor(cfg, io, items);
  if (!sealed) throw new FlowError("no-seal");
  const before = { n: st.n, sealed: st.sealed, answers: st.answers, unconfirmed: st.unconfirmed };
  const save = () => io.storage.setItem(key, JSON.stringify(st));
  Object.assign(st, { n: st.n + 1, sealed, unconfirmed: true });
  delete st.answers;
  save(); // before the send: if the reply is lost, the copy shows what may be counted and the next try is newer
  let status;
  try {
    status = await sendVersion(cfg, st, items, k.hpke, io);
  } catch (e) {
    // refused (closed cycle or deadline): the earlier version stays the one that counts, the number is not used up
    if (e.code === "not-accepted" || e.code === "past-deadline") {
      Object.assign(st, before);
      save();
      throw new FlowError("change-refused");
    }
    throw e;
  }
  // the relay already holds this version or a later one (an older copy of the browser profile): these answers were
  // not taken. The copy stays marked, and the next try has a higher version.
  if (status === "already_stored") throw new FlowError("not-confirmed");
  delete st.unconfirmed;
  save();
}
/** Only on the person's own click. Without the copy the sent answer can no longer be seen or changed. */
export function removeCopy(storage, cfg) {
  const st = load(storage, ballotKey(cfg));
  // "done" not yet told to the server: only the note that the answer is sent stays, so the next press can finish
  if (st.sent && !st.done) storage.setItem(ballotKey(cfg), JSON.stringify({ gen: st.gen, sent: true }));
  else storage.removeItem(ballotKey(cfg));
}

async function submitLocked(cfg, items, io) {
  const key = ballotKey(cfg);
  const st = load(io.storage, key);
  const save = () => io.storage.setItem(key, JSON.stringify(st));
  if (st.gen !== undefined && st.gen !== cfg.gen) wipe(st); // F6: state of an earlier ballot generation (re-issue)
  if (st.failed) throw new FlowError("not-accepted"); // F6: final until the person discards the attempt
  if (st.sent && st.done) throw new FlowError("already-sent"); // another tab sent it: reload to see or change it
  if (!st.sent) {
    const k = await verifyKeys(cfg, io); // F1: before anything is blinded or encrypted
    requireCode(cfg, io, k.code);
    // a second manager's ballot is signed with the manager key, under its own metadata (`info` below names the role)
    const roleKey = k.roleKeys[cfg.role === "manager2" ? "manager" : cfg.role];
    const info = ballotInfo(cfg.cycleId, cfg.reviewee, cfg.role); // B7: the metadata the signer signs for
    if (!st.sig) {
      if (!st.blinded) {
        const pair = await newEditKey(); // the nonce is its hash: the ballot carries the key, blinded
        const msg = ballotMessage(cfg.cycleId, cfg.reviewee, cfg.role, await editNonce(cfg.ns, unb64(pair.pub)));
        const { prepared, blindedMsg, inv } = await blindBallot(roleKey, msg, info);
        Object.assign(st, { gen: cfg.gen, ...packPrepared(prepared, info), blinded: b64(blindedMsg), inv: b64(inv), ...pair });
        save();
      }
      let blindSig;
      try {
        blindSig = await io.postIssue(cfg.issueUrl, { reviewee: cfg.reviewee, role: cfg.role, blinded: st.blinded });
      } catch (e) {
        if (e.code === "already-issued") io.storage.removeItem(key); // B8: another blinded message was issued; ours is stale
        throw e;
      }
      st.sig = b64(await finalizeBallot(roleKey, preparedOf(cfg, st), info, unb64(blindSig), unb64(st.inv)));
      save();
    }
    if (!st.salt) { // P5: only the salt is kept, so a retry sends the same commitment (J3); never the ciphertext
      st.salt = b64(crypto.getRandomValues(new Uint8Array(32)));
      save();
    }
    delete st.ciphertext; // a state saved by an older build: drop it, the answer is encrypted afresh below
    // a permit taken by an older build has no key: it is sent the old way and cannot be changed
    if (st.key) { st.n = (st.n || 0) + 1; save(); }
    if (st.n > MAX_VERSIONS) throw new FlowError("too-many");
    const receipt = cfg.receipt ? await receiptHash(preparedOf(cfg, st), cfg.ns) : null; // T2, TEST cycles only (T7)
    const sealed = cfg.keep && st.key ? await sealFor(cfg, io, items) : null; // held in memory until the relay has it
    try {
      await sendVersion(cfg, st, items, k.hpke, io);
    } catch (e) {
      // the relay says the deadline has passed (never judged by this device's clock): the permit and the salt stay for
      // an extension, and the refused try does not use up a version number
      if (e.code === "past-deadline" && st.key) { st.n -= 1; save(); }
      if (e.code === "not-accepted") { wipe(st); st.failed = true; save(); }
      throw e;
    }
    if (receipt) addReceipt(io.storage, cfg.rh, cfg.cycleId, receipt); // L1 exception (T4): the hash only
    const copy = sealed ? { gen: st.gen, ...(st.pre ? { pre: st.pre } : { prepared: st.prepared }), sig: st.sig, salt: st.salt, key: st.key,
      pub: st.pub, n: st.n, sealed, ...(cfg.until ? { until: cfg.until } : {}) } : {};
    wipe(st); Object.assign(st, copy, { sent: true }); save(); // L1
    io.storage.removeItem(draftKey(cfg)); // the relay has the answer: the draft goes
  }
  await io.postDone(); // G5; on failure the next try skips straight here
  if (hasCopy(st)) { st.done = true; save(); } else io.storage.removeItem(key);
}

// --- the draft of an unsent form. Browser only: no request, nothing the server could see. Encrypted like the kept copy
// (above), with the form's version added to the additional data.
export const draftKey = (cfg) => `sv-draft:${cfg.rh}:${cfg.cycleId}:${cfg.role}:${cfg.reviewee}`;
const draftAad = (cfg) => `${draftKey(cfg)}\n${cfg.form}`;
/** Changes when the questions do. `shape` = one list per question: id, open, required, wording, has a comment box. */
export const formVersion = (shape) => sha256hex(enc.encode(JSON.stringify(shape)));

/** The draft's fields ([{q, v, c}]), or null. One that belongs to other questions, is past the deadline or cannot be
 *  read is deleted. */
export async function loadDraft(cfg, io) {
  const name = draftKey(cfg), raw = io.storage.getItem(name);
  if (!raw) return null;
  let fields = null;
  try {
    const st = JSON.parse(raw);
    if (st.form === cfg.form && !expired(st)) fields = await io.vault.open(cfg.rh, draftAad(cfg), st);
  } catch (e) {
    if (!(e instanceof SyntaxError)) return null; // the key store did not answer: keep it for later
  }
  if (!fields) io.storage.removeItem(name);
  return fields;
}

/** Saves one after another; `stop` and `remove` also cancel a save that is still encrypting. `tell` gets the state:
 *  "saved", "past" (deadline), "failed" or "" (nothing is kept). */
export function drafter(cfg, io, tell = () => {}) {
  let turn = 0, stopped = false, chain = Promise.resolve();
  const drop = (state) => { io.storage.removeItem(draftKey(cfg)); tell(state); };
  const stale = (mine) => stopped || mine !== turn || !!load(io.storage, ballotKey(cfg)).sent;
  return {
    save(fields) {
      const mine = ++turn;
      chain = chain.then(async () => {
        if (stale(mine)) return;
        if (expired(cfg)) return drop("past");
        if (fields.every((f) => f.v === null && !f.c)) return drop("");
        const box = await io.vault.seal(cfg.rh, draftAad(cfg), fields);
        if (stale(mine)) return;
        io.storage.setItem(draftKey(cfg), JSON.stringify({ form: cfg.form, ...(cfg.until ? { until: cfg.until } : {}), ...box }));
        tell("saved");
      }).catch(() => tell("failed"));
      return chain;
    },
    stop() { stopped = true; turn++; },
    resume() { stopped = false; },
    remove() { turn++; drop(""); },
  };
}

export const hasPending = (storage, cfg) => !!storage.getItem(ballotKey(cfg));
/** What a freshly loaded page finds of an earlier try: "failed" (final), "sent" (only the last step is missing) or
 *  "refill" (a permit without an answer: the answer is never stored, so locked fields would send blanks); else null. */
export function earlierTry(storage, cfg) {
  if (!hasPending(storage, cfg)) return null;
  const st = load(storage, ballotKey(cfg));
  return st.failed ? "failed" : st.sent ? "sent" : "refill";
}

/** The numbers (from 1) of the required questions still unanswered. A score question needs a score or "cannot rate",
 *  an open one needs words. Checked here only: the server cannot read an answer. */
export function missingRequired(fields) {
  return fields.flatMap((f, i) => (f.required && (f.open ? !f.text.trim() : !f.picked) ? [i + 1] : []));
}

// --- hints on free text before sending: plain rules, run here only. Nothing is stored or sent, and the same button
// pressed again sends the text as it is.
const EXAMPLE_WORDS = ["наприклад", "приклад", "коли", "під час", "якось", "минул", "разу", "випадк", "for example",
  "e.g.", "for instance", "when ", "during", "last ",
  "після", "вчора", "на нарад", "на зустріч", "на демо", "на проєкт", "у проєкті", "в проєкті",
  "at the meeting", "at the demo", "on the project"];
// matched at the start of a word only: months and weeks
const TIME_WORDS = ["січн", "лютому", "лютого", "берез", "квітн", "травн", "червн", "липн", "серпн", "вересн", "жовтн",
  "листопад", "грудн", "тижн", "тижд", "january", "february", "april", "june", "july", "august", "september",
  "october", "november", "december", "yesterday", "after", "week"];
// stems of words that describe a person, not what they did
const PERSON_WORDS = ["лінив", "ледач", "тупий", "тупа", "дурн", "безвідповідальн", "неорганізован", "неуважн", "токсичн",
  "агресивн", "пасивн", "некомпетентн", "конфліктн", "зарозуміл", "нахабн", "байдуж", "грубий", "груба", "молодець",
  "lazy", "stupid", "dumb", "careless", "irresponsible", "toxic", "rude", "arrogant", "incompetent", "aggressive",
  "passive", "useless"];

/** Which hints a comment gets: "short", "example", "person". An empty text gets none. `open` = an open question,
 *  where no example is asked for. */
export function textHints(text, open = false) {
  const low = String(text).toLowerCase();
  const words = low.match(/[\p{L}\p{N}'ʼ’-]+/gu) || [];
  if (!words.length) return [];
  const out = [];
  if (words.length < 4) out.push("short");
  else if (!open && words.length < 15 && !/\d/.test(low) && !EXAMPLE_WORDS.some((w) => low.includes(w))
    && !words.some((w) => TIME_WORDS.some((t) => w.startsWith(t)))) out.push("example");
  if (words.some((w) => PERSON_WORDS.some((p) => w.startsWith(p)))) out.push("person");
  return out;
}

// --- browser wiring (not run under node)
const EN = typeof document !== "undefined" && document.documentElement?.lang === "en";
const RESET_WARNING = EN
  ? " The ‘Check the code again’ button erases the saved code: press it only when HR confirms the correct code."
  : " Кнопка «Перевірити код заново» стирає збережений код: натискайте її лише тоді, коли HR підтвердить правильний код.";
const MESSAGES = EN ? {
  "keys-mismatch": "Could not verify the cycle’s protection — nothing was sent. Tell HR.",
  "need-code": "First open the link with the cycle code or paste the code into the field above.",
  "code-conflict": "Two different codes were received for this cycle, so nothing was sent. Tell HR. Only when HR confirms the correct code, press ‘Check the code again’.",
  "network": "No connection to the server. Nothing is lost: press ‘Send’ again, the same answer will be sent.",
  "past-deadline": "The deadline has passed, the answer was not accepted. If the deadline is extended, open this page again and send it.",
  "server": "The server is temporarily unavailable. Press ‘Send’ again in a minute.",
  "not-allowed": "There is no permission for this review, or the cycle is already closed. Refresh the page or contact HR.",
  "already-issued": "A permit for this review has already been issued. If the answer did not arrive, contact HR.",
  "bad-signature": "Could not confirm the permit to answer. Nothing was sent. Tell HR.",
  "not-accepted": "The answer was not accepted, this attempt is finished. Press ‘Discard this attempt’; to send an answer again, contact HR (a new anonymous permit is needed).",
  "busy": "This answer is already being sent in another tab.",
  "code-format": "The code must have 64 hexadecimal characters (spaces can stay).",
  "already-sent": "This answer has already been sent. Reload the page to see or change it.",
  "no-copy": "This browser no longer keeps a copy of the answer, so it cannot be changed here. Reload the page.",
  "too-many": "This answer has been changed too many times. The last version sent counts.",
  "change-refused": "Changes are no longer accepted. The version sent earlier stays and counts.",
  "not-confirmed": "The change is not confirmed. Press ‘Save changes’ again.",
  "no-seal": "This browser cannot encrypt the copy on the device, so the change was not sent.",
} : {
  "keys-mismatch": "Не вдалося перевірити захист циклу — нічого не надіслано. Повідомте HR.",
  "need-code": "Спершу відкрийте посилання з кодом циклу або вставте код у поле вище.",
  "code-conflict": "Для цього циклу отримано два різні коди, тому нічого не надіслано. Повідомте HR. Лише коли HR підтвердить правильний код, натисніть «Перевірити код заново».",
  "network": "Немає звʼязку із сервером. Нічого не втрачено: натисніть «Надіслати» ще раз, буде надіслано ту саму відповідь.",
  "past-deadline": "Дедлайн минув, відповідь не прийнято. Якщо дедлайн продовжать, відкрийте цю сторінку знову й надішліть її.",
  "server": "Сервер тимчасово недоступний. Натисніть «Надіслати» ще раз за хвилину.",
  "not-allowed": "Для цього оцінювання немає дозволу, або цикл уже закрито. Оновіть сторінку або зверніться до HR.",
  "already-issued": "Дозвіл для цього оцінювання вже видано. Якщо відповідь не дійшла, зверніться до HR.",
  "bad-signature": "Не вдалося підтвердити дозвіл на відповідь. Нічого не надіслано. Повідомте HR.",
  "not-accepted": "Відповідь не прийнято, ця спроба завершена. Натисніть «Скасувати цю спробу»; щоб надіслати відповідь знову, зверніться до HR (потрібен новий анонімний дозвіл).",
  "busy": "Ця відповідь уже надсилається в іншій вкладці.",
  "code-format": "Код має містити 64 шістнадцяткові символи (пробіли можна лишити).",
  "already-sent": "Цю відповідь уже надіслано. Оновіть сторінку, щоб переглянути або змінити її.",
  "no-copy": "У цьому браузері вже немає копії відповіді, тому змінити її тут не можна. Оновіть сторінку.",
  "too-many": "Відповідь змінювали забагато разів. Зараховується остання надіслана версія.",
  "change-refused": "Зміни вже не приймаються. Залишається й зараховується раніше надіслана версія.",
  "not-confirmed": "Зміну не підтверджено. Натисніть «Зберегти зміни» ще раз.",
  "no-seal": "Цей браузер не може зашифрувати копію на пристрої, тому зміну не надіслано.",
};

const DRAFT_TEXT = EN ? {
  saved: "Draft saved on this device, not sent.",
  restored: "Filled in from the draft saved on this device, not sent.",
  deleted: "The draft is deleted. It is not saved again until you open this page anew.",
  elsewhere: "The draft was removed in another tab and is not saved here any more.",
  past: "The deadline has passed: no draft is kept.",
  failed: "The draft could not be saved on this device.",
  cannot: "This browser cannot encrypt on the device: no draft is saved and no copy of a sent answer is kept.",
} : {
  saved: "Чернетку збережено на цьому пристрої, її не надіслано.",
  restored: "Заповнено з чернетки, збереженої на цьому пристрої; її не надіслано.",
  deleted: "Чернетку видалено. Доки ви не відкриєте цю сторінку заново, вона не зберігатиметься.",
  elsewhere: "Чернетку видалено в іншій вкладці, тут вона більше не зберігається.",
  past: "Дедлайн минув: чернетка не зберігається.",
  failed: "Не вдалося зберегти чернетку на цьому пристрої.",
  cannot: "Цей браузер не може шифрувати дані на пристрої: чернетка не зберігається, і копію надісланої відповіді не буде залишено.",
};

/** The questions as the page shows them, for formVersion. The "required" chip is a translated word: left out. */
const shapeOf = (form) => [...form.querySelectorAll("fieldset.q")].map((fs) => [fs.dataset.q, fs.dataset.open || "",
  fs.dataset.required || "",
  [...fs.querySelector("legend").childNodes].filter((n) => !n.classList?.contains("chip")).map((n) => n.textContent).join("")
    .replace(/\s+/g, " ").trim(),
  !!fs.querySelector("textarea")]);
/** What is typed and picked: v = the radio's value ("" = cannot judge), null = no choice. */
const readFields = (form) => [...form.querySelectorAll("fieldset.q")].map((fs) => ({
  q: fs.dataset.q, v: fs.querySelector("input[type=radio]:checked")?.value ?? null, c: fs.querySelector("textarea")?.value ?? "",
}));
function fillFields(form, fields) {
  const byQuestion = new Map(fields.map((f) => [f.q, f]));
  for (const fs of form.querySelectorAll("fieldset.q")) {
    const f = byQuestion.get(fs.dataset.q);
    if (!f) continue;
    const radio = f.v === null ? null : fs.querySelector(`input[type=radio][value="${f.v}"]`);
    if (radio) { radio.checked = true; radio.dispatchEvent(new Event("change", { bubbles: true })); }
    const box = fs.querySelector("textarea");
    if (box) box.value = f.c;
  }
}

export function browserIo(cfg) {
  const call = async (url, init) => {
    try { return await fetch(url, init); } catch { throw new FlowError("network"); }
  };
  const post = (url, body, type) => call(url, { method: "POST", headers: { "x-csrf-token": cfg.csrf, "content-type": type }, body });
  return {
    storage: window.localStorage,
    keys: idbKeys(),
    vault: browserVault(),
    withLock(name, fn) { // F6: two tabs can't send the same row at once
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
    async postIssue(url, payload) { // N4: the target travels in the body, never in the URL
      const r = await post(url, JSON.stringify(payload), "application/json");
      if (r.status === 409) throw new FlowError("already-issued");
      if (r.status === 403) throw new FlowError("not-allowed");
      if (!r.ok) throw new FlowError("server");
      return (await r.text()).trim();
    },
    async postSubmit(body) { // G1: no cookies to the relay
      const r = await call("/b/submit", { method: "POST", credentials: "omit", headers: { "content-type": "application/json" }, body });
      if (r.status === 400) {
        const refusal = await r.json().catch(() => ({}));
        throw new FlowError(refusal.status === "past_deadline" ? "past-deadline" : "not-accepted");
      }
      if (!r.ok) throw new FlowError("server");
      const j = await r.json();
      if (j.status !== "stored" && j.status !== "already_stored") throw new FlowError("server");
      return j.status;
    },
    async postDone() {
      const r = await post(cfg.doneUrl, new URLSearchParams({ reviewee: cfg.reviewee, role: cfg.role }), "application/x-www-form-urlencoded");
      if (!r.ok) throw new FlowError("server");
    },
  };
}

const HINTS = EN ? {
  short: "Very short: add what exactly you saw.",
  example: "No example: name a situation when it happened.",
  person: "This is about the person, not the behaviour: write what they do and what comes of it.",
} : {
  short: "Дуже коротко: додайте, що саме ви бачили.",
  example: "Немає прикладу: назвіть ситуацію, коли це було.",
  person: "Це про людину, а не про дії: напишіть, що вона робить і що з того виходить.",
};

/** Put the hint lines under one comment box (or take them away); true = the box has a hint. */
function showHints(fs) {
  const box = fs.querySelector("textarea");
  if (!box) return false;
  const found = textHints(box.value, fs.dataset.open === "1");
  let line = fs.querySelector(".af-hint");
  if (!found.length) { line?.remove(); return false; }
  if (!line) {
    line = document.createElement("div");
    line.className = "note warn small af-hint";
    box.after(line);
  }
  line.textContent = found.map((h) => HINTS[h]).join(" ");
  return true;
}

/** Put the kept answers back into the fields. */
function prefill(form, answers) {
  const byQuestion = new Map(answers.map((a) => [a.q, a]));
  for (const fs of form.querySelectorAll("fieldset.q")) {
    const a = byQuestion.get(fs.dataset.q);
    if (!a) continue;
    // a required question was sent with no score only as "cannot rate": tick it again
    const value = a.score !== null ? Number(a.score) : fs.dataset.required ? "" : null;
    const radio = value === null ? null : fs.querySelector(`input[type=radio][value="${value}"]`);
    if (radio) { radio.checked = true; radio.dispatchEvent(new Event("change", { bubbles: true })); }
    const box = fs.querySelector("textarea");
    if (box) box.value = a.comment || "";
  }
}

async function init() {
  const root = document.getElementById("af");
  if (!root) return; // imported by pulse_form.js: that page has its own form
  const d = root.dataset;
  const cfg = {
    ns: d.ns, cycleId: d.cycleId, reviewee: d.reviewee, role: d.role, csrf: d.csrf, rh: d.rh, gen: d.gen, receipt: d.receipt === "1",
    until: d.until || "",
    // a guest page names its own routes (data-*); a staff page uses these
    keysUrl: d.keysUrl || `/app/cycles/${d.cycleId}/keys`, hpkeUrl: d.hpkeUrl || `/app/reviews/${d.cycleId}/hpke-key`,
    issueUrl: d.issueUrl || `/app/cycles/${d.cycleId}/ballots`,
    doneUrl: d.doneUrl || `/app/cycles/${d.cycleId}/done`,
  };
  const form = document.getElementById("af-form"), send = document.getElementById("af-send"), status = document.getElementById("af-status");
  const discard = document.getElementById("af-discard"), forget = document.getElementById("af-forget");
  const keep = document.getElementById("af-keep"); // staff page only; a guest's answer is not kept
  const say =(text, cls) => { status.textContent = text; status.className = "small " + (cls || ""); };
  const io = browserIo(cfg);
  const lock = (on) => { for (const el of form.elements) if (el !== send && el !== discard && el !== forget) el.disabled = on; };

  const fragCode = ownLinkCode(d, takeFragmentCode(window.location, window.history)); // first: the code leaves the address bar
  const closed = d.closed === "1";
  if (closed) { send.disabled = true; lock(true); } // F8: the page already says so
  await window.svSealed; // shell.js converts what an earlier version left (plain text, names)
  // F6: done rows (but a kept copy) and closed cycles leave nothing behind
  const open = JSON.parse(d.open || "[]"), sent = JSON.parse(d.sent || "[]"), deadlines = JSON.parse(d.deadlines || "{}");
  const tags = await useStoredNames(cfg, io, [...open, ...sent], Object.keys(deadlines));
  moveDeadlines(io.storage, cfg.rh, deadlines, tags);
  wipeStale(io.storage, cfg.rh, open, sent, tags);
  if (closed) return;
  const canSeal = await vaultWorks(io.vault);
  if (!canSeal && keep) { keep.checked = false; keep.disabled = true; }
  const stored = load(io.storage, ballotKey(cfg));
  if (hasCopy(stored) && stored.gen !== cfg.gen) removeCopy(io.storage, cfg); // re-issued: the old copy is not edited
  const copy = d.done === "1" ? keptCopy(io.storage, cfg) : null; // present = the sent answer can be changed here
  if (copy && keep) keep.closest("label").hidden = true; // the choice was made; "remove" undoes it
  if (copy) document.getElementById("af-fields").hidden = false; // 5.3: the server hides the fields of a sent answer
  const top = document.getElementById("af-sent-top");
  if (copy && top) top.hidden = true;

  form.addEventListener("change", (ev) => { // the mock's "Оберіть оцінку" line follows the pick
    const stat = ev.target.type === "radio" && ev.target.closest("fieldset.q")?.querySelector(".stat");
    const none = ev.target.value === "";
    if (stat) stat.textContent = EN ? (none ? "No score" : "Score chosen") : (none ? "Без оцінки" : "Оцінку обрано");
  });
  let unreadable = false;
  if (hasCopy(load(io.storage, ballotKey(cfg)))) { // the kept copy, shown before anything else is checked
    const shown = await openCopy(cfg, io);
    if (shown) prefill(form, shown);
    else unreadable = true;
    forget.hidden = false;
    forget.addEventListener("click", () => {
      if (!window.confirm(EN ? "Remove the copy? You will no longer be able to see or change this answer."
        : "Видалити копію? Переглянути чи змінити цю відповідь більше не вийде.")) return;
      removeCopy(io.storage, cfg);
      window.location.reload();
    });
  }

  const earlier = d.done === "1" ? null : earlierTry(io.storage, cfg);
  let draft = null, timer = 0, restored = false;
  const note = document.getElementById("af-draft"), noteBox = document.getElementById("af-draft-box");
  const tell = (state) => { // a polite live region: written only when the text changes, not on every save
    if (!note) return;
    const text = state ? DRAFT_TEXT[state] : "";
    if (note.textContent !== text) note.textContent = text;
    noteBox.hidden = !(state === "saved" || state === "restored");
  };
  const autosave = () => { clearTimeout(timer); return draft?.save(readFields(form)); };
  if (d.done === "1" || earlier === "sent") io.storage.removeItem(draftKey(cfg));
  else if (d.draft === "1" && !canSeal) tell("cannot");
  else if (d.draft === "1") { // never on a guest's page or under "view as"
    cfg.form = await formVersion(shapeOf(form));
    draft = drafter(cfg, io, tell);
    const fields = earlier === "failed" ? null : await loadDraft(cfg, io);
    if (fields) { restored = true; fillFields(form, fields); tell("restored"); }
    const later = () => { clearTimeout(timer); timer = setTimeout(autosave, 1000); };
    form.addEventListener("input", later);
    form.addEventListener("change", later);
    document.addEventListener("visibilitychange", () => { if (timer && document.hidden) autosave(); });
    window.addEventListener("storage", (ev) => {
      if (ev.key === (io.storage.nameOf?.(draftKey(cfg)) ?? draftKey(cfg)) && ev.newValue === null) { clearTimeout(timer); draft?.stop(); draft = null; tell("elsewhere"); }
    });
    document.getElementById("af-draft-delete").addEventListener("click", () => {
      clearTimeout(timer); draft?.remove(); draft = null; tell("deleted"); // for the rest of this page
    });
  }

  if (!(await x25519Supported())) { // F3
    document.getElementById("af-unsupported").hidden = false;
    document.getElementById("af-card").hidden = true;
    return;
  }
  let keys;
  try { // F2: show the fingerprints, after checking them
    keys = await verifyKeys(cfg, io);
    document.getElementById("af-fp-list").replaceChildren(...keys.shown.map((s) => {
      const li = document.createElement("li"), code = document.createElement("code");
      code.textContent = s.fingerprint; li.append(`${s.label}: `, code); return li;
    }));
    if (d.done !== "1" || copy) settleCode(cfg, io, fragCode, keys.code); // F2: silent check
    cfg.keys = keys; // a change is encrypted to the keys checked here
  } catch (e) {
    send.disabled = true; say(MESSAGES[e.code] || MESSAGES.server, "err");
    const reset = document.getElementById("af-code-reset");
    if (keys && (io.storage.getItem(codeKey(cfg)) || io.storage.getItem(announcedKey(cfg.cycleId)))) { // the code failed, not the keys
      if (e.code === "keys-mismatch") say(MESSAGES["keys-mismatch"] + RESET_WARNING, "err");
      reset.hidden = false;
      reset.addEventListener("click", () => { forgetCode(cfg, io); window.location.reload(); });
    }
    return;
  }

  if (d.done !== "1" || copy) { // F2 (amended): the code comes from the announcement; the matched state stays on the page
    const ask = document.getElementById("af-ask"), input = document.getElementById("af-code"), msg = document.getElementById("af-code-msg");
    const okLine = document.getElementById("af-code-done"), secure = document.getElementById("af-secure");
    const showMatched = () => {
      document.getElementById("af-code-shown").textContent = keys.code;
      okLine.hidden = false; secure.hidden = false; ask.hidden = true; msg.textContent = ""; send.disabled = false;
    };
    if (io.storage.getItem(codeKey(cfg))) showMatched(); // checked earlier (settleCode above passed)
    else { ask.hidden = false; send.disabled = true; }
    document.getElementById("af-code-ok").addEventListener("click", () => {
      msg.className = "small err";
      const bad = codeInputError(input.value, keys.code);
      if (bad) { msg.textContent = MESSAGES[bad]; return; } // the box stays open with the reason
      io.storage.setItem(codeKey(cfg), keys.code);
      showMatched();
    });
    document.getElementById("af-code-change").addEventListener("click", () => {
      forgetCode(cfg, io);
      okLine.hidden = true; secure.hidden = true; ask.hidden = false; send.disabled = true; input.value = ""; input.focus();
    });
  }
  if (d.done === "1" && !copy && keep) { // a guest's page keeps its own "already sent" line
    lock(true); send.disabled = true;
    say(EN ? "You have sent this answer. It can be seen and changed only in the browser it was sent from, if a copy was kept there."
      : "Ви вже надіслали цю відповідь. Переглянути й змінити її можна лише в браузері, з якого її надіслано, якщо там залишено копію.");
  }
  if (earlier === "failed") { // F6: final; the only way on is to discard
    lock(true); send.disabled = true; say(MESSAGES["not-accepted"], "err");
  } else if (earlier === "sent") { // the relay has it, only the last step is missing: nothing to fill in
    lock(true); say(EN ? "The answer is already sent: press ‘Send’ once more to finish." : "Відповідь уже надіслано: натисніть «Надіслати» ще раз, щоб завершити.");
  } else if (earlier === "refill" && restored) {
    say(EN ? "The last try was not finished. Check the form and press ‘Send’: the permit is the same, only one answer counts."
      : "Минулу спробу не завершено. Перевірте форму й натисніть «Надіслати»: дозвіл той самий, зарахується лише одна відповідь.", "err");
  } else if (earlier === "refill") { // only the permit is kept (P5) and there is no draft: the fields stay open
    say(EN ? "The last try was not finished, and there is no draft on this device. Fill in the form again and press ‘Send’: the permit is the same, only one answer counts."
      : "Минулу спробу не завершено, а чернетки на цьому пристрої немає. Заповніть форму ще раз і натисніть «Надіслати»: дозвіл той самий, зарахується лише одна відповідь.", "err");
  }
  const offerDiscard = () => { discard.hidden = false; };
  discard.addEventListener("click", () => { discardAttempt(io.storage, cfg); window.location.reload(); });
  if (earlier === "failed") offerDiscard();

  if (copy) {
    send.textContent = EN ? "Save changes" : "Зберегти зміни";
    const note = document.getElementById("af-sent-note"); // the note names the button that is there
    if (note) note.textContent = note.textContent.replace(EN ? "‘Send’" : "«Надіслати»", EN ? "‘Save changes’" : "«Зберегти зміни»");
    say(unreadable
      ? (EN ? "The copy kept in this browser cannot be read. To change the answer, fill in the form again and press ‘Save changes’."
        : "Копію з цього браузера не вдалося прочитати. Щоб змінити відповідь, заповніть форму заново й натисніть «Зберегти зміни».")
      : copy.unconfirmed
      ? (EN ? "The last change may not have arrived: press ‘Save changes’ again."
        : "Остання зміна могла не дійти: натисніть «Зберегти зміни» ще раз.")
      : (EN ? "The answer is sent. Above is the copy kept in this browser: change it and press ‘Save changes’."
        : "Відповідь надіслано. Вище копія з цього браузера: змініть її й натисніть «Зберегти зміни»."));
  }

  form.addEventListener("input", (ev) => { // a hint on screen follows the text; none appears while typing
    const fs = ev.target.closest("fieldset.q");
    if (fs?.querySelector(".af-hint")) showHints(fs);
  });
  const unanswered = (fs) => missingRequired([{
    required: fs.dataset.required === "1", open: fs.dataset.open === "1",
    picked: !!fs.querySelector("input[type=radio]:checked"), text: fs.querySelector("textarea")?.value ?? "",
  }]).length > 0;
  const clearMissing = (ev) => {
    const fs = ev.target.closest("fieldset.q");
    if (fs && !unanswered(fs)) fs.querySelector(".af-missing")?.remove();
  };
  form.addEventListener("input", clearMissing);
  form.addEventListener("change", clearMissing);
  let hintsSeen = ""; // the hinted texts the person has been shown; kept in memory only

  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const sets = [...form.querySelectorAll("fieldset.q")];
    // "sent": the relay has the answer already and the locked fields are empty, nothing to check
    const missing = earlier === "sent" ? [] : missingRequired(sets.map((fs) => ({
      required: fs.dataset.required === "1", open: fs.dataset.open === "1",
      picked: !!fs.querySelector("input[type=radio]:checked"), text: fs.querySelector("textarea")?.value ?? "",
    })));
    if (missing.length) {
      say((EN ? "Answer the required questions: " : "Дайте відповідь на обовʼязкові питання: ") + missing.join(", ") + ".", "err");
      for (const n of missing) {
        const fs = sets[n - 1];
        if (fs.querySelector(".af-missing")) continue;
        const line = document.createElement("div");
        line.className = "small af-missing";
        line.textContent = EN ? "Answer this question" : "Дайте відповідь на це питання";
        fs.append(line);
      }
      const first = sets[missing[0] - 1]; // 5.5: the question is marked; a focused radio looks like a chosen score
      first.tabIndex = -1;
      first.focus();
      return;
    }
    const hinted = earlier === "sent" ? [] : sets.filter(showHints);
    const texts = JSON.stringify(hinted.map((fs) => [fs.dataset.q, fs.querySelector("textarea").value]));
    if (hinted.length && texts !== hintsSeen) { // shown once per text: the next press sends it as it is
      hintsSeen = texts;
      say(EN ? "There are hints on your text. Change it, or press the button again to send it as it is."
        : "Є підказки до тексту. Змініть його або натисніть кнопку ще раз, щоб надіслати як є.", "err");
      hinted[0].querySelector("textarea").focus();
      return;
    }
    const items = sets.map((fs) => {
      const picked = fs.querySelector("input[type=radio]:checked");
      const box = fs.querySelector("textarea");
      // F7: "can't judge" (value "") and no choice are both a blank answer (A5); nothing forces a score
      return { q: fs.dataset.q, score: picked && picked.value !== "" ? Number(picked.value) : null, comment: box ? box.value : "" };
    });
    send.disabled = true; lock(true); say(EN ? "Sending…" : "Надсилаємо…");
    cfg.keep = !!keep?.checked;
    if (draft && earlier !== "sent") await autosave(); // a send that fails keeps the latest text
    draft?.stop(); // nothing is written while the answer is on its way
    try {
      if (copy) { // a change: stay on the page, no request that would tell the web server about it
        await runEdit(cfg, items, io);
        lock(false); send.disabled = false;
        say(EN ? "Changes sent. Only the last version counts." : "Зміни надіслано. Зараховується лише остання версія.");
        return;
      }
      await runSubmit(cfg, items, io);
      window.location.assign(d.submittedUrl || "/app/reviews/submitted");
    } catch (e) {
      draft?.resume();
      say(MESSAGES[e.code] || MESSAGES.server, "err");
      if (e.code === "network" || e.code === "server" || e.code === "busy" || e.code === "not-confirmed") {
        send.disabled = false; // retry-safe
        if (copy) lock(false);
      }
      if (e.code === "not-accepted") offerDiscard();
    }
  });
}

if (typeof document !== "undefined") init();
