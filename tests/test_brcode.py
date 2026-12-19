from __future__ import annotations

import pytest

from pix_charge.brcode import crc16, is_pix_key, static_brcode

EVP = "123e4567-e12b-12d1-a456-426655440000"


def test_matches_the_published_example_byte_for_byte() -> None:
    assert static_brcode(
        key=EVP, name="Fulano de Tal", city="BRASILIA", cents=None
    ) == (
        "00020126580014br.gov.bcb.pix0136123e4567-e12b-12d1-a456-426655440000"
        "5204000053039865802BR5913Fulano de Tal6008BRASILIA62070503***63041D3D"
    )


def test_crc_check_value() -> None:
    # The published check value of CRC-16/CCITT-FALSE.
    assert crc16("123456789") == "29B1"


@pytest.mark.parametrize(
    ("cents", "field"),
    [(1, "54040.01"), (10, "54040.10"), (1990, "540519.90"), (10**8, "541010000")],
)
def test_amount_is_exact(cents: int, field: str) -> None:
    assert field in static_brcode(key=EVP, name="A", city="B", cents=cents)


def test_accents_are_removed_and_long_names_are_cut() -> None:
    code = static_brcode(
        key=EVP, name="Açaí do João Conceição Assunção", city="Belém", cents=1
    )
    assert "5925Acai do Joao Conceicao As6005Belem" in code


@pytest.mark.parametrize(
    "key",
    ["12345678909", "12345678000195", "+5591987654321", "ana@example.com", EVP],
)
def test_accepted_keys(key: str) -> None:
    assert is_pix_key(key)


@pytest.mark.parametrize(
    "key", ["", "123", "529.982.247-25", "91987654321x", "a@b", "x" * 70 + "@a.co.uk"]
)
def test_rejected_keys(key: str) -> None:
    assert not is_pix_key(key)
    with pytest.raises(ValueError):
        static_brcode(key=key, name="A", city="B", cents=1)


@pytest.mark.parametrize("txid", ["", "a" * 26, "has space", "acentuação"])
def test_rejected_txid(txid: str) -> None:
    with pytest.raises(ValueError, match="txid"):
        static_brcode(key=EVP, name="A", city="B", cents=1, txid=txid)
