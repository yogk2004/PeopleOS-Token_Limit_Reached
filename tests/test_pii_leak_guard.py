"""PII leak guard.

Three places an identifier could escape the record: a log line, a model payload, or a column that
should hold ciphertext. Each is checked here. The model-payload check is structural today (no
model calls exist yet) and becomes the real gate once the gateway writes `model_payload_log`.
"""

from __future__ import annotations

import logging
import re

import pytest

from peopleos.kernel.logging import RedactingJsonFormatter
from peopleos.kernel.pii.patterns import find_pii, mask_text

SAMPLES = {
    "AADHAAR": "2345 6789 0124",
    "PAN": "ABCDE1234F",
    "IFSC": "HDFC0001234",
    "PHONE_IN": "+91 98765 43210".replace(" ", ""),
    "EMAIL": "someone@example.com",
    "AMOUNT_INR": "₹1,25,000",
    "LONG_DIGITS": "123456789012",
}

CIPHERTEXT = re.compile(r"^v1:[A-Za-z0-9_-]+:[A-Za-z0-9+/=]+:[A-Za-z0-9+/=]+$")

ENC_COLUMNS = (
    "phone_enc",
    "address_enc",
    "aadhaar_enc",
    "pan_enc",
    "bank_account_enc",
    "uan_enc",
)


def _format(record_msg: str, **extra: str) -> str:
    rec = logging.LogRecord("t", logging.INFO, __file__, 1, record_msg, None, None)
    for k, v in extra.items():
        setattr(rec, k, v)
    return RedactingJsonFormatter().format(rec)


@pytest.mark.parametrize("kind,value", sorted(SAMPLES.items()))
def test_logger_masks_each_kind(kind: str, value: str) -> None:
    out = _format(f"processing {value} for step")
    assert value not in out, f"{kind} leaked into log line"
    assert f"[{kind}]" in out or find_pii(out) == []


def test_logger_masks_extra_fields() -> None:
    out = _format("hello", principal="ABCDE1234F", event="call 9876543210")
    assert "ABCDE1234F" not in out and "9876543210" not in out


def test_logger_masks_exceptions() -> None:
    try:
        raise ValueError("bad PAN ABCDE1234F in row")
    except ValueError as exc:
        rec = logging.LogRecord(
            "t", logging.ERROR, __file__, 1, "boom", None, (type(exc), exc, exc.__traceback__)
        )
        out = RedactingJsonFormatter().format(rec)
    assert "ABCDE1234F" not in out


def test_mask_text_leaves_no_residue() -> None:
    text = " ".join(SAMPLES.values())
    masked, matches = mask_text(text)
    assert matches, "sample text should contain PII"
    assert find_pii(masked) == [], masked


@pytest.mark.db
def test_model_payload_log_holds_no_pii(conn) -> None:
    rows = conn.execute("select id, masked_payload from model_payload_log").fetchall()
    for row in rows:
        hits = find_pii(row["masked_payload"])
        assert hits == [], f"payload {row['id']} contains {[h.kind for h in hits]}"


@pytest.mark.db
def test_encrypted_columns_hold_ciphertext_only(conn) -> None:
    cols = ", ".join(ENC_COLUMNS)
    rows = conn.execute(f"select person_id, {cols} from person").fetchall()
    assert rows
    for row in rows:
        for col in ENC_COLUMNS:
            val = row[col]
            if val is None:
                continue
            assert val.startswith("v1:"), (
                f"{col} for {row['person_id']} is not an envelope ciphertext"
            )
            assert CIPHERTEXT.match(val), f"{col} does not have the v1 envelope shape"


@pytest.mark.db
def test_last4_columns_never_hold_full_value(conn) -> None:
    rows = conn.execute(
        "select aadhaar_last4, pan_last4, phone_last4, bank_last4, uan_last4 from person"
    ).fetchall()
    for row in rows:
        for col, val in row.items():
            if val is not None:
                assert len(val) <= 4, f"{col} holds more than four characters"
