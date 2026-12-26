import pytest
from cryptography.exceptions import InvalidTag

from peopleos.kernel.crypto import LocalKeyringProvider


def test_local_keyring_wrap_unwrap(tmp_path):
    p = LocalKeyringProvider(keyring_dir=tmp_path)
    assert (tmp_path / "master.key").exists()
    dek = b"\x01" * 32
    wrapped = p.wrap(dek)
    assert wrapped != dek and p.unwrap(wrapped) == dek
    # a different master key cannot unwrap
    other = LocalKeyringProvider("22" * 32)
    with pytest.raises(InvalidTag):
        other.unwrap(wrapped)


def test_master_key_length():
    with pytest.raises(ValueError):
        LocalKeyringProvider("abcd")


@pytest.mark.db
def test_envelope_roundtrip_and_rotation(db, envelope):
    with db.tx(admin=True) as conn:
        tok = envelope.encrypt("2345 6789 0128", conn)
        assert tok.startswith("v1:dek-") and "2345" not in tok
        assert envelope.decrypt(tok, conn) == "2345 6789 0128"
        assert envelope.encrypt("x", conn) != envelope.encrypt("x", conn)  # fresh nonce every time
        old = tok
        new_id = envelope.rotate(conn)
        assert envelope.decrypt(old, conn) == "2345 6789 0128"  # old key still readable
        fresh = envelope.encrypt("hello", conn)
        assert fresh.split(":")[1] == new_id
        assert envelope.decrypt(None) is None and envelope.encrypt("", conn) is None
