import { NativeAlgorithm } from "../../algorithm.js";
import { EMPTY } from "../../consts.js";
import { toArrayBuffer } from "../../kdfs/hkdf.js";
import { DeriveKeyPairError, DeserializeError, NotSupportedError, SerializeError, } from "../../errors.js";
import { KEM_USAGES, LABEL_DKP_PRK } from "../../interfaces/dhkemPrimitives.js";
import { base64UrlToBytes, i2Osp } from "../../utils/misc.js";
// b"candidate"
// deno-fmt-ignore
const LABEL_CANDIDATE = /* @__PURE__ */ new Uint8Array([
    99, 97, 110, 100, 105, 100, 97, 116, 101,
]);
/** The curve parameters of P-256 for {@link EcDhkemPrimitives}. */
export const EC_P_256 = {
    namedCurve: "P-256",
    size: 32,
    bitmask: 0xff,
    // deno-fmt-ignore
    pkcs8AlgId: /* @__PURE__ */ new Uint8Array([
        48, 65, 2, 1, 0, 48, 19, 6, 7, 42,
        134, 72, 206, 61, 2, 1, 6, 8, 42, 134,
        72, 206, 61, 3, 1, 7, 4, 39, 48, 37,
        2, 1, 1, 4, 32,
    ]),
    n: 0xffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551n,
};
/** The curve parameters of P-384 for {@link EcDhkemPrimitives}. */
export const EC_P_384 = {
    namedCurve: "P-384",
    size: 48,
    bitmask: 0xff,
    // deno-fmt-ignore
    pkcs8AlgId: /* @__PURE__ */ new Uint8Array([
        48, 78, 2, 1, 0, 48, 16, 6, 7, 42,
        134, 72, 206, 61, 2, 1, 6, 5, 43, 129,
        4, 0, 34, 4, 55, 48, 53, 2, 1, 1,
        4, 48,
    ]),
    n: 0xffffffffffffffffffffffffffffffffffffffffffffffffc7634d81f4372ddf581a0db248b0a77aecec196accc52973n,
};
/** The curve parameters of P-521 for {@link EcDhkemPrimitives}. */
export const EC_P_521 = {
    namedCurve: "P-521",
    size: 66,
    bitmask: 0x01,
    // deno-fmt-ignore
    pkcs8AlgId: /* @__PURE__ */ new Uint8Array([
        48, 96, 2, 1, 0, 48, 16, 6, 7, 42,
        134, 72, 206, 61, 2, 1, 6, 5, 43, 129,
        4, 0, 35, 4, 73, 48, 71, 2, 1, 1,
        4, 66,
    ]),
    n: 0x01fffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffa51868783bf2f966b7fcc0148f709a5d03bb5c9b8899c47aebb6fb71e91386409n,
};
function bigIntToBytes(v, len) {
    const out = new Uint8Array(len);
    let n = v;
    for (let i = len - 1; i >= 0; i--) {
        out[i] = Number(n & 0xffn);
        n >>= 8n;
    }
    if (n !== 0n) {
        throw new Error("Invalid coordinate length");
    }
    return out;
}
// Compares two big-endian byte strings of the same length. Used instead of
// bigint for secret values so that they can be zeroized after use.
function lessThan(a, b) {
    for (let i = 0; i < a.length; i++) {
        if (a[i] !== b[i]) {
            return a[i] < b[i];
        }
    }
    return false;
}
function isZero(a) {
    let acc = 0;
    for (let i = 0; i < a.length; i++) {
        acc |= a[i];
    }
    return acc === 0;
}
export class EcDhkemPrimitives extends NativeAlgorithm {
    /**
     * @param curve The curve parameters ({@link EC_P_256}, {@link EC_P_384} or {@link EC_P_521}).
     * @param hkdf The KDF used for DeriveKeyPair.
     */
    constructor(curve, hkdf) {
        super();
        Object.defineProperty(this, "_hkdf", {
            enumerable: true,
            configurable: true,
            writable: true,
            value: void 0
        });
        Object.defineProperty(this, "_curve", {
            enumerable: true,
            configurable: true,
            writable: true,
            value: void 0
        });
        Object.defineProperty(this, "_alg", {
            enumerable: true,
            configurable: true,
            writable: true,
            value: void 0
        });
        Object.defineProperty(this, "_nPk", {
            enumerable: true,
            configurable: true,
            writable: true,
            value: void 0
        });
        Object.defineProperty(this, "_nSk", {
            enumerable: true,
            configurable: true,
            writable: true,
            value: void 0
        });
        this._hkdf = hkdf;
        this._curve = curve;
        this._alg = { name: "ECDH", namedCurve: curve.namedCurve };
        this._nPk = 1 + curve.size * 2;
        this._nSk = curve.size;
    }
    async serializePublicKey(key) {
        await this._setup();
        try {
            return await this._api.exportKey("raw", key);
        }
        catch (e) {
            throw new SerializeError(e);
        }
    }
    async deserializePublicKey(key) {
        await this._setup();
        try {
            return await this._importRawKey(toArrayBuffer(key), true);
        }
        catch (e) {
            throw new DeserializeError(e);
        }
    }
    async serializePrivateKey(key) {
        await this._setup();
        try {
            const jwk = await this._api.exportKey("jwk", key);
            if (!("d" in jwk)) {
                throw new Error("Not private key");
            }
            return base64UrlToBytes(jwk["d"]).buffer;
        }
        catch (e) {
            throw new SerializeError(e);
        }
    }
    async deserializePrivateKey(key) {
        await this._setup();
        try {
            return await this._importRawKey(toArrayBuffer(key), false);
        }
        catch (e) {
            throw new DeserializeError(e);
        }
    }
    async importKey(format, key, isPublic) {
        await this._setup();
        try {
            if (format === "raw") {
                return await this._importRawKey(key, isPublic);
            }
            // jwk
            if (key instanceof ArrayBuffer) {
                throw new Error("Invalid jwk key format");
            }
            return await this._importJWK(key, isPublic);
        }
        catch (e) {
            throw new DeserializeError(e);
        }
    }
    async generateKeyPair() {
        await this._setup();
        try {
            return await this._api.generateKey(this._alg, true, KEM_USAGES);
        }
        catch (e) {
            throw new NotSupportedError(e);
        }
    }
    async deriveKeyPair(ikm) {
        await this._setup();
        try {
            const rawIkm = toArrayBuffer(ikm);
            const dkpPrk = await this._hkdf.labeledExtract(EMPTY, LABEL_DKP_PRK, new Uint8Array(rawIkm));
            const order = bigIntToBytes(this._curve.n, this._nSk);
            let sk;
            for (let counter = 0; sk === undefined; counter++) {
                if (counter > 255) {
                    throw new Error("Faild to derive a key pair");
                }
                const bytes = new Uint8Array(await this._hkdf.labeledExpand(dkpPrk, LABEL_CANDIDATE, i2Osp(counter, 1), this._nSk));
                bytes[0] = bytes[0] & this._curve.bitmask;
                if (!isZero(bytes) && lessThan(bytes, order)) {
                    sk = await this._deserializePkcs8Key(bytes);
                }
                bytes.fill(0);
            }
            return {
                privateKey: sk,
                publicKey: await this.derivePublicKey(sk),
            };
        }
        catch (e) {
            throw new DeriveKeyPairError(e);
        }
    }
    async derivePublicKey(key) {
        await this._setup();
        const api = this._api;
        try {
            let jwk;
            try {
                jwk = await api.exportKey("jwk", key);
            }
            catch {
                // Firefox cannot export a JWK from an ECDH private key imported from
                // a PKCS#8 without the public key (Mozilla bug 2000795), but its
                // PKCS#8 re-export includes the public key and can be re-imported.
                jwk = await api.exportKey("jwk", await api.importKey("pkcs8", await api.exportKey("pkcs8", key), this._alg, true, KEM_USAGES));
            }
            delete jwk["d"];
            delete jwk["key_ops"];
            return await api.importKey("jwk", jwk, this._alg, true, []);
        }
        catch (e) {
            throw new DeserializeError(e);
        }
    }
    async dh(sk, pk) {
        try {
            await this._setup();
            const bits = await this._api.deriveBits({
                name: "ECDH",
                public: pk,
            }, sk, this._nSk * 8);
            return bits;
        }
        catch (e) {
            throw new SerializeError(e);
        }
    }
    async _importRawKey(key, isPublic) {
        if (isPublic && key.byteLength !== this._nPk) {
            throw new Error("Invalid public key for the ciphersuite");
        }
        if (!isPublic && key.byteLength !== this._nSk) {
            throw new Error("Invalid private key for the ciphersuite");
        }
        if (isPublic) {
            return await this._api.importKey("raw", key, this._alg, true, []);
        }
        return await this._deserializePkcs8Key(new Uint8Array(key));
    }
    async _importJWK(key, isPublic) {
        if (typeof key.crv === "undefined" || key.crv !== this._alg.namedCurve) {
            throw new Error(`Invalid crv: ${key.crv}`);
        }
        if (isPublic) {
            if (typeof key.d !== "undefined") {
                throw new Error("Invalid key: `d` should not be set");
            }
            return await this._api.importKey("jwk", key, this._alg, true, []);
        }
        if (typeof key.d === "undefined") {
            throw new Error("Invalid key: `d` not found");
        }
        return await this._api.importKey("jwk", key, this._alg, true, KEM_USAGES);
    }
    async _deserializePkcs8Key(k) {
        const algId = this._curve.pkcs8AlgId;
        const pkcs8Key = new Uint8Array(algId.length + k.length);
        pkcs8Key.set(algId, 0);
        pkcs8Key.set(k, algId.length);
        try {
            return await this._api.importKey("pkcs8", pkcs8Key, this._alg, true, KEM_USAGES);
        }
        finally {
            pkcs8Key.fill(0);
        }
    }
}
