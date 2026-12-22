"""Check the signature of an update the way the installed app does, in the standard library only.

Tauri signs updates with minisign, whose signatures are Ed25519. The checks follow
tauri-plugin-updater 2.14.1 and minisign-verify 0.3.0. Copied from speech-subtitle-ai, whose
releases it has checked.
"""

from __future__ import annotations

import base64
import hashlib

# Ed25519 verification as in RFC 8032 section 6, enough to check a minisign signature.
_P = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_SQRT_M1 = pow(2, (_P - 1) // 4, _P)
_Point = tuple[int, int, int, int]


def _add(a: _Point, b: _Point) -> _Point:
    e = (a[1] + a[0]) * (b[1] + b[0]) - (a[1] - a[0]) * (b[1] - b[0])
    f = 2 * a[2] * b[2] - 2 * a[3] * b[3] * _D
    g = 2 * a[2] * b[2] + 2 * a[3] * b[3] * _D
    h = (a[1] + a[0]) * (b[1] + b[0]) + (a[1] - a[0]) * (b[1] - b[0])
    return (e * f % _P, g * h % _P, f * g % _P, e * h % _P)


def _times(n: int, a: _Point) -> _Point:
    out: _Point = (0, 1, 1, 0)
    while n:
        if n & 1:
            out = _add(out, a)
        a = _add(a, a)
        n >>= 1
    return out


def _point(y: int, sign: int) -> _Point | None:
    if y >= _P:
        return None
    x2 = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P:
        x = x * _SQRT_M1 % _P
    if (x * x - x2) % _P or (x == 0 and sign):
        return None
    if x & 1 != sign:
        x = _P - x
    return (x, y, 1, x * y % _P)


def _decode(raw: bytes) -> _Point | None:
    y = int.from_bytes(raw, "little")
    return _point(y & (2**255 - 1), y >> 255)


_BASE = _point(4 * pow(5, _P - 2, _P) % _P, 0)


def _ed25519_verify(public: bytes, message: bytes, signature: bytes) -> bool:
    a, r = _decode(public), _decode(signature[:32])
    s = int.from_bytes(signature[32:], "little")
    if a is None or r is None or _BASE is None or s >= _L:
        return False
    k = int.from_bytes(hashlib.sha512(signature[:32] + public + message).digest(), "little")
    left, right = _times(s, _BASE), _add(r, _times(k % _L, a))
    return (left[0] * right[2] - right[0] * left[2]) % _P == 0 and (
        left[1] * right[2] - right[1] * left[2]
    ) % _P == 0


def _strict_b64(text: str) -> bytes:
    """Base64 the updater's decoders accept: padded, and nothing in the spare bits."""
    raw = base64.b64decode(text, validate=True)
    if base64.b64encode(raw).decode("ascii") != text:
        raise ValueError("not canonical base64")
    return raw


def _minisign_lines(text: str) -> list[str]:
    """The lines of a Tauri key or signature string, which is a minisign file in base64.

    Split the way Rust's str::lines splits: only at a line feed, dropping one carriage return
    before it.
    """
    *ended, tail = _strict_b64(text).decode("utf-8").split("\n")
    return [line.removesuffix("\r") for line in ended] + ([tail] if tail else [])


def _key_id(raw: bytes) -> str:
    """The id minisign prints for the key bytes after the two algorithm bytes."""
    return f"{int.from_bytes(raw[2:10], 'little'):016X}"


class SignatureError(Exception):
    pass


def verify(data: bytes, signature: str, public_key: str, version: str) -> None:
    """Raises when an app with `public_key` would refuse `data` as the update to `version`."""
    try:
        key = _strict_b64(_minisign_lines(public_key)[1])
    except (ValueError, IndexError) as error:
        raise SignatureError("the public key is not one of minisign") from error
    try:
        _, first, trusted, second = _minisign_lines(signature)[:4]
        signed, signed_comment = _strict_b64(first), _strict_b64(second)
    except ValueError as error:
        raise SignatureError("this is not a minisign signature") from error
    comment = trusted.removeprefix("trusted comment: ")
    if len(key) != 42 or key[:2] != b"Ed":
        raise SignatureError("the public key is not an Ed25519 one")
    if len(signed) != 74 or len(signed_comment) != 64 or signed[:2] not in (b"Ed", b"ED"):
        raise SignatureError("this is not a minisign signature")
    if signed[2:10] != key[2:10]:
        raise SignatureError(f"made with the key {_key_id(signed)}, not with {_key_id(key)}")
    message = hashlib.blake2b(data).digest() if signed[:2] == b"ED" else data
    if not _ed25519_verify(key[10:], message, signed[10:]) or not _ed25519_verify(
        key[10:], signed[10:] + comment.encode("utf-8"), signed_comment
    ):
        raise SignatureError("the file is not the one that was signed")
    if f"version:{version}" not in comment.split("\t"):
        raise SignatureError(f"signed as something else than version {version}: {comment}")
