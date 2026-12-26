from peopleos.kernel.pii.patterns import (
    find_pii,
    last4,
    mask_text,
    verhoeff_check_digit,
    verhoeff_valid,
)


def test_verhoeff_roundtrip():
    body = "23456789012"
    num = body + verhoeff_check_digit(body)
    assert verhoeff_valid(num)
    assert not verhoeff_valid(num[:-1] + str((int(num[-1]) + 1) % 10))
    assert not verhoeff_valid("1234")


def test_mask_indian_identifiers():
    text = (
        "Aadhaar 2345 6789 0128, PAN ABCPE1234F, IFSC HDFC0001234, phone +91 9876543210, "
        "mail ravi.nair@tbo.example, account 123456789012, salary Rs. 1,20,000"
    )
    masked, matches = mask_text(text)
    kinds = {m.kind for m in matches}
    assert {"AADHAAR", "PAN", "IFSC", "PHONE_IN", "EMAIL", "LONG_DIGITS", "AMOUNT_INR"} <= kinds
    for raw in (
        "2345 6789 0128",
        "ABCPE1234F",
        "HDFC0001234",
        "9876543210",
        "ravi.nair@tbo.example",
        "123456789012",
        "1,20,000",
    ):
        assert raw not in masked
    assert "[AADHAAR]" in masked and "[PAN]" in masked


def test_plain_text_untouched():
    text = "Priya's laptop (grade B bundle) is ready for Monday 23 Nov."
    masked, matches = mask_text(text)
    assert masked == text and matches == []


def test_find_pii_no_overlap():
    matches = find_pii("UAN 100123456789 and phone 9876543210")
    spans = [(m.start, m.end) for m in matches]
    for i in range(len(spans) - 1):
        assert spans[i][1] <= spans[i + 1][0]


def test_last4():
    assert last4("2345 6789 0128") == "0128"
    assert last4("ABCPE1234F") == "234F"
    assert last4(None) == ""
