"""MS-OXRTFCP compressed RTF (PR_RTF_COMPRESSED): LZFu decompression, MELA (uncompressed) and CRC.

Own implementation (no third-party dependency). ``compress()`` exists for test fixtures and for
writers; it produces valid LZFu streams with greedy dictionary matches.
"""
from __future__ import annotations

import struct
import zlib

PREBUF = (b"{\\rtf1\\ansi\\mac\\deff0\\deftab720{\\fonttbl;}{\\f0\\fnil \\froman \\fswiss \\fmodern \\fscript "
          b"\\fdecor MS Sans SerifSymbolArialTimes New RomanCourier{\\colortbl\\red0\\green0\\blue0\r\n\\par "
          b"\\pard\\plain\\f0\\fs20\\b\\i\\u\\tab\\tx")
COMPRESSED = 0x75465A4C   # 'LZFu'
UNCOMPRESSED = 0x414C454D  # 'MELA'


class RtfCompressionError(ValueError):
    pass


def crc32(data: bytes) -> int:
    """MS-OXRTFCP CRC: standard CRC-32 table, initial value 0, no final XOR."""
    return zlib.crc32(data, 0xFFFFFFFF) ^ 0xFFFFFFFF


def decompress(data: bytes, check_crc: bool = False) -> bytes:
    if len(data) < 16:
        raise RtfCompressionError("compressed RTF shorter than its header")
    comp_size, raw_size, ctype, crc = struct.unpack_from("<IIII", data, 0)
    body = data[16:4 + comp_size] if comp_size >= 12 else data[16:]
    if ctype == UNCOMPRESSED:
        return bytes(data[16:16 + raw_size])
    if ctype != COMPRESSED:
        raise RtfCompressionError(f"unknown compressed RTF type 0x{ctype:08x}")
    if check_crc and crc32(body) != crc:
        raise RtfCompressionError("compressed RTF CRC mismatch")
    dic = bytearray(4096)
    dic[:len(PREBUF)] = PREBUF
    wpos = len(PREBUF)
    out = bytearray()
    i, n = 0, len(body)
    limit = raw_size + 4096 if raw_size else 1 << 30
    while i < n:
        ctrl = body[i]
        i += 1
        for bit in range(8):
            if i >= n:
                break
            if ctrl & (1 << bit):
                if i + 1 >= n:
                    i = n
                    break
                ref = (body[i] << 8) | body[i + 1]
                i += 2
                off, ln = ref >> 4, (ref & 0x0F) + 2
                if off == wpos:
                    return bytes(out[:raw_size] if raw_size else out)
                for _ in range(ln):
                    c = dic[off]
                    out.append(c)
                    dic[wpos] = c
                    wpos = (wpos + 1) & 0xFFF
                    off = (off + 1) & 0xFFF
            else:
                c = body[i]
                i += 1
                out.append(c)
                dic[wpos] = c
                wpos = (wpos + 1) & 0xFFF
            if len(out) > limit:
                raise RtfCompressionError("compressed RTF expands beyond its declared size")
    return bytes(out[:raw_size] if raw_size else out)


def compress(raw: bytes, uncompressed: bool = False) -> bytes:
    if uncompressed:
        return struct.pack("<IIII", len(raw) + 12, len(raw), UNCOMPRESSED, 0) + raw
    dic = bytearray(4096)
    dic[:len(PREBUF)] = PREBUF
    wpos = len(PREBUF)
    filled = len(PREBUF)
    out = bytearray()
    i = 0
    n = len(raw)
    done = False
    while not done:
        ctrl_pos = len(out)
        out.append(0)
        ctrl = 0
        for bit in range(8):
            if i >= n:
                ctrl |= 1 << bit
                out += struct.pack(">H", wpos << 4)
                done = True
                break
            best_len, best_off = 0, 0
            maxlen = min(17, n - i)
            if maxlen >= 2:
                first = raw[i]
                for start in range(0, min(filled, 4096)):
                    if dic[start] != first or start == wpos:
                        continue
                    ln = 0
                    # matches may not run into the write position (keeps the logic simple)
                    while ln < maxlen and ((start + ln) & 0xFFF) != wpos and dic[(start + ln) & 0xFFF] == raw[i + ln]:
                        ln += 1
                    if ln > best_len:
                        best_len, best_off = ln, start
                        if ln == maxlen:
                            break
            if best_len >= 2:
                ctrl |= 1 << bit
                out += struct.pack(">H", (best_off << 4) | (best_len - 2))
                chunk = raw[i:i + best_len]
                i += best_len
            else:
                out.append(raw[i])
                chunk = raw[i:i + 1]
                i += 1
            for c in chunk:
                dic[wpos] = c
                wpos = (wpos + 1) & 0xFFF
                filled = min(4096, filled + 1)
        out[ctrl_pos] = ctrl
    body = bytes(out)
    return struct.pack("<IIII", len(body) + 12, len(raw), COMPRESSED, crc32(body)) + body
