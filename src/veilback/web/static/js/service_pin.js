// The one thing the holder pages keep in the browser (0102): the unlock service's key fingerprint the holder typed (the
// "pin"). It is PUBLIC, and the server cannot change it without changing this script. It lives apart from holder_key.js,
// which handles private keys and uses no browser storage (K2). Imports nothing. Not security audited.

/** A typed or pasted fingerprint: at least 32 hex characters (128 bits), else null. */
export const cleanPin = (text) => {
  const p = String(text || "").replace(/\s+/g, "").toLowerCase();
  return /^[0-9a-f]{32,64}$/.test(p) ? p : null;
};

const pinName = (ns, email) => `${ns}/v1/service-pin/${String(email).toLowerCase()}`;
export function readPin(ns, email) {
  try { return cleanPin(localStorage.getItem(pinName(ns, email))); } catch { return null; }
}
export const savePin = (ns, email, pin) => localStorage.setItem(pinName(ns, email), pin);
