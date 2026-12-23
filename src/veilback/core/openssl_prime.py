"""Safe primes from the OpenSSL library that is already on the machine (libcrypto, BN_generate_prime_ex, safe = 1).
Much faster than the pure Python search, and the call releases the interpreter lock, so several can run at once.
Randomness is OpenSSL's private generator, seeded by the operating system. The caller checks every number it gets."""
import ctypes
import functools
import sys

NAMES = {"win32": ("libcrypto-3.dll", "libcrypto-3-x64.dll"), "darwin": ("libcrypto.3.dylib",)}


@functools.lru_cache(maxsize=1)
def _lib():
    """libcrypto 3 with the few functions used here, or None when it cannot be loaded."""
    for name in NAMES.get(sys.platform, ("libcrypto.so.3",)):
        try:
            lib = ctypes.CDLL(name)
            ptr = ctypes.c_void_p
            for func, res, args in (("BN_secure_new", ptr, []), ("BN_clear_free", None, [ptr]),
                                    ("BN_generate_prime_ex", ctypes.c_int, [ptr, ctypes.c_int, ctypes.c_int, ptr, ptr, ptr]),
                                    ("BN_num_bits", ctypes.c_int, [ptr]),
                                    ("BN_bn2binpad", ctypes.c_int, [ptr, ctypes.c_char_p, ctypes.c_int])):
                f = getattr(lib, func)
                f.restype, f.argtypes = res, args
            return lib
        except (OSError, AttributeError):
            continue
    return None


def safe_prime(bits: int) -> int | None:
    """A candidate p = 2q + 1 of exactly `bits` bits, or None when the library is missing or refuses."""
    lib = _lib()
    if lib is None:
        return None
    bn = lib.BN_secure_new()
    if not bn:
        return None
    try:
        if lib.BN_generate_prime_ex(bn, bits, 1, None, None, None) != 1 or lib.BN_num_bits(bn) != bits:
            return None
        size = (bits + 7) // 8
        buf = ctypes.create_string_buffer(size)
        try:
            return int.from_bytes(buf.raw, "big") if lib.BN_bn2binpad(bn, buf, size) == size else None
        finally:
            ctypes.memset(buf, 0, size)
    finally:
        lib.BN_clear_free(bn)
