// Surveys browser-crypto fixtures + vendor manifest.
//
// Imports ONLY the vendored files under src/veilback/web/static/vendor/ (never node_modules); node is used
// locally/CI to produce fixtures, there is no build step. The vendored hpke-core has a
// bare `@hpke/common` import (a browser import map supplies it); here a resolve hook does the same.
//
// Modes:
//   --manifest   rewrite src/veilback/web/static/vendor/MANIFEST.json (sha256 + sha384 SRI of every file)
//   --generate   STAGE 1  write tests/fixtures/surveys_hpke_browser.json (JS encrypts, rules H1/H2)
//                         and surveys_blindrsa_browser.json (test key, JS prepare+blind of a B6 message)
//   (python)     STAGE 2  `python tests/test_surveys_js_interop.py --sign` adds the Python half:
//                         direction A blind signature over the JS-blinded message, and direction B
//                         (Python prepares+blinds with fixed inputs)
//   --finalize   STAGE 3  JS finalizes direction A, and blind-signs direction B's blinded message
//   (pytest)     STAGE 4  tests/test_surveys_js_interop.py verifies A, finalizes+verifies B
//   --check      re-verify the committed fixtures with the vendored libs (all deterministic:
//                         decrypt, finalize reproduces the signature, blind-sign reproduces, verify)
import { createHash } from "node:crypto";
import { readFileSync, writeFileSync, readdirSync, statSync } from "node:fs";
import { register } from "node:module";
import { dirname, join, relative } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const VENDOR = join(ROOT, "src/veilback/web/static/vendor");
const FIX = join(ROOT, "tests/fixtures");
const HPKE_FIX = join(FIX, "surveys_hpke_browser.json");
const BLIND_FIX = join(FIX, "surveys_blindrsa_browser.json");

const LIBS = {
  "hpke-core-1.10.1": {
    name: "@hpke/core", version: "1.10.1", license: "MIT",
    source: "https://registry.npmjs.org/@hpke/core/-/core-1.10.1.tgz",
    notes: "esm/**/*.js only; bare import '@hpke/common' needs the import map",
  },
  "hpke-common-1.13.0": {
    name: "@hpke/common", version: "1.13.0", license: "MIT",
    source: "https://registry.npmjs.org/@hpke/common/-/common-1.13.0.tgz",
    notes: "runtime dependency of @hpke/core; esm/**/*.js only",
  },
  "blindrsa-ts-0.4.6": {
    name: "@cloudflare/blindrsa-ts", version: "0.4.6", license: "Apache-2.0",
    source: "https://registry.npmjs.org/@cloudflare/blindrsa-ts/-/blindrsa-ts-0.4.6.tgz",
    notes: "lib/src/**/*.js only; sjcl 1.0.9 (BSD-2-Clause/GPL-2.0) is bundled inside lib/src/sjcl/index.js, no other runtime dep",
  },
};

const hex = (u8) => Buffer.from(u8).toString("hex");
const unhex = (s) => new Uint8Array(Buffer.from(s, "hex"));
const readJson = (p) => JSON.parse(readFileSync(p, "utf8"));
const writeJson = (p, o) => writeFileSync(p, JSON.stringify(o, null, 2) + "\n");

function walk(dir) {
  return readdirSync(dir).flatMap((n) => {
    const p = join(dir, n);
    return statSync(p).isDirectory() ? walk(p) : [p];
  }).sort();
}

function manifest() {
  const libs = Object.entries(LIBS).map(([dir, meta]) => ({
    dir, ...meta,
    files: walk(join(VENDOR, dir)).map((p) => {
      const b = readFileSync(p);
      return {
        path: relative(join(VENDOR, dir), p).replaceAll("\\", "/"),
        bytes: b.length,
        sha256: createHash("sha256").update(b).digest("hex"),
        sri_sha384: "sha384-" + createHash("sha384").update(b).digest("base64"),
      };
    }),
  }));
  return { generated_by: "scripts/surveys_js_fixtures.mjs --manifest", libs };
}

// --- import the VENDORED files; map the bare @hpke/common specifier like the browser import map does
const commonUrl = pathToFileURL(join(VENDOR, "hpke-common-1.13.0/esm/mod.js")).href;
register("data:text/javascript," + encodeURIComponent(
  `export async function resolve(s, c, n) { return s === "@hpke/common" ? { url: ${JSON.stringify(commonUrl)}, shortCircuit: true } : n(s, c); }`));
const hpke = await import(pathToFileURL(join(VENDOR, "hpke-core-1.10.1/esm/mod.js")).href);
const brsa = await import(pathToFileURL(join(VENDOR, "blindrsa-ts-0.4.6/lib/src/index.js")).href);

// Rules H1/H2 (veilback/core/hpke.py): suite X25519/HKDF-SHA256/AES-128-GCM, envelope 0x01||enc||ct,
// info = "<namespace>/v1/" + cycle_id. The namespace is a per-deployment setting (veilback/core/protocol.py): --generate
// records the core default and --check verifies the file with its own info_prefix.
const INFO_PREFIX = "veilback/v1/";
const mkSuite = () => new hpke.CipherSuite({
  kem: new hpke.DhkemX25519HkdfSha256(), kdf: new hpke.HkdfSha256(), aead: new hpke.Aes128Gcm(),
});
const info = (cycle, prefix = INFO_PREFIX) => new TextEncoder().encode(prefix + cycle);

async function hpkeGenerate() {
  const suite = mkSuite();
  const kp = await suite.kem.generateKeyPair();
  const pub = new Uint8Array(await suite.kem.serializePublicKey(kp.publicKey));
  const priv = new Uint8Array(await suite.kem.serializePrivateKey(kp.privateKey));
  const cases = [];
  for (const [cycle, text] of [["cycle-2026-q4", "Great teamwork, дякую!"], ["c2", "{\"q1\":4,\"q2\":\"ok\"}"]]) {
    const plaintext = new TextEncoder().encode(text);
    const { enc, ct } = await suite.seal({ recipientPublicKey: kp.publicKey, info: info(cycle) }, plaintext);
    const env = new Uint8Array(1 + enc.byteLength + ct.byteLength);
    env[0] = 0x01; env.set(new Uint8Array(enc), 1); env.set(new Uint8Array(ct), 1 + enc.byteLength);
    cases.push({ cycle_id: cycle, plaintext_hex: hex(plaintext), envelope_hex: hex(env) });
  }
  writeJson(HPKE_FIX, {
    note: "JS (vendored @hpke/core) encrypts to a fixed test key; Python veilback/core/hpke.py decrypts (H1,H2). Regenerate: node scripts/surveys_js_fixtures.mjs --generate. TEST KEY ONLY.",
    suite: "DHKEM(X25519,HKDF-SHA256)/HKDF-SHA256/AES-128-GCM", info_prefix: INFO_PREFIX,
    public_key_hex: hex(pub), private_key_hex: hex(priv), cases,
  });
}

async function hpkeCheck() {
  const suite = mkSuite();
  for (const file of [HPKE_FIX]) {
    const f = readJson(file);
    const priv = await suite.kem.deserializePrivateKey(unhex(f.private_key_hex));
    for (const c of f.cases) {
      const env = unhex(c.envelope_hex);
      if (env[0] !== 0x01) throw new Error("bad suite byte");
      const pt = await suite.open({ recipientKey: priv, enc: env.slice(1, 33), info: info(c.cycle_id, f.info_prefix) }, env.slice(33));
      if (hex(new Uint8Array(pt)) !== c.plaintext_hex) throw new Error("hpke plaintext mismatch " + c.cycle_id);
    }
    console.log(`hpke (${f.info_prefix}): ${f.cases.length} browser envelopes decrypt with the vendored lib`);
  }
}

// Rule B6 (veilback/core/blind_ballot.py ballot_message): len2||cycle || len2||reviewee || len2||role || nonce32.
function ballotMessage(cycle, reviewee, role, nonce) {
  const enc = new TextEncoder();
  const parts = [cycle, reviewee, role].flatMap((s) => {
    const raw = enc.encode(s);
    return [Uint8Array.of(raw.length >> 8, raw.length & 255), raw];
  });
  parts.push(nonce);
  return Buffer.concat(parts);
}

const SUITE = () => brsa.RSABSSA.SHA384.PSS.Randomized(); // RFC 9474 RSABSSA-SHA384-PSS-Randomized

async function importKeys(jwk) {
  const alg = { name: "RSA-PSS", hash: "SHA-384" };
  const { d, p, q, dp, dq, qi, key_ops, ...pubJwk } = jwk;
  return {
    pub: await crypto.subtle.importKey("jwk", pubJwk, alg, true, ["verify"]),
    priv: await crypto.subtle.importKey("jwk", jwk, alg, true, ["sign"]),
  };
}

async function blindGenerate() {
  const suite = SUITE();
  if (suite.toString() !== "RSABSSA-SHA384-PSS-Randomized") throw new Error("wrong variant " + suite);
  const kp = await suite.generateKey({ name: "RSA-PSS", modulusLength: 4096, publicExponent: Uint8Array.of(1, 0, 1) });
  const jwk = await crypto.subtle.exportKey("jwk", kp.privateKey);
  const nonce = crypto.getRandomValues(new Uint8Array(32));
  const target = { cycle_id: "cycle-2026-q4", reviewee_id: "emp-0042", role: "peer" };
  const msg = ballotMessage(target.cycle_id, target.reviewee_id, target.role, nonce);
  const prepared = suite.prepare(msg);
  const { blindedMsg, inv } = await suite.blind(kp.publicKey, prepared);
  writeJson(BLIND_FIX, {
    note: "RSABSSA-SHA384-PSS-Randomized (RFC 9474), 4096-bit TEST key. Stages: node --generate -> python tests/test_surveys_js_interop.py --sign -> node --finalize. TEST KEY ONLY.",
    variant: "RSABSSA-SHA384-PSS-Randomized", prefix_len: 32,
    key_jwk: jwk,
    a_js_blinds: {
      ...target, nonce_hex: hex(nonce), msg_hex: hex(msg), prepared_hex: hex(prepared),
      blinded_msg_hex: hex(blindedMsg), inv_hex: hex(inv),
    },
  });
}

async function blindFinalize() {
  const suite = SUITE();
  const f = readJson(BLIND_FIX);
  if (!f.a_js_blinds.py_blind_sig_hex || !f.b_py_blinds) throw new Error("run the python --sign stage first");
  const { pub, priv } = await importKeys(f.key_jwk);
  const sig = await suite.finalize(pub, unhex(f.a_js_blinds.prepared_hex),
    unhex(f.a_js_blinds.py_blind_sig_hex), unhex(f.a_js_blinds.inv_hex));
  f.a_js_blinds.js_final_sig_hex = hex(sig);
  f.b_py_blinds.js_blind_sig_hex = hex(await suite.blindSign(priv, unhex(f.b_py_blinds.blinded_msg_hex)));
  writeJson(BLIND_FIX, f);
}

async function blindCheck() {
  const suite = SUITE();
  const f = readJson(BLIND_FIX);
  const { pub, priv } = await importKeys(f.key_jwk);
  const a = f.a_js_blinds, b = f.b_py_blinds;
  const sig = await suite.finalize(pub, unhex(a.prepared_hex), unhex(a.py_blind_sig_hex), unhex(a.inv_hex));
  if (hex(sig) !== a.js_final_sig_hex) throw new Error("A: finalize does not reproduce the recorded signature");
  if (!(await suite.verify(pub, sig, unhex(a.prepared_hex)))) throw new Error("A: signature does not verify");
  if (hex(await suite.blindSign(priv, unhex(b.blinded_msg_hex))) !== b.js_blind_sig_hex) {
    throw new Error("B: blind signature not reproduced");
  }
  const bsig = await suite.finalize(pub, unhex(b.prepared_hex), unhex(b.js_blind_sig_hex), unhex(b.inv_hex));
  if (!(await suite.verify(pub, bsig, unhex(b.prepared_hex)))) throw new Error("B: python-blinded ballot does not verify in JS");
  console.log("blindrsa: A (JS blind -> Py sign -> JS finalize) and B (Py blind -> JS sign -> JS finalize) verify");
}

const mode = process.argv[2];
if (mode === "--manifest") {
  writeJson(join(VENDOR, "MANIFEST.json"), manifest());
} else if (mode === "--generate") {
  await hpkeGenerate(); await blindGenerate();
} else if (mode === "--finalize") {
  await blindFinalize();
} else if (mode === "--check") {
  await hpkeCheck(); await blindCheck();
} else {
  console.error("usage: surveys_js_fixtures.mjs --manifest | --generate | --finalize | --check");
  process.exit(2);
}
