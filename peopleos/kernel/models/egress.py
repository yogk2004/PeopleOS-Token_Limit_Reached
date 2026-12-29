"""PII egress: the only path by which data reaches a model.

Rules from the brief: Aadhaar, PAN, bank details, phone, address, exact salary, health data,
complaints and document images never reach a model, and neither do partial identifiers such as
the last four digits (compare those in code). Names are replaced by per-run tokens (`EMP_xxxxxx`)
whose mapping is encrypted in `pii_token_vault` and never leaves the database. Everything that
*is* sent is logged masked in `model_payload_log` so a reviewer can see what the model saw.

The filter is deterministic: field names and governance classes decide what is dropped, the
recognisers in `peopleos.kernel.pii.patterns` mask identifiers inside free text, and a final scan
refuses to return a payload that still contains an identifier (fail closed).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import psycopg

from peopleos.kernel.clock import parse_duration
from peopleos.kernel.crypto.envelope import Envelope, get_envelope
from peopleos.kernel.errors import KernelError
from peopleos.kernel.models.config import EgressConfig
from peopleos.kernel.pdp.governance import Governance
from peopleos.kernel.pii.patterns import find_pii, mask_text

TOKEN_RE = re.compile(r"\b(?:EMP|MAIL|ID)_[0-9a-f]{6}\b")
ADHOC_RUN_ID = "adhoc"  # the vault key for a call made outside any workflow run
_DATA_URI = re.compile(r"^\s*data:[\w.+-]+/[\w.+-]+;base64,", re.IGNORECASE)
_LONG_BASE64 = re.compile(r"^[A-Za-z0-9+/=\r\n]{2000,}$")
BINARY_KEYS = frozenset(
    {"image", "photo", "scan", "document_image", "attachment", "bytes", "content_b64", "image_b64"}
)
_TABLES = ("person", "employment", "candidate", "vault.complaint", "diversity_voluntary")
_IDENTIFIER_KINDS = frozenset(
    {"AADHAAR", "PAN", "IFSC", "PHONE_IN", "LONG_DIGITS", "AMOUNT_INR", "EMAIL"}
)
_ID_KEYS = frozenset({"emp_id", "user_id", "cand_id", "candidate_id", "person_id", "id"})


class EgressViolation(KernelError):
    """The payload cannot be made safe for a model; the caller must fail safe (route to a human)."""


@dataclass
class EgressResult:
    payload: Any
    text: str
    fields_sent: list[str] = field(default_factory=list)
    fields_dropped: list[dict[str, str]] = field(default_factory=list)
    masked_entities: list[dict[str, Any]] = field(default_factory=list)
    tokens: dict[str, str] = field(default_factory=dict)  # token -> kind (values stay in the vault)

    def summary(self) -> dict[str, Any]:
        return {
            "fields_sent": len(self.fields_sent),
            "fields_dropped": len(self.fields_dropped),
            "entities": self.masked_entities,
            "tokens": len(self.tokens),
        }


class TokenVault:
    """Per-run, deterministic name tokens with an encrypted, TTL-bound mapping in Postgres."""

    def __init__(
        self, secret: str, ttl: timedelta | str = "P7D", envelope: Envelope | None = None
    ) -> None:
        self._secret = secret.encode("utf-8")
        self.ttl = parse_duration(ttl) if isinstance(ttl, str) else ttl
        self._envelope = envelope
        self._memory: dict[tuple[str, str], str] = {}

    @property
    def envelope(self) -> Envelope:
        return self._envelope or get_envelope()

    @staticmethod
    def _prefix(kind: str) -> str:
        return {"EMAIL": "MAIL", "ID": "ID"}.get(kind, "EMP")

    def token_for(self, run_id: str, kind: str, value: str) -> str:
        digest = hmac.new(
            self._secret, f"{run_id}|{kind}|{value.strip().lower()}".encode(), hashlib.sha256
        ).hexdigest()
        return f"{self._prefix(kind)}_{digest[:6]}"

    def tokenise(
        self, conn: psycopg.Connection[Any] | None, run_id: str, value: str, kind: str
    ) -> str:
        token = self.token_for(run_id, kind, value)
        self._memory[(run_id, token)] = value
        if conn is not None:
            enc = self.envelope.encrypt(value, conn, aad=f"{run_id}:{token}")
            conn.execute(
                """insert into pii_token_vault(run_id, token, value_enc, kind, expires_at)
                   values (%s, %s, %s, %s, now() + %s)
                   on conflict (run_id, token) do update set expires_at = excluded.expires_at""",
                (run_id, token, enc, kind, self.ttl),
            )
        return token

    def lookup(
        self, conn: psycopg.Connection[Any] | None, run_id: str, tokens: Iterable[str]
    ) -> dict[str, str]:
        wanted = list(dict.fromkeys(tokens))
        out = {t: self._memory[(run_id, t)] for t in wanted if (run_id, t) in self._memory}
        missing = [t for t in wanted if t not in out]
        if conn is not None and missing:
            rows = conn.execute(
                "select token, value_enc from pii_token_vault where run_id = %s and token = any(%s) and expires_at > now()",
                (run_id, missing),
            ).fetchall()
            for r in rows:
                value = self.envelope.decrypt(r["value_enc"], conn, aad=f"{run_id}:{r['token']}")
                out[r["token"]] = value or ""
        return out

    def detokenise(self, conn: psycopg.Connection[Any] | None, run_id: str, value: Any) -> Any:
        """Replace tokens with their values (inside the trust boundary only, e.g. before storing)."""
        if isinstance(value, str):
            tokens = TOKEN_RE.findall(value)
            if not tokens:
                return value
            mapping = self.lookup(conn, run_id, tokens)
            return TOKEN_RE.sub(lambda m: mapping.get(m.group(0), m.group(0)), value)
        if isinstance(value, Mapping):
            return {k: self.detokenise(conn, run_id, v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.detokenise(conn, run_id, v) for v in value]
        return value

    def purge_expired(self, conn: psycopg.Connection[Any]) -> int:
        cur = conn.execute("delete from pii_token_vault where expires_at <= now()")
        return int(cur.rowcount or 0)


@dataclass
class _State:
    run_id: str
    allowed: set[str]
    conn: psycopg.Connection[Any] | None
    names: dict[str, str] = field(default_factory=dict)  # value -> token
    tokens: dict[str, str] = field(default_factory=dict)  # token -> kind
    sent: list[str] = field(default_factory=list)
    dropped: list[dict[str, str]] = field(default_factory=list)
    entities: Counter[str] = field(default_factory=Counter)
    patterns: list[tuple[re.Pattern[str], str]] = field(default_factory=list)

    def compile_patterns(self) -> None:
        self.patterns = [
            (re.compile(r"(?<!\w)" + re.escape(name) + r"(?!\w)", re.IGNORECASE), token)
            for name, token in sorted(self.names.items(), key=lambda kv: -len(kv[0]))
        ]


class EgressFilter:
    def __init__(self, config: EgressConfig, governance: Governance, vault: TokenVault) -> None:
        self.config = config
        self.governance = governance
        self.vault = vault
        self._drop_keys = {k.lower() for k in config.drop_keys}
        self._suffixes = tuple(s.lower() for s in config.drop_key_suffixes)
        self._tokenise_keys = {k.lower() for k in config.tokenise_keys}

    # ---- public -------------------------------------------------------------------------------
    def prepare(
        self,
        conn: psycopg.Connection[Any] | None,
        *,
        run_id: str,
        payload: Any,
        allowed_data_classes: Iterable[str] = ("P0", "P1", "P2"),
        subject_names: Iterable[str] = (),
    ) -> EgressResult:
        allowed = set(allowed_data_classes)
        if "P3" in allowed:
            raise EgressViolation("P3 data may never be sent to a model")
        state = _State(run_id=run_id or ADHOC_RUN_ID, allowed=allowed, conn=conn)
        for name in subject_names:
            if isinstance(name, str) and len(name.strip()) >= 2:
                self._remember(state, name.strip(), "NAME")
        self._collect(payload, state)
        state.compile_patterns()
        cleaned = self._walk(payload, "", state)
        text = (
            cleaned
            if isinstance(cleaned, str)
            else json.dumps(cleaned, ensure_ascii=False, sort_keys=True, default=str)
        )
        leftover = sorted({m.kind for m in find_pii(text) if m.kind in _IDENTIFIER_KINDS})
        if leftover:
            raise EgressViolation(
                f"payload still contains {leftover} after masking; refusing to send it to a model"
            )
        entities = [{"kind": k, "count": n} for k, n in sorted(state.entities.items())]
        return EgressResult(
            payload=cleaned,
            text=text,
            fields_sent=state.sent,
            fields_dropped=state.dropped,
            masked_entities=entities,
            tokens=dict(state.tokens),
        )

    @staticmethod
    def mask_output(text: str) -> str:
        """Mask a model's answer before it is logged (it may repeat what it was told)."""
        return mask_text(text)[0]

    # ---- helpers ------------------------------------------------------------------------------
    def _remember(self, state: _State, value: str, kind: str) -> str:
        token = state.names.get(value)
        if token is None:
            token = self.vault.tokenise(state.conn, state.run_id, value, kind)
            state.names[value] = token
            state.tokens[token] = kind
        return token

    @staticmethod
    def _kind_for(key: str, value: str) -> str:
        if "@" in value:
            return "EMAIL"
        if key in _ID_KEYS or key.endswith("_id"):
            return "ID"
        return "NAME"

    def _collect(self, value: Any, state: _State) -> None:
        """First pass: tokenise every identity value so later free text can be de-named too."""
        if isinstance(value, Mapping):
            first = last = ""
            for k, v in value.items():
                key = str(k).lower()
                if key in self._tokenise_keys and isinstance(v, str) and v.strip():
                    if "P2" in state.allowed:
                        self._remember(state, v.strip(), self._kind_for(key, v))
                    if key == "first_name":
                        first = v.strip()
                    elif key == "last_name":
                        last = v.strip()
                elif isinstance(v, Mapping | list | tuple):
                    self._collect(v, state)
            if first and last and "P2" in state.allowed:
                self._remember(state, f"{first} {last}", "NAME")
        elif isinstance(value, list | tuple):
            for v in value:
                self._collect(v, state)

    def _is_binary(self, key: str, value: Any) -> bool:
        if isinstance(value, bytes | bytearray):
            return True
        if isinstance(value, str) and value.strip():
            return bool(
                key in BINARY_KEYS
                or _DATA_URI.match(value)
                or (len(value) >= 2000 and _LONG_BASE64.match(value))
            )
        return False

    def _drop_reason(self, key: str, state: _State) -> str | None:
        if key in self._drop_keys:
            return f"never_send:{key}"
        if key.endswith(self._suffixes):
            return "never_send:partial_identifier"
        for table in _TABLES:
            fq = f"{table}.{key}"
            if fq in self.governance.fields:
                cls = self.governance.field_class(fq)
                if cls == "P3" or self.governance.field_is_model_blind(fq):
                    return f"class:P3:{fq}"
                if cls not in state.allowed:
                    return f"class:{cls}:{fq}"
                break
        return None

    @staticmethod
    def _whole_identifier(value: str) -> str | None:
        stripped = value.strip()
        matches = find_pii(stripped)
        if len(matches) == 1 and matches[0].start == 0 and matches[0].end == len(stripped):
            return matches[0].kind
        return None

    def _clean_text(self, text: str, state: _State) -> str:
        masked, matches = mask_text(text)
        for m in matches:
            state.entities[m.kind] += 1
        for pattern, token in state.patterns:
            masked, n = pattern.subn(token, masked)
            if n:
                state.entities["NAME"] += n
        return masked

    def _scalar(self, key: str, value: Any, path: str, state: _State) -> tuple[bool, Any]:
        """Returns (keep, cleaned value)."""
        if value is None or isinstance(value, bool):
            return True, value
        if isinstance(value, int):
            if len(str(abs(value))) >= 8:
                state.dropped.append({"field": path, "reason": "value:LONG_DIGITS"})
                return False, None
            return True, value
        if isinstance(value, float):
            return True, value
        text = value if isinstance(value, str) else str(value)
        if key in self._tokenise_keys and text.strip():
            if "P2" not in state.allowed:
                state.dropped.append({"field": path, "reason": "class:P2:identity"})
                return False, None
            return True, self._remember(state, text.strip(), self._kind_for(key, text))
        kind = self._whole_identifier(text)
        if kind:
            state.dropped.append({"field": path, "reason": f"value:{kind}"})
            return False, None
        return True, self._clean_text(text, state)

    def _walk(self, value: Any, path: str, state: _State) -> Any:
        if isinstance(value, Mapping):
            out: dict[str, Any] = {}
            for k, v in value.items():
                key = str(k)
                lowered = key.lower()
                child = f"{path}.{key}" if path else key
                if self._is_binary(lowered, v):
                    raise EgressViolation(
                        f"{child}: document images and binary content never leave the machine"
                    )
                reason = self._drop_reason(lowered, state)
                if reason:
                    state.dropped.append({"field": child, "reason": reason})
                    continue
                if isinstance(v, Mapping | list | tuple):
                    out[key] = self._walk(v, child, state)
                    continue
                keep, cleaned = self._scalar(lowered, v, child, state)
                if keep:
                    out[key] = cleaned
                    state.sent.append(child)
            return out
        if isinstance(value, list | tuple):
            items: list[Any] = []
            for i, v in enumerate(value):
                child = f"{path}[{i}]"
                if isinstance(v, Mapping | list | tuple):
                    items.append(self._walk(v, child, state))
                    continue
                if self._is_binary("", v):
                    raise EgressViolation(f"{child}: binary content never leaves the machine")
                keep, cleaned = self._scalar("", v, child, state)
                if keep:
                    items.append(cleaned)
            return items
        if isinstance(value, bytes | bytearray):
            raise EgressViolation("binary content never leaves the machine")
        if isinstance(value, str):
            kind = self._whole_identifier(value)
            if kind:
                state.dropped.append({"field": path or "$", "reason": f"value:{kind}"})
                return ""
            return self._clean_text(value, state)
        return value
