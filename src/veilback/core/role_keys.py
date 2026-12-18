"""Per cycle x role blind-signing keys at rest (RULES B4; master-key encryption as in secretbox).
Pure: no I/O. The master key is handed in by the caller; the private key is ciphertext everywhere but inside the
one function that signs."""
import base64

from cryptography.hazmat.primitives import serialization

from veilback.core import blind_ballot
from veilback.core.secretbox import decrypt_secret, encrypt_secret

ROLES = ("self", "manager", "peer", "report")


def generate_role_key(master_key: str, bits: int = 4096) -> dict:
    """One new RSA key: DER SPKI public key, its B4 fingerprint (S2 display format), the private key encrypted."""
    sk = blind_ballot.generate_keypair(bits)
    pk = sk.public_key()
    der_priv = sk.private_bytes(
        serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    return {
        "sign_public_key": pk.public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo),
        "sign_fingerprint": blind_ballot.fingerprint(pk),
        "sign_private_key_enc": encrypt_secret(base64.b64encode(der_priv).decode("ascii"), master_key),
    }


def sign_blinded(private_key_enc: bytes, master_key: str, blinded_msg: bytes, info: bytes) -> bytes:
    """Decrypt the signing key in memory, blind-sign under the key derived for the public metadata `info` (B7,
    RSAPBSSA draft-02), drop it. Raises BallotError on a malformed message. The one signer for stored keys."""
    der = base64.b64decode(decrypt_secret(bytes(private_key_enc), master_key))
    sk = serialization.load_der_private_key(der, password=None)
    return blind_ballot.blind_sign(sk, blinded_msg, info)
