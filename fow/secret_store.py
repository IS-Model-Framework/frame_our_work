"""Small user-scoped secret storage used by local desktop settings."""

from __future__ import annotations

import base64
import ctypes
import hashlib
import hmac
import os
import secrets
from pathlib import Path


class SecretStore:
    def __init__(self, key_path: str | Path):
        self.key_path = Path(key_path)

    def protect(self, value: str) -> str:
        raw = value.encode("utf-8")
        if os.name == "nt":
            return "dpapi:" + base64.b64encode(_dpapi(raw, protect=True)).decode("ascii")
        key = self._key()
        nonce = secrets.token_bytes(16)
        cipher = _xor(raw, key, nonce)
        tag = hmac.new(key, nonce + cipher, hashlib.sha256).digest()
        return "local:" + base64.b64encode(nonce + tag + cipher).decode("ascii")

    def unprotect(self, value: str) -> str:
        if value.startswith("dpapi:") and os.name == "nt":
            raw = _dpapi(base64.b64decode(value[6:]), protect=False)
        elif value.startswith("local:"):
            payload = base64.b64decode(value[6:])
            nonce, tag, cipher = payload[:16], payload[16:48], payload[48:]
            key = self._key()
            if not hmac.compare_digest(tag, hmac.new(key, nonce + cipher, hashlib.sha256).digest()):
                raise ValueError("secret integrity check failed")
            raw = _xor(cipher, key, nonce)
        else:
            raise ValueError("unsupported secret format")
        return raw.decode("utf-8")

    def _key(self) -> bytes:
        self.key_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            key = self.key_path.read_bytes()
        except FileNotFoundError:
            key = secrets.token_bytes(32)
            fd = os.open(self.key_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            try:
                os.write(fd, key)
            finally:
                os.close(fd)
        if len(key) != 32:
            raise ValueError("invalid local secret key")
        try:
            os.chmod(self.key_path, 0o600)
        except OSError:
            pass
        return key


def _xor(value: bytes, key: bytes, nonce: bytes) -> bytes:
    stream = bytearray()
    counter = 0
    while len(stream) < len(value):
        stream.extend(hashlib.sha256(key + nonce + counter.to_bytes(4, "big")).digest())
        counter += 1
    return bytes(a ^ b for a, b in zip(value, stream))


def _dpapi(value: bytes, *, protect: bool) -> bytes:
    class Blob(ctypes.Structure):
        _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

    source = ctypes.create_string_buffer(value)
    input_blob = Blob(len(value), ctypes.cast(source, ctypes.POINTER(ctypes.c_ubyte)))
    output_blob = Blob()
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    if not fn(ctypes.byref(input_blob), None, None, None, None, 0, ctypes.byref(output_blob)):
        raise OSError("Windows DPAPI failed")
    try:
        return ctypes.string_at(output_blob.pbData, output_blob.cbData)
    finally:
        kernel32.LocalFree(output_blob.pbData)
