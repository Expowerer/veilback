// Node smoke of src/veilback/web/static/js/holder_key.js (the same WebCrypto code the holder page runs). Usage:
//   node surveys_holder_key_smoke.mjs <path to holder_key.js> <passphrase> <protocol namespace>
// Prints the sealed key file JSON on stdout; the Python test opens it with a different implementation (K12).
import { pathToFileURL } from "node:url";

const [, , modulePath, pass, ns] = process.argv;
const m = await import(pathToFileURL(modulePath).href);
const { publicRaw, privateRaw } = await m.generateHolderKey();
const file = await m.sealKeyFile("holder@poc.test", publicRaw, privateRaw, pass);
const opened = await m.openKeyFile(JSON.parse(JSON.stringify(file)), pass);
if (m.b64(opened.publicRaw) !== file.public_key_b64) throw new Error("re-select check failed");
let refused = false;
try { await m.openKeyFile(file, pass + "x"); } catch (e) { refused = true; }
if (!refused) throw new Error("a wrong passphrase was accepted");
const swapped = { ...file, public_key_b64: m.b64(new Uint8Array(32).fill(7)) };
refused = false;
try { await m.openKeyFile(swapped, pass); } catch (e) { refused = true; }
if (!refused) throw new Error("a file naming another public key was accepted");
console.log(JSON.stringify({ file, info: new TextDecoder().decode(m.shareInfo(ns, "c1", 2)) }));
