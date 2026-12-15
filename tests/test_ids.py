import pytest

from signoff.models import SignoffError, is_valid_checkpoint_id, require_checkpoint_id


@pytest.mark.parametrize("value", [
    "01M9XSP9FA01X1G9Q3HTFSBWWD",  # real Entire checkpoint ID from this repo
    "01K9Q3V7M2X8T4R6N0B5C1D2E3",
    "7ZZZZZZZZZZZZZZZZZZZZZZZZZ",
    "a3b2c4d5e6f7",
])
def test_valid_checkpoint_ids(value):
    assert is_valid_checkpoint_id(value)
    assert require_checkpoint_id(value) == value


@pytest.mark.parametrize("value", [
    "", None, 123, "01K9",
    "01k9q3v7m2x8t4r6n0b5c1d2e3",    # lowercase ULID
    "01K9Q3V7M2X8T4R6N0B5C1D2EI",    # I is not Crockford base32
    "01K9Q3V7M2X8T4R6N0B5C1D2E3A",   # 27 chars
    "81K9Q3V7M2X8T4R6N0B5C1D2E3",    # first char > 7 overflows 48-bit time
    "A3B2C4D5E6F7",                  # uppercase hex
    "a3b2c4d5e6f",                   # 11 hex
    "a3b2c4d5e6f7; rm -rf /",
    "--full",
    "../../etc/passwd",
    "a3b2c4d5e6f7\n",
])
def test_invalid_checkpoint_ids(value):
    assert not is_valid_checkpoint_id(value)
    with pytest.raises(SignoffError):
        require_checkpoint_id(value)
