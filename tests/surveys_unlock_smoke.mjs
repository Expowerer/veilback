// Node smoke of src/veilback/web/static/js/unlock.js (the code the holder's browser runs). Reads JSON on stdin:
//   {root, ns, file, passphrase, code, win}   (ns = the deployment's protocol namespace; file = sealed holder key file, win = GET /app/unlock/<cycle>/window)
// Prints {display, splitId, idx, windowId, ciphertextB64} on success, or {error} when the module refused.
import { readFileSync } from "node:fs";
import { register } from "node:module";
import { pathToFileURL } from "node:url";

const input = JSON.parse(readFileSync(0, "utf8"));
const at = (p) => pathToFileURL(`${input.root}/src/veilback/web/static/${p}`).href;
register("data:text/javascript," + encodeURIComponent(`export async function resolve(s, c, n) { return s === "@hpke/common" ? { url: ${JSON.stringify(at("vendor/hpke-common-1.13.0/esm/mod.js"))}, shortCircuit: true } : n(s, c); }`));
const m = await import(at("js/unlock.js"));
if (new TextDecoder().decode(m.unlockInfo(input.ns, "c1", "w1", 2)) !== `${input.ns}/v1/unlock/c1/w1/2`) throw new Error("info");
try {
  const out = await m.prepareConfirmation({ file: input.file, passphrase: input.passphrase, typedCode: input.code, win: input.win, ns: input.ns });
  console.log(JSON.stringify(out));
} catch (e) {
  console.log(JSON.stringify({ error: e.constructor.name + ": " + e.message }));
}
