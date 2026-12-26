"""Envelope encryption for sensitive columns (Aadhaar, PAN, bank, phone, address).

Ciphertext format (text, safe to store in a `text` column):
    v1:<dek_id>:<base64 nonce>:<base64 ciphertext+tag>

The DEK table (`data_key`) stores only *wrapped* keys. Rotation creates a new active DEK; old
keys stay readable until `reencrypt()` has rewritten every row.
"""

from __future__ import annotations

import base64
import secrets
import threading
from dataclasses import dataclass
from typing import Any

import psycopg
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from peopleos.kernel.crypto.keyring import KeyProvider


@dataclass(frozen=True)
class EncryptedValue:
    token: str
    dek_id: str


class Envelope:
    def __init__(self, provider: KeyProvider) -> None:
        self.provider = provider
        self._deks: dict[str, bytes] = {}
        self._active: str | None = None
        self._lock = threading.Lock()

    # ---- key management (DB) -------------------------------------------------------------
    def ensure_active_key(self, conn: psycopg.Connection[Any]) -> str:
        """Return the active DEK id, creating one if the table is empty."""
        with self._lock:
            if self._active:
                return self._active
            row = conn.execute(
                "select dek_id, wrapped from data_key where retired_at is null order by created_at desc limit 1"
            ).fetchone()
            if row is None:
                dek = AESGCM.generate_key(bit_length=256)
                dek_id = "dek-" + secrets.token_hex(4)
                conn.execute(
                    "insert into data_key(dek_id, wrapped, provider_key_id) values (%s, %s, %s)",
                    (dek_id, self.provider.wrap(dek), self.provider.key_id),
                )
                self._deks[dek_id] = dek
            else:
                dek_id = row["dek_id"]
                self._deks[dek_id] = self.provider.unwrap(bytes(row["wrapped"]))
            self._active = dek_id
            return dek_id

    def _dek(self, conn: psycopg.Connection[Any] | None, dek_id: str) -> bytes:
        with self._lock:
            if dek_id in self._deks:
                return self._deks[dek_id]
        if conn is None:
            raise KeyError(f"unknown data key {dek_id} and no connection to load it")
        row = conn.execute("select wrapped from data_key where dek_id = %s", (dek_id,)).fetchone()
        if row is None:
            raise KeyError(f"unknown data key {dek_id}")
        dek = self.provider.unwrap(bytes(row["wrapped"]))
        with self._lock:
            self._deks[dek_id] = dek
        return dek

    def rotate(self, conn: psycopg.Connection[Any]) -> str:
        """Create a new active DEK. Old rows stay readable until re-encrypted."""
        with self._lock:
            conn.execute("update data_key set retired_at = now() where retired_at is null")
            dek = AESGCM.generate_key(bit_length=256)
            dek_id = "dek-" + secrets.token_hex(4)
            conn.execute(
                "insert into data_key(dek_id, wrapped, provider_key_id) values (%s, %s, %s)",
                (dek_id, self.provider.wrap(dek), self.provider.key_id),
            )
            self._deks[dek_id] = dek
            self._active = dek_id
            return dek_id

    # ---- encrypt / decrypt ----------------------------------------------------------------
    def encrypt(
        self, plaintext: str | None, conn: psycopg.Connection[Any] | None = None, aad: str = ""
    ) -> str | None:
        if plaintext is None or plaintext == "":
            return None
        if self._active is None:
            if conn is None:
                raise RuntimeError("call ensure_active_key(conn) once before encrypting")
            self.ensure_active_key(conn)
        assert self._active is not None
        dek = self._dek(conn, self._active)
        nonce = secrets.token_bytes(12)
        ct = AESGCM(dek).encrypt(nonce, plaintext.encode("utf-8"), aad.encode("utf-8"))
        return "v1:{}:{}:{}".format(
            self._active,
            base64.b64encode(nonce).decode("ascii"),
            base64.b64encode(ct).decode("ascii"),
        )

    def decrypt(
        self, token: str | None, conn: psycopg.Connection[Any] | None = None, aad: str = ""
    ) -> str | None:
        if not token:
            return None
        version, dek_id, nonce_b64, ct_b64 = token.split(":", 3)
        if version != "v1":
            raise ValueError("unknown ciphertext version")
        dek = self._dek(conn, dek_id)
        pt = AESGCM(dek).decrypt(
            base64.b64decode(nonce_b64), base64.b64decode(ct_b64), aad.encode("utf-8")
        )
        return pt.decode("utf-8")

    def reencrypt(
        self, conn: psycopg.Connection[Any], table: str, pk: str, columns: list[str]
    ) -> int:
        """Rewrite every encrypted column of `table` under the active DEK. Returns rows touched."""
        active = self.ensure_active_key(conn)
        cols = ", ".join(columns)
        rows = conn.execute(f"select {pk}, {cols} from {table}").fetchall()  # noqa: S608 - trusted names
        touched = 0
        for row in rows:
            updates = {}
            for c in columns:
                tok = row[c]
                if tok and not tok.startswith(f"v1:{active}:"):
                    updates[c] = self.encrypt(self.decrypt(tok, conn), conn)
            if updates:
                sets = ", ".join(f"{c} = %s" for c in updates)
                conn.execute(  # noqa: S608
                    f"update {table} set {sets} where {pk} = %s", (*updates.values(), row[pk])
                )
                touched += 1
        return touched


_default: Envelope | None = None


def get_envelope() -> Envelope:
    """Process-wide envelope built from settings (local keyring)."""
    global _default
    if _default is None:
        from peopleos.kernel.crypto.keyring import LocalKeyringProvider
        from peopleos.settings import REPO_ROOT, get_settings

        s = get_settings()
        _default = Envelope(
            LocalKeyringProvider(s.peopleos_master_key or None, keyring_dir=REPO_ROOT / ".keys")
        )
    return _default
