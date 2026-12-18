"""Master-key encryption of per-cycle keys at rest: Fernet, the key handed in by the caller. A
self-contained module (tiny, no host knowledge, so a port would be ceremony). Same token format, so existing ciphertext keeps decrypting."""
from cryptography.fernet import Fernet, InvalidToken


class DecryptionError(Exception):
    """Wrong/rotated master key or corrupted ciphertext; never a partial plaintext."""


def encrypt_secret(plaintext: str, master_key: str) -> bytes:
    if not plaintext:
        raise ValueError("refusing to encrypt an empty secret")
    return Fernet(master_key).encrypt(plaintext.encode("utf-8"))


def decrypt_secret(ciphertext: bytes, master_key: str) -> str:
    try:
        return Fernet(master_key).decrypt(ciphertext).decode("utf-8")
    except InvalidToken as e:
        raise DecryptionError("ciphertext did not decrypt with the given master key") from e
