"""Double Metaphone (Lawrence Philips, 2000) - compact pure-Python port used by analyser.features.fuzzy.

double_metaphone("Smith") -> ("SM0", "XMT"). Codes are truncated to 4 characters as in the reference algorithm.
"""
from __future__ import annotations

import re

_VOWELS = set("AEIOUY")
_NONAZ = re.compile(r"[^A-Z]")
_SLAVO = ("W", "K", "CZ", "WITZ")


def double_metaphone(word: str, maxlen: int = 4) -> tuple[str, str]:
    w = _NONAZ.sub("", (word or "").upper())
    if not w:
        return "", ""
    n = len(w)
    s = w + "     "
    pri: list[str] = []
    sec: list[str] = []
    slavo = any(x in w for x in _SLAVO)

    def at(i, *subs):
        return i >= 0 and s.startswith(subs, i)

    def vowel(i):
        return 0 <= i < n and s[i] in _VOWELS

    ln = [0, 0]

    def add(a, b=None):
        b = a if b is None else b
        pri.append(a)
        sec.append(b)
        ln[0] += len(a)
        ln[1] += len(b)

    def germanic():
        return at(0, "VAN ", "VON ") or at(0, "SCH")

    i = 0
    if at(0, "GN", "KN", "PN", "WR", "PS"):
        i = 1
    if s[0] == "X":
        add("S")
        i = 1
    while i < n and (ln[0] < maxlen or ln[1] < maxlen):
        c = s[i]
        if c in _VOWELS:
            if i == 0:
                add("A")
            i += 1
            continue
        if c == "B":
            add("P")
            i += 2 if s[i + 1] == "B" else 1
        elif c == "C":
            if i > 1 and not vowel(i - 2) and at(i - 1, "ACH") and s[i + 2] != "I" and (s[i + 2] != "E" or at(i - 2, "BACHER", "MACHER")):
                add("K")
                i += 2
            elif i == 0 and at(i, "CAESAR"):
                add("S")
                i += 2
            elif at(i, "CHIA"):
                add("K")
                i += 2
            elif at(i, "CH"):
                if i > 0 and at(i, "CHAE"):
                    add("K", "X")
                elif i == 0 and (at(i + 1, "HARAC", "HARIS") or at(i + 1, "HOR", "HYM", "HIA", "HEM")) and not at(0, "CHORE"):
                    add("K")
                elif germanic() or at(i - 2, "ORCHES", "ARCHIT", "ORCHID") or at(i + 2, "T", "S") or (
                        (i == 0 or at(i - 1, "A", "O", "U", "E")) and at(i + 2, "L", "R", "N", "M", "B", "H", "F", "V", "W", " ")):
                    add("K")
                elif i > 0:
                    add("X", "K") if at(0, "MC") else add("X", "K")
                else:
                    add("X")
                i += 2
            elif at(i, "CZ") and not at(i - 2, "WICZ"):
                add("S", "X")
                i += 2
            elif at(i + 1, "CIA"):
                add("X")
                i += 3
            elif at(i, "CC") and not (i == 1 and s[0] == "M"):
                if at(i + 2, "I", "E", "H") and not at(i + 2, "HU"):
                    if (i == 1 and s[0] == "A") or at(i - 1, "UCCEE", "UCCES"):
                        add("KS")
                    else:
                        add("X")
                    i += 3
                else:
                    add("K")
                    i += 2
            elif at(i, "CK", "CG", "CQ"):
                add("K")
                i += 2
            elif at(i, "CI", "CE", "CY"):
                add("S", "X") if at(i, "CIO", "CIE", "CIA") else add("S")
                i += 2
            else:
                add("K")
                if at(i + 1, " C", " Q", " G"):
                    i += 3
                elif at(i + 1, "C", "K", "Q") and not at(i + 1, "CE", "CI"):
                    i += 2
                else:
                    i += 1
        elif c == "D":
            if at(i, "DG"):
                if at(i + 2, "I", "E", "Y"):
                    add("J")
                    i += 3
                else:
                    add("TK")
                    i += 2
            elif at(i, "DT", "DD"):
                add("T")
                i += 2
            else:
                add("T")
                i += 1
        elif c == "F":
            add("F")
            i += 2 if s[i + 1] == "F" else 1
        elif c == "G":
            if s[i + 1] == "H":
                if i > 0 and not vowel(i - 1):
                    add("K")
                    i += 2
                elif i == 0:
                    add("J") if s[i + 2] == "I" else add("K")
                    i += 2
                elif (i > 1 and at(i - 2, "B", "H", "D")) or (i > 2 and at(i - 3, "B", "H", "D")) or (i > 3 and at(i - 4, "B", "H")):
                    i += 2
                else:
                    if i > 2 and s[i - 1] == "U" and at(i - 3, "C", "G", "L", "R", "T"):
                        add("F")
                    elif i > 0 and s[i - 1] != "I":
                        add("K")
                    i += 2
            elif s[i + 1] == "N":
                if i == 1 and vowel(0) and not slavo:
                    add("KN", "N")
                elif not at(i + 2, "EY") and s[i + 1] != "Y" and not slavo:
                    add("N", "KN")
                else:
                    add("KN")
                i += 2
            elif at(i + 1, "LI") and not slavo:
                add("KL", "L")
                i += 2
            elif i == 0 and (s[i + 1] == "Y" or at(i + 1, "ES", "EP", "EB", "EL", "EY", "IB", "IL", "IN", "IE", "EI", "ER")):
                add("K", "J")
                i += 2
            elif (at(i + 1, "ER") or s[i + 1] == "Y") and not at(0, "DANGER", "RANGER", "MANGER") and not at(i - 1, "E", "I") and not at(i - 1, "RGY", "OGY"):
                add("K", "J")
                i += 2
            elif at(i + 1, "E", "I", "Y") or at(i - 1, "AGGI", "OGGI"):
                if germanic() or at(i + 1, "ET"):
                    add("K")
                elif at(i + 1, "IER "):
                    add("J")
                else:
                    add("J", "K")
                i += 2
            else:
                add("K")
                i += 2 if s[i + 1] == "G" else 1
        elif c == "H":
            if (i == 0 or vowel(i - 1)) and vowel(i + 1):
                add("H")
                i += 2
            else:
                i += 1
        elif c == "J":
            if at(i, "JOSE") or at(0, "SAN "):
                if (i == 0 and s[i + 4] == " ") or at(0, "SAN "):
                    add("H")
                else:
                    add("J", "H")
                i += 1
            else:
                if i == 0 and not at(i, "JOSE"):
                    add("J", "A")
                elif vowel(i - 1) and not slavo and s[i + 1] in "AO":
                    add("J", "H")
                elif i == n - 1:
                    add("J", "")
                elif not at(i + 1, "L", "T", "K", "S", "N", "M", "B", "Z") and not at(i - 1, "S", "K", "L"):
                    add("J")
                i += 2 if s[i + 1] == "J" else 1
        elif c == "K":
            add("K")
            i += 2 if s[i + 1] == "K" else 1
        elif c == "L":
            if s[i + 1] == "L":
                if (i == n - 3 and at(i - 1, "ILLO", "ILLA", "ALLE")) or (
                        (at(n - 2, "AS", "OS") or at(n - 1, "A", "O")) and at(i - 1, "ALLE")):
                    add("L", "")
                else:
                    add("L")
                i += 2
            else:
                add("L")
                i += 1
        elif c == "M":
            add("M")
            i += 2 if (at(i - 1, "UMB") and (i + 1 == n - 1 or at(i + 2, "ER"))) or s[i + 1] == "M" else 1
        elif c == "N":
            add("N")
            i += 2 if s[i + 1] == "N" else 1
        elif c == "P":
            if s[i + 1] == "H":
                add("F")
                i += 2
            else:
                add("P")
                i += 2 if s[i + 1] in "PB" else 1
        elif c == "Q":
            add("K")
            i += 2 if s[i + 1] == "Q" else 1
        elif c == "R":
            if i == n - 1 and not slavo and at(i - 2, "IE") and not at(i - 4, "ME", "MA"):
                add("", "R")
            else:
                add("R")
            i += 2 if s[i + 1] == "R" else 1
        elif c == "S":
            if at(i - 1, "ISL", "YSL"):
                i += 1
            elif i == 0 and at(i, "SUGAR"):
                add("X", "S")
                i += 1
            elif at(i, "SH"):
                add("S") if at(i + 1, "HEIM", "HOEK", "HOLM", "HOLZ") else add("X")
                i += 2
            elif at(i, "SIO", "SIA") or at(i, "SIAN"):
                add("S") if slavo else add("S", "X")
                i += 3
            elif (i == 0 and at(i + 1, "M", "N", "L", "W")) or at(i + 1, "Z"):
                add("S", "X")
                i += 2 if at(i + 1, "Z") else 1
            elif at(i, "SC"):
                if s[i + 2] == "H":
                    if at(i + 3, "OO", "ER", "EN", "UY", "ED", "EM"):
                        add("SK") if at(i + 3, "ER", "EN") else add("SK")
                    elif i == 0 and not vowel(3) and s[3] != "W":
                        add("X", "S")
                    else:
                        add("X")
                elif at(i + 2, "I", "E", "Y"):
                    add("S")
                else:
                    add("SK")
                i += 3
            else:
                if i == n - 1 and at(i - 2, "AI", "OI"):
                    add("", "S")
                else:
                    add("S")
                i += 2 if s[i + 1] in "SZ" else 1
        elif c == "T":
            if at(i, "TION") or at(i, "TIA", "TCH"):
                add("X")
                i += 3
            elif at(i, "TH", "TTH"):
                if at(i + 2, "OM", "AM") or germanic():
                    add("T")
                else:
                    add("0", "T")
                i += 2
            else:
                add("T")
                i += 2 if s[i + 1] in "TD" else 1
        elif c == "V":
            add("F")
            i += 2 if s[i + 1] == "V" else 1
        elif c == "W":
            if at(i, "WR"):
                add("R")
                i += 2
            else:
                if i == 0 and (vowel(i + 1) or at(i, "WH")):
                    add("A", "F") if vowel(i + 1) else add("A")
                if (i == n - 1 and vowel(i - 1)) or at(i - 1, "EWSKI", "EWSKY", "OWSKI", "OWSKY") or at(0, "SCH"):
                    add("", "F")
                    i += 1
                elif at(i, "WICZ", "WITZ"):
                    add("TS", "FX")
                    i += 4
                else:
                    i += 1
        elif c == "X":
            if not (i == n - 1 and (at(i - 3, "IAU", "EAU") or at(i - 2, "AU", "OU"))):
                add("KS")
            i += 2 if s[i + 1] in "CX" else 1
        elif c == "Z":
            if s[i + 1] == "H":
                add("J")
                i += 2
            else:
                if at(i + 1, "ZO", "ZI", "ZA") or (slavo and i > 0 and s[i - 1] != "T"):
                    add("S", "TS")
                else:
                    add("S")
                i += 2 if s[i + 1] == "Z" else 1
        else:
            i += 1
    p, q = "".join(pri)[:maxlen], "".join(sec)[:maxlen]
    return p, (q if q != p else "")
