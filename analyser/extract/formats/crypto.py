"""Encrypted Office documents: identify the encryption and decrypt with the case password list (msoffcrypto-tool,
MIT). Covers OOXML Agile/Standard (ECMA-376), Word/Excel/PowerPoint 97-2003 RC4 / RC4 CryptoAPI and XOR
obfuscation (Excel), and Excel's default 'VelvetSweatshop' write-protection key."""
from __future__ import annotations

import io
from typing import Optional

DEFAULT_PASSWORDS = ["VelvetSweatshop"]   # Excel 'write-protected' workbooks use this key; not a real secret


def describe(data: bytes) -> str:
    try:
        import msoffcrypto
        of = msoffcrypto.OfficeFile(io.BytesIO(data))
        fmt = getattr(of, "format", "") or ""
        typ = getattr(of, "type", None) or ""
        names = {"agile": "ECMA-376 Agile (AES)", "standard": "ECMA-376 Standard (AES-128)",
                 "extensible": "ECMA-376 Extensible", "rc4": "RC4", "rc4_cryptoapi": "RC4 CryptoAPI",
                 "xor": "XOR obfuscation"}
        label = {"ooxml": "OOXML", "doc97": "Word 97-2003", "xls97": "Excel 97-2003", "ppt97": "PowerPoint 97-2003"
                 }.get(fmt, fmt)
        return f"{label} {names.get(typ, typ)}".strip() or "Office encryption"
    except Exception:  # noqa: BLE001
        return "Office encryption"


def decrypt(data: bytes, passwords: list) -> tuple[Optional[bytes], Optional[int], str]:
    """(decrypted bytes | None, index of the password that worked (-1 = built-in default), encryption label)."""
    label = describe(data)
    try:
        import msoffcrypto
    except ImportError:
        return None, None, label
    cands = [(i, p) for i, p in enumerate(passwords or [])] + [(-1, p) for p in DEFAULT_PASSWORDS]
    for idx, pw in cands:
        try:
            of = msoffcrypto.OfficeFile(io.BytesIO(data))
            if hasattr(of, "is_encrypted") and not of.is_encrypted():
                return None, None, label
            of.load_key(password=pw)
            out = io.BytesIO()
            of.decrypt(out)
            b = out.getvalue()
            if b:
                return b, idx, label
        except Exception:  # noqa: BLE001 - wrong password / unsupported variant
            continue
    return None, None, label
