"""Encryption at rest: scrypt (passphrase -> key) + AES-256-GCM.

File layout: MAGIC | 16-byte salt | 12-byte nonce | ciphertext + tag.
MAGIC carries the format version and is authenticated together with the salt.
The key is never written to disk: a lost passphrase cannot be recovered.
"""

from __future__ import annotations

import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

MAGIC = b"KUNINSAN1\n"
SALT_LEN = 16
NONCE_LEN = 12
HEADER_LEN = len(MAGIC) + SALT_LEN


class StoreError(Exception):
    """The store file can't be used."""


class WrongPassphrase(StoreError):
    """Wrong passphrase, or the file was changed or damaged."""


def new_salt() -> bytes:
    return os.urandom(SALT_LEN)


def derive_key(passphrase: str, salt: bytes) -> bytes:
    if not passphrase:
        raise ValueError("passphrase must not be empty")
    # Changing these costs needs a new MAGIC version. Uses about 128 MB of memory.
    return Scrypt(salt=salt, length=32, n=2**17, r=8, p=1).derive(passphrase.encode("utf-8"))


def encrypt(key: bytes, salt: bytes, plaintext: bytes) -> bytes:
    header = MAGIC + salt
    nonce = os.urandom(NONCE_LEN)
    return header + nonce + AESGCM(key).encrypt(nonce, plaintext, header)


def read_salt(blob: bytes) -> bytes:
    if not blob.startswith(MAGIC) or len(blob) < HEADER_LEN + NONCE_LEN + 16:
        raise StoreError("not a Kun Insan memory store, or the file is cut short")
    return blob[len(MAGIC) : HEADER_LEN]


def decrypt(key: bytes, blob: bytes) -> bytes:
    header, rest = blob[:HEADER_LEN], blob[HEADER_LEN:]
    try:
        return AESGCM(key).decrypt(rest[:NONCE_LEN], rest[NONCE_LEN:], header)
    except InvalidTag:
        raise WrongPassphrase("wrong passphrase, or the file was changed or damaged") from None
