"""The "copia e cola" text of a static Pix QR code (EMV MPM, as BCB profiles it)."""

from __future__ import annotations

import re
import unicodedata

_EVP = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_PIX_KEY = re.compile(
    rf"(\d{{11}}|\d{{14}}|\+55\d{{10,11}}|{_EVP}|[a-z0-9._+-]+@[a-z0-9-]+(\.[a-z0-9-]+)+)"
)


def is_pix_key(key: str) -> bool:
    return len(key) <= 77 and _PIX_KEY.fullmatch(key) is not None


def crc16(payload: str) -> str:
    """CRC-16/CCITT-FALSE, the one the standard names."""
    crc = 0xFFFF
    for byte in payload.encode("ascii"):
        crc ^= byte << 8
        for _ in range(8):
            crc = (crc << 1 ^ 0x1021 if crc & 0x8000 else crc << 1) & 0xFFFF
    return f"{crc:04X}"


def _field(tag: str, value: str) -> str:
    if len(value) > 99:
        raise ValueError(f"field {tag} has {len(value)} characters; the limit is 99")
    return f"{tag}{len(value):02d}{value}"


def _plain(text: str, limit: int) -> str:
    # Lengths are counted in bytes by some readers and in characters by others.
    # Plain ASCII makes both counts agree.
    decomposed = unicodedata.normalize("NFD", text)
    return decomposed.encode("ascii", "ignore").decode()[:limit].strip()


def static_brcode(
    *, key: str, name: str, city: str, cents: int | None, txid: str = "***"
) -> str:
    if not is_pix_key(key):
        raise ValueError("not a valid Pix key")
    if txid != "***" and not re.fullmatch(r"[A-Za-z0-9]{1,25}", txid):
        raise ValueError("txid must have 1 to 25 letters and digits")
    name, city = _plain(name, 25), _plain(city, 15)
    if not name or not city:
        raise ValueError("name and city are required")
    amount = ""
    if cents is not None:
        if cents <= 0:
            raise ValueError("the amount must be positive")
        # Integers all the way: 0.1 + 0.2 has no place in a charge.
        amount = _field("54", f"{cents // 100}.{cents % 100:02d}")
    payload = (
        _field("00", "01")
        + _field("26", _field("00", "br.gov.bcb.pix") + _field("01", key))
        + _field("52", "0000")
        + _field("53", "986")
        + amount
        + _field("58", "BR")
        + _field("59", name)
        + _field("60", city)
        + _field("62", _field("05", txid))
        + "6304"
    )
    return payload + crc16(payload)
