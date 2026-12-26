"""PII egress: what may reach a model, what never does, and the name-token vault."""

from __future__ import annotations

import base64
import re
from datetime import timedelta

import pytest
from hypothesis import given
from hypothesis import settings as h_settings
from hypothesis import strategies as st

from peopleos.kernel.models.config import load_models_config
from peopleos.kernel.models.egress import EgressFilter, EgressViolation, TokenVault
from peopleos.kernel.pdp.governance import Governance
from peopleos.kernel.pii.patterns import verhoeff_check_digit

pytestmark = pytest.mark.governance


def _aadhaar(seed: str = "23456789012") -> str:
    return seed + verhoeff_check_digit(seed)


def _filter() -> EgressFilter:
    return EgressFilter(load_models_config().egress, Governance.load(), TokenVault("test-secret"))


@pytest.fixture
def egress() -> EgressFilter:
    return _filter()


RECORD = {
    "first_name": "Ravi",
    "last_name": "Nair",
    "email": "ravi.nair@tbo.example",
    "emp_id": "TBO-00123",
    "aadhaar": _aadhaar(),
    "pan": "ABCDE1234F",
    "pan_last4": "234F",
    "phone": "9876543210",
    "address": "12 MG Road, Kochi",
    "dob": "1990-01-01",
    "monthly_gross_inr": 85000,
    "bank_account": "12345678901234",
    "join_date": "2024-01-15",
    "title": "Senior Analyst",
    "band_key": "B2",
}


def test_p3_fields_partial_identifiers_and_money_never_leave(egress):
    res = egress.prepare(None, run_id="r1", payload=RECORD)
    dropped = {d["field"]: d["reason"] for d in res.fields_dropped}
    for f in (
        "aadhaar",
        "pan",
        "pan_last4",
        "phone",
        "address",
        "dob",
        "monthly_gross_inr",
        "bank_account",
    ):
        assert f in dropped, f
    assert dropped["pan_last4"] == "never_send:partial_identifier"
    for secret in ("Ravi", "Nair", "ABCDE1234F", "234F", "9876543210", "85000", "MG Road", "1990"):
        assert secret not in res.text, secret
    assert res.payload["title"] == "Senior Analyst"
    assert res.payload["join_date"] == "2024-01-15" and res.payload["band_key"] == "B2"
    assert set(res.fields_sent) == {
        "first_name",
        "last_name",
        "email",
        "emp_id",
        "join_date",
        "title",
        "band_key",
    }


def test_names_become_stable_per_run_tokens(egress):
    a = egress.prepare(None, run_id="r1", payload=RECORD)
    b = egress.prepare(None, run_id="r1", payload=RECORD)
    c = egress.prepare(None, run_id="r2", payload=RECORD)
    assert a.payload["first_name"] == b.payload["first_name"]
    assert re.fullmatch(r"EMP_[0-9a-f]{6}", a.payload["first_name"])
    assert a.payload["first_name"] != c.payload["first_name"]
    assert a.payload["email"].startswith("MAIL_") and a.payload["emp_id"].startswith("ID_")
    assert a.tokens[a.payload["first_name"]] == "NAME"


def test_free_text_is_masked_and_de_named(egress):
    text = (
        f"Ravi Nair (Ravi) asked about Aadhaar {_aadhaar()} and PAN ABCDE1234F; "
        "call 98765 43210, salary Rs 85,000, ref 123456789012345."
    )
    res = egress.prepare(
        None, run_id="r1", payload={"first_name": "Ravi", "last_name": "Nair", "ticket": text}
    )
    sent = res.payload["ticket"]
    for placeholder in ("[AADHAAR]", "[PAN]", "[PHONE_IN]", "[AMOUNT_INR]", "[LONG_DIGITS]"):
        assert placeholder in sent, (placeholder, sent)
    assert "Ravi" not in sent and "Nair" not in sent and res.payload["first_name"] in sent
    kinds = {e["kind"]: e["count"] for e in res.masked_entities}
    assert kinds["AADHAAR"] == 1 and kinds["NAME"] >= 2


def test_document_images_are_refused(egress):
    png = "data:image/png;base64," + base64.b64encode(b"\x89PNG" * 10).decode()
    for payload in (
        {"doc": png},
        {"scan": "iVBORw0KGgo="},
        {"file": b"\x89PNG"},
        {"blob": "A" * 3000},
        ["text", b"bytes"],
    ):
        with pytest.raises(EgressViolation):
            egress.prepare(None, run_id="r", payload=payload)


def test_identity_only_model_drops_p2_and_p3_requests_are_refused(egress):
    res = egress.prepare(
        None,
        run_id="r",
        payload={"first_name": "Ravi", "title": "Analyst"},
        allowed_data_classes=["P0", "P1"],
    )
    assert "first_name" not in res.payload and res.payload["title"] == "Analyst"
    with pytest.raises(EgressViolation):
        egress.prepare(None, run_id="r", payload={}, allowed_data_classes=["P0", "P1", "P2", "P3"])


def test_identifier_values_under_unknown_keys_are_dropped(egress):
    res = egress.prepare(
        None,
        run_id="r",
        payload={
            "note_ref": "ABCDE1234F",
            "contact": "someone@example.com",
            "n": 987654321012,
            "ok": 42,
            "amount": "Rs 5,000",
        },
    )
    reasons = {d["field"]: d["reason"] for d in res.fields_dropped}
    assert reasons == {
        "note_ref": "value:PAN",
        "contact": "value:EMAIL",
        "n": "value:LONG_DIGITS",
        "amount": "value:AMOUNT_INR",
    }
    assert res.payload == {"ok": 42}


def test_nested_structures_and_lists(egress):
    res = egress.prepare(
        None,
        run_id="r",
        payload={"items": [{"phone": "9876543210", "kind": "laptop"}, "PAN ABCDE1234F here", 7]},
    )
    assert res.payload == {"items": [{"kind": "laptop"}, "PAN [PAN] here", 7]}


@h_settings(max_examples=60, deadline=None)
@given(
    prefix=st.text(
        alphabet=st.characters(whitelist_categories=("Lu", "Ll", "Zs")), min_size=0, max_size=20
    ),
    aad=st.from_regex(r"[2-9][0-9]{11}", fullmatch=True),
    pan=st.from_regex(r"[A-Z]{5}[0-9]{4}[A-Z]", fullmatch=True),
    phone=st.from_regex(r"[6-9][0-9]{4} ?[0-9]{5}", fullmatch=True),
)
def test_no_identifier_survives_masking(prefix, aad, pan, phone):
    res = _filter().prepare(
        None, run_id="h", payload={"text": f"{prefix} {aad} / {pan} / {phone} / Rs 12,000"}
    )
    assert aad not in res.text and pan not in res.text and phone not in res.text
    assert not re.search(r"\d{8,}", res.text) and "12,000" not in res.text


@pytest.mark.db
def test_vault_round_trip_and_expiry(conn, envelope):
    vault = TokenVault("secret", ttl=timedelta(days=1), envelope=envelope)
    token = vault.tokenise(conn, "run-v", "Ravi Nair", "NAME")
    row = conn.execute(
        "select value_enc, kind from pii_token_vault where run_id = %s and token = %s",
        ("run-v", token),
    ).fetchone()
    assert row and row["value_enc"].startswith("v1:") and "Ravi" not in row["value_enc"]
    assert row["kind"] == "NAME"
    fresh = TokenVault("secret", envelope=envelope)  # no memory: must read the database
    assert fresh.detokenise(conn, "run-v", {"msg": f"{token} resigned", "list": [token]}) == {
        "msg": "Ravi Nair resigned",
        "list": ["Ravi Nair"],
    }
    expired = TokenVault("secret", ttl=timedelta(seconds=-5), envelope=envelope)
    t2 = expired.tokenise(conn, "run-v2", "Asha Pillai", "NAME")
    assert TokenVault("secret", envelope=envelope).lookup(conn, "run-v2", [t2]) == {}
    assert vault.purge_expired(conn) >= 1
