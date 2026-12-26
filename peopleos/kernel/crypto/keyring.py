"""Key providers.

A *data encryption key* (DEK) encrypts rows. A *key provider* wraps (encrypts) DEKs with a
master key that never touches the database. The demo uses a local keyring file; production
plugs a cloud KMS by implementing the same three methods.
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path
from typing import Protocol

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class KeyProvider(Protocol):
    key_id: str

    def wrap(self, dek: bytes) -> bytes: ...

    def unwrap(self, wrapped: bytes) -> bytes: ...


class LocalKeyringProvider:
    """Master key from `PEOPLEOS_MASTER_KEY` (64 hex chars) or from `.keys/master.key`.

    The file is created on first use with owner-only permissions and is git-ignored.
    """

    key_id = "local-keyring-v1"

    def __init__(self, master_hex: str | None = None, keyring_dir: Path | None = None) -> None:
        if master_hex:
            raw = bytes.fromhex(master_hex)
        else:
            path = (keyring_dir or Path(".keys")) / "master.key"
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(secrets.token_hex(32), encoding="utf-8")
                try:
                    os.chmod(path, 0o600)
                except OSError:  # Windows: ACLs apply instead
                    pass
            raw = bytes.fromhex(path.read_text(encoding="utf-8").strip())
        if len(raw) != 32:
            raise ValueError("master key must be 32 bytes (64 hex characters)")
        self._aead = AESGCM(raw)

    def wrap(self, dek: bytes) -> bytes:
        nonce = secrets.token_bytes(12)
        return nonce + self._aead.encrypt(nonce, dek, b"peopleos-dek")

    def unwrap(self, wrapped: bytes) -> bytes:
        return self._aead.decrypt(wrapped[:12], wrapped[12:], b"peopleos-dek")


class KmsKeyProvider:
    """Template for a cloud KMS (AWS KMS, GCP KMS, Azure Key Vault).

    Implement `wrap`/`unwrap` with the provider SDK's Encrypt/Decrypt calls and set
    `CRYPTO_PROVIDER=kms` in settings. Nothing else in the kernel changes.
    """

    key_id = "kms"

    def __init__(self, key_arn: str) -> None:
        self.key_arn = key_arn

    def wrap(self, dek: bytes) -> bytes:  # pragma: no cover - template
        raise NotImplementedError("plug in your KMS SDK here (see docs/SECURITY_AND_PRIVACY.md)")

    def unwrap(self, wrapped: bytes) -> bytes:  # pragma: no cover - template
        raise NotImplementedError("plug in your KMS SDK here (see docs/SECURITY_AND_PRIVACY.md)")
