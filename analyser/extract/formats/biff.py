"""Excel BIFF5/BIFF8 formula decoding (xlrd only gives cached values).

Walks the Workbook/Book stream records, decodes every FORMULA record's parsed expression (RPN tokens, [MS-XLS]
2.5.198) back to formula text, including shared (SHRFMLA) and array (ARRAY) formulas, 3-D references via
EXTERNSHEET, defined names and the common built-in function table. Unknown tokens never raise: the cell is then
reported as "(formula)" so the viewer can still mark it as a formula cell.
"""
from __future__ import annotations

import struct
from typing import Optional

FUNCS = {
    0: ("COUNT", -1), 1: ("IF", -1), 2: ("ISNA", 1), 3: ("ISERROR", 1), 4: ("SUM", -1), 5: ("AVERAGE", -1),
    6: ("MIN", -1), 7: ("MAX", -1), 8: ("ROW", -1), 9: ("COLUMN", -1), 10: ("NA", 0), 11: ("NPV", -1),
    12: ("STDEV", -1), 13: ("DOLLAR", -1), 14: ("FIXED", -1), 15: ("SIN", 1), 16: ("COS", 1), 17: ("TAN", 1),
    18: ("ATAN", 1), 19: ("PI", 0), 20: ("SQRT", 1), 21: ("EXP", 1), 22: ("LN", 1), 23: ("LOG10", 1),
    24: ("ABS", 1), 25: ("INT", 1), 26: ("SIGN", 1), 27: ("ROUND", 2), 28: ("LOOKUP", -1), 29: ("INDEX", -1),
    30: ("REPT", 2), 31: ("MID", 3), 32: ("LEN", 1), 33: ("VALUE", 1), 34: ("TRUE", 0), 35: ("FALSE", 0),
    36: ("AND", -1), 37: ("OR", -1), 38: ("NOT", 1), 39: ("MOD", 2), 40: ("DCOUNT", 3), 41: ("DSUM", 3),
    42: ("DAVERAGE", 3), 43: ("DMIN", 3), 44: ("DMAX", 3), 45: ("DSTDEV", 3), 46: ("VAR", -1), 47: ("DVAR", 3),
    48: ("TEXT", 2), 49: ("LINEST", -1), 50: ("TREND", -1), 51: ("LOGEST", -1), 52: ("GROWTH", -1),
    56: ("PV", -1), 57: ("FV", -1), 58: ("NPER", -1), 59: ("PMT", -1), 60: ("RATE", -1), 61: ("MIRR", 3),
    62: ("IRR", -1), 63: ("RAND", 0), 64: ("MATCH", -1), 65: ("DATE", 3), 66: ("TIME", 3), 67: ("DAY", 1),
    68: ("MONTH", 1), 69: ("YEAR", 1), 70: ("WEEKDAY", -1), 71: ("HOUR", 1), 72: ("MINUTE", 1), 73: ("SECOND", 1),
    74: ("NOW", 0), 75: ("AREAS", 1), 76: ("ROWS", 1), 77: ("COLUMNS", 1), 78: ("OFFSET", -1), 82: ("SEARCH", -1),
    83: ("TRANSPOSE", 1), 86: ("TYPE", 1), 97: ("ATAN2", 2), 98: ("ASIN", 1), 99: ("ACOS", 1),
    100: ("CHOOSE", -1), 101: ("HLOOKUP", -1), 102: ("VLOOKUP", -1), 105: ("ISREF", 1), 109: ("LOG", -1),
    111: ("CHAR", 1), 112: ("LOWER", 1), 113: ("UPPER", 1), 114: ("PROPER", 1), 115: ("LEFT", -1),
    116: ("RIGHT", -1), 117: ("EXACT", 2), 118: ("TRIM", 1), 119: ("REPLACE", 4), 120: ("SUBSTITUTE", -1),
    121: ("CODE", 1), 124: ("FIND", -1), 125: ("CELL", -1), 126: ("ISERR", 1), 127: ("ISTEXT", 1),
    128: ("ISNUMBER", 1), 129: ("ISBLANK", 1), 130: ("T", 1), 131: ("N", 1), 140: ("DATEVALUE", 1),
    141: ("TIMEVALUE", 1), 142: ("SLN", 3), 143: ("SYD", 4), 144: ("DDB", -1), 148: ("INDIRECT", -1),
    162: ("CLEAN", 1), 163: ("MDETERM", 1), 164: ("MINVERSE", 1), 165: ("MMULT", 2), 167: ("IPMT", -1),
    168: ("PPMT", -1), 169: ("COUNTA", -1), 183: ("PRODUCT", -1), 184: ("FACT", 1), 189: ("DPRODUCT", 3),
    190: ("ISNONTEXT", 1), 193: ("STDEVP", -1), 194: ("VARP", -1), 195: ("DSTDEVP", 3), 196: ("DVARP", 3),
    197: ("TRUNC", -1), 198: ("ISLOGICAL", 1), 199: ("DCOUNTA", 3), 204: ("USDOLLAR", -1), 205: ("FINDB", -1),
    206: ("SEARCHB", -1), 207: ("REPLACEB", 4), 208: ("LEFTB", -1), 209: ("RIGHTB", -1), 210: ("MIDB", 3),
    211: ("LENB", 1), 212: ("ROUNDUP", 2), 213: ("ROUNDDOWN", 2), 214: ("ASC", 1), 215: ("DBCS", 1),
    216: ("RANK", -1), 219: ("ADDRESS", -1), 220: ("DAYS360", -1), 221: ("TODAY", 0), 222: ("VDB", -1),
    227: ("MEDIAN", -1), 228: ("SUMPRODUCT", -1), 229: ("SINH", 1), 230: ("COSH", 1), 231: ("TANH", 1),
    232: ("ASINH", 1), 233: ("ACOSH", 1), 234: ("ATANH", 1), 235: ("DGET", 3), 244: ("INFO", 1), 247: ("DB", -1),
    252: ("FREQUENCY", 2), 261: ("ERROR.TYPE", 1), 269: ("AVEDEV", -1), 270: ("BETADIST", -1),
    271: ("GAMMALN", 1), 272: ("BETAINV", -1), 273: ("BINOMDIST", 4), 274: ("CHIDIST", 2), 275: ("CHIINV", 2),
    276: ("COMBIN", 2), 277: ("CONFIDENCE", 3), 278: ("CRITBINOM", 3), 279: ("EVEN", 1), 280: ("EXPONDIST", 3),
    281: ("FDIST", 3), 282: ("FINV", 3), 283: ("FISHER", 1), 284: ("FISHERINV", 1), 285: ("FLOOR", 2),
    286: ("GAMMADIST", 4), 287: ("GAMMAINV", 3), 288: ("CEILING", 2), 289: ("HYPGEOMDIST", 4),
    290: ("LOGNORMDIST", 3), 291: ("LOGINV", 3), 292: ("NEGBINOMDIST", 3), 293: ("NORMDIST", 4),
    294: ("NORMSDIST", 1), 295: ("NORMINV", 3), 296: ("NORMSINV", 1), 297: ("STANDARDIZE", 3), 298: ("ODD", 1),
    299: ("PERMUT", 2), 300: ("POISSON", 3), 301: ("TDIST", 3), 302: ("WEIBULL", 4), 303: ("SUMXMY2", 2),
    304: ("SUMX2MY2", 2), 305: ("SUMX2PY2", 2), 306: ("CHITEST", 2), 307: ("CORREL", 2), 308: ("COVAR", 2),
    309: ("FORECAST", 3), 310: ("FTEST", 2), 311: ("INTERCEPT", 2), 312: ("PEARSON", 2), 313: ("RSQ", 2),
    314: ("STEYX", 2), 315: ("SLOPE", 2), 316: ("TTEST", 4), 317: ("PROB", -1), 318: ("DEVSQ", -1),
    319: ("GEOMEAN", -1), 320: ("HARMEAN", -1), 321: ("SUMSQ", -1), 322: ("KURT", -1), 323: ("SKEW", -1),
    324: ("ZTEST", -1), 325: ("LARGE", 2), 326: ("SMALL", 2), 327: ("QUARTILE", 2), 328: ("PERCENTILE", 2),
    329: ("PERCENTRANK", -1), 330: ("MODE", -1), 331: ("TRIMMEAN", 2), 332: ("TINV", 2), 336: ("CONCATENATE", -1),
    337: ("POWER", 2), 342: ("RADIANS", 1), 343: ("DEGREES", 1), 344: ("SUBTOTAL", -1), 345: ("SUMIF", -1),
    346: ("COUNTIF", 2), 347: ("COUNTBLANK", 1), 350: ("ISPMT", 4), 351: ("DATEDIF", 3), 352: ("DATESTRING", 1),
    353: ("NUMBERSTRING", 2), 354: ("ROMAN", -1), 358: ("GETPIVOTDATA", -1), 359: ("HYPERLINK", -1),
    360: ("PHONETIC", 1), 361: ("AVERAGEA", -1), 362: ("MAXA", -1), 363: ("MINA", -1), 364: ("STDEVPA", -1),
    365: ("VARPA", -1), 366: ("STDEVA", -1), 367: ("VARA", -1), 255: ("", -1),
}
BINOP = {0x03: "+", 0x04: "-", 0x05: "*", 0x06: "/", 0x07: "^", 0x08: "&", 0x09: "<", 0x0A: "<=", 0x0B: "=",
         0x0C: ">=", 0x0D: ">", 0x0E: "<>", 0x0F: " ", 0x10: ",", 0x11: ":"}
ERRORS = {0x00: "#NULL!", 0x07: "#DIV/0!", 0x0F: "#VALUE!", 0x17: "#REF!", 0x1D: "#NAME?", 0x24: "#NUM!",
          0x2A: "#N/A"}
BUILTIN_NAMES = ["Consolidate_Area", "Auto_Open", "Auto_Close", "Extract", "Database", "Criteria", "Print_Area",
                 "Print_Titles", "Recorder", "Data_Form", "Auto_Activate", "Auto_Deactivate", "Sheet_Title",
                 "_FilterDatabase"]


class Unsupported(Exception):
    pass


def col_name(c: int) -> str:
    s = ""
    c += 1
    while c > 0:
        c, r = divmod(c - 1, 26)
        s = chr(65 + r) + s
    return s


def _cell(row: int, col: int, row_rel: bool, col_rel: bool) -> str:
    return f"{'' if col_rel else '$'}{col_name(col)}{'' if row_rel else '$'}{row + 1}"


def _quote_sheet(n: str) -> str:
    return f"'{n}'" if any(ch in n for ch in " -+()&,;'!") or n[:1].isdigit() else n


class Workbook:
    def __init__(self, stream: bytes):
        self.s = stream
        self.biff = 8
        self.sheets: list[tuple[str, int]] = []     # (name, bof offset)
        self.xti: list[tuple[int, int, int]] = []
        self.names: list[str] = []
        self._globals()

    def records(self, pos: int):
        s, n = self.s, len(self.s)
        while pos + 4 <= n:
            rt, ln = struct.unpack_from("<HH", s, pos)
            body = s[pos + 4:pos + 4 + ln]
            yield pos, rt, body
            pos += 4 + ln
            if rt == 0x000A:   # EOF
                return

    def _str16(self, b: bytes, o: int, cch: int) -> tuple[str, int]:
        if self.biff < 8:
            return b[o:o + cch].decode("cp1252", "replace"), o + cch
        flags = b[o]
        o += 1
        rich = flags & 0x08
        ext = flags & 0x04
        runs = extlen = 0
        if rich:
            runs = struct.unpack_from("<H", b, o)[0]
            o += 2
        if ext:
            extlen = struct.unpack_from("<I", b, o)[0]
            o += 4
        if flags & 1:
            t = b[o:o + 2 * cch].decode("utf-16-le", "replace")
            o += 2 * cch
        else:
            t = b[o:o + cch].decode("latin-1", "replace")
            o += cch
        return t, o + runs * 4 + extlen

    def _globals(self):
        for pos, rt, b in self.records(0):
            if rt in (0x0809, 0x0009, 0x0209, 0x0409) and pos == 0 and len(b) >= 2:
                ver = struct.unpack_from("<H", b, 0)[0]
                self.biff = 8 if ver == 0x0600 else 5
            elif rt == 0x0085 and len(b) >= 8:      # BOUNDSHEET
                off = struct.unpack_from("<I", b, 0)[0]
                cch = b[6]
                name, _ = self._str16(b, 7, cch) if self.biff >= 8 else (b[7:7 + cch].decode("cp1252", "replace"), 0)
                if b[5] == 0:   # worksheet (dialog/macro/chart sheets also listed; keep order index anyway)
                    pass
                self.sheets.append((name, off))
            elif rt == 0x0017 and self.biff >= 8 and len(b) >= 2:   # EXTERNSHEET
                n = struct.unpack_from("<H", b, 0)[0]
                for i in range(n):
                    if 2 + i * 6 + 6 <= len(b):
                        self.xti.append(struct.unpack_from("<HHH", b, 2 + i * 6))
            elif rt == 0x0018 and len(b) >= 14:     # NAME
                try:
                    grbit = struct.unpack_from("<H", b, 0)[0]
                    cch = b[3]
                    if self.biff >= 8:
                        name, _ = self._str16(b, 14, cch)
                    else:
                        name = b[14:14 + cch].decode("cp1252", "replace")
                    if grbit & 0x20 and name:
                        code = ord(name[0])
                        name = BUILTIN_NAMES[code] if code < len(BUILTIN_NAMES) else name
                    self.names.append(name)
                except (IndexError, struct.error):
                    self.names.append(f"NAME{len(self.names) + 1}")

    def sheet_name_for_xti(self, ixti: int) -> str:
        if 0 <= ixti < len(self.xti):
            _sup, a, z = self.xti[ixti]
            if a == 0xFFFE:
                return "#REF"
            if 0 <= a < len(self.sheets):
                n = _quote_sheet(self.sheets[a][0])
                if z != a and 0 <= z < len(self.sheets):
                    n = f"{n}:{_quote_sheet(self.sheets[z][0])}"
                return n
        return f"[{ixti}]"

    def _rel(self, is_n: bool, rw: int, c: int, rrel: bool, crel: bool, base_row: int, base_col: int):
        if not is_n:
            return rw, c
        if rrel:
            off = rw - 0x10000 if (self.biff >= 8 and rw & 0x8000) else (rw - 0x4000 if rw & 0x2000 and
                                                                       self.biff < 8 else rw)
            rw = base_row + off
        if crel:
            off = c & 0xFF
            c = base_col + (off - 0x100 if off & 0x80 else off)
        return max(0, rw), max(0, c)

    # -------------------------------------------------------------- RPN -> text
    def decode(self, rgce: bytes, base_row: int = 0, base_col: int = 0) -> str:
        st: list[str] = []
        i, n = 0, len(rgce)
        b8 = self.biff >= 8
        while i < n:
            ptg = rgce[i]
            i += 1
            if ptg in BINOP:
                if len(st) < 2:
                    raise Unsupported("stack")
                b, a = st.pop(), st.pop()
                op = BINOP[ptg]
                st.append(f"{a}{op}{b}" if op not in (" ",) else f"{a} {b}")
            elif ptg == 0x12:
                st.append("+" + st.pop())
            elif ptg == 0x13:
                st.append("-" + st.pop())
            elif ptg == 0x14:
                st.append(st.pop() + "%")
            elif ptg == 0x15:
                st.append(f"({st.pop()})")
            elif ptg == 0x16:
                st.append("")
            elif ptg == 0x17:
                cch = rgce[i]
                if b8:
                    hi = rgce[i + 1] & 1
                    raw = rgce[i + 2:i + 2 + cch * (2 if hi else 1)]
                    s = raw.decode("utf-16-le" if hi else "latin-1", "replace")
                    i += 2 + cch * (2 if hi else 1)
                else:
                    s = rgce[i + 1:i + 1 + cch].decode("cp1252", "replace")
                    i += 1 + cch
                st.append('"' + s.replace('"', '""') + '"')
            elif ptg == 0x19:
                grbit = rgce[i]
                if grbit & 0x04:      # tAttrChoose: skip jump table
                    w = struct.unpack_from("<H", rgce, i + 1)[0]
                    i += 3 + (w + 1) * 2
                    continue
                if grbit & 0x10:      # tAttrSum
                    st.append(f"SUM({st.pop()})")
                i += 3 if b8 else 3
            elif ptg == 0x1C:
                st.append(ERRORS.get(rgce[i], "#ERR"))
                i += 1
            elif ptg == 0x1D:
                st.append("TRUE" if rgce[i] else "FALSE")
                i += 1
            elif ptg == 0x1E:
                st.append(str(struct.unpack_from("<H", rgce, i)[0]))
                i += 2
            elif ptg == 0x1F:
                v = struct.unpack_from("<d", rgce, i)[0]
                st.append(str(int(v)) if v.is_integer() and abs(v) < 1e15 else repr(v))
                i += 8
            elif ptg == 0x01:
                raise Unsupported("ptgExp")
            elif 0x20 <= ptg <= 0x7F:
                base = (ptg & 0x1F) | 0x20
                if base == 0x20:              # ptgArray: values live after the expression
                    st.append("{...}")
                    i += 7 if b8 else 7
                elif base == 0x21:            # ptgFunc
                    idx = struct.unpack_from("<H", rgce, i)[0] if b8 else struct.unpack_from("<H", rgce, i)[0]
                    i += 2
                    name, argc = FUNCS.get(idx, (f"FUNC{idx}", -1))
                    if argc < 0:
                        raise Unsupported(f"fixed-arity unknown for {idx}")
                    args = [st.pop() for _ in range(argc)][::-1] if argc else []
                    st.append(f"{name}({','.join(args)})")
                elif base == 0x22:            # ptgFuncVar
                    argc = rgce[i] & 0x7F
                    idx = struct.unpack_from("<H", rgce, i + 1)[0] & 0x7FFF
                    i += 3
                    if len(st) < argc:
                        raise Unsupported("stack")
                    args = [st.pop() for _ in range(argc)][::-1] if argc else []
                    name = FUNCS.get(idx, (f"FUNC{idx}", -1))[0]
                    if idx == 255 and args:
                        name, args = args[0], args[1:]
                    st.append(f"{name}({','.join(args)})")
                elif base == 0x23:            # ptgName
                    k = struct.unpack_from("<H", rgce, i)[0]
                    i += 4 if b8 else 14
                    st.append(self.names[k - 1] if 0 < k <= len(self.names) else f"NAME{k}")
                elif base in (0x24, 0x2C):    # ptgRef / ptgRefN
                    if b8:
                        rw, cl = struct.unpack_from("<HH", rgce, i)
                        i += 4
                        rrel, crel, c = bool(cl & 0x8000), bool(cl & 0x4000), cl & 0x3FFF
                    else:
                        rw, c = struct.unpack_from("<HB", rgce, i)
                        i += 3
                        rrel, crel, rw = bool(rw & 0x8000), bool(rw & 0x4000), rw & 0x3FFF
                    rw, c = self._rel(base == 0x2C, rw, c, rrel, crel, base_row, base_col)
                    st.append(_cell(rw, c, rrel, crel))
                elif base in (0x25, 0x2D):    # ptgArea / ptgAreaN
                    if b8:
                        r1, r2, c1, c2 = struct.unpack_from("<HHHH", rgce, i)
                        i += 8
                        f1, f2 = (bool(c1 & 0x8000), bool(c1 & 0x4000)), (bool(c2 & 0x8000), bool(c2 & 0x4000))
                        c1, c2 = c1 & 0x3FFF, c2 & 0x3FFF
                    else:
                        r1, r2, c1, c2 = struct.unpack_from("<HHBB", rgce, i)
                        i += 6
                        f1, f2 = (bool(r1 & 0x8000), bool(r1 & 0x4000)), (bool(r2 & 0x8000), bool(r2 & 0x4000))
                        r1, r2 = r1 & 0x3FFF, r2 & 0x3FFF
                    r1, c1 = self._rel(base == 0x2D, r1, c1, f1[0], f1[1], base_row, base_col)
                    r2, c2 = self._rel(base == 0x2D, r2, c2, f2[0], f2[1], base_row, base_col)
                    st.append(f"{_cell(r1, c1, *f1)}:{_cell(r2, c2, *f2)}")
                elif base in (0x26, 0x27, 0x28):  # ptgMemArea/MemErr/MemNoMem: subexpression follows
                    i += 6 if b8 else 6
                elif base == 0x29:
                    i += 2
                elif base == 0x2A:
                    i += 4 if b8 else 3
                    st.append("#REF!")
                elif base == 0x2B:
                    i += 8 if b8 else 6
                    st.append("#REF!")
                elif base == 0x39 and b8:     # ptgNameX
                    ixti, k = struct.unpack_from("<HH", rgce, i)
                    i += 6
                    st.append(self.names[k - 1] if 0 < k <= len(self.names) else f"NAMEX{k}")
                elif base == 0x3A and b8:     # ptgRef3d
                    ixti, rw, cl = struct.unpack_from("<HHH", rgce, i)
                    i += 6
                    st.append(self.sheet_name_for_xti(ixti) + "!" +
                              _cell(rw, cl & 0x3FFF, bool(cl & 0x8000), bool(cl & 0x4000)))
                elif base == 0x3B and b8:     # ptgArea3d
                    ixti, r1, r2, c1, c2 = struct.unpack_from("<HHHHH", rgce, i)
                    i += 10
                    st.append(self.sheet_name_for_xti(ixti) + "!" +
                              _cell(r1, c1 & 0x3FFF, bool(c1 & 0x8000), bool(c1 & 0x4000)) + ":" +
                              _cell(r2, c2 & 0x3FFF, bool(c2 & 0x8000), bool(c2 & 0x4000)))
                elif base in (0x3C, 0x3D) and b8:
                    i += 6 if base == 0x3C else 10
                    st.append("#REF!")
                else:
                    raise Unsupported(f"ptg {ptg:#x}")
            else:
                raise Unsupported(f"ptg {ptg:#x}")
        if len(st) != 1:
            raise Unsupported("stack")
        return "=" + st[0]

    # -------------------------------------------------------------- formulas per sheet
    def formulas(self, max_cells: int = 500_000) -> dict[int, dict[tuple[int, int], str]]:
        out: dict[int, dict[tuple[int, int], str]] = {}
        total = 0
        for si, (_name, off) in enumerate(self.sheets):
            cells: dict[tuple[int, int], str] = {}
            pending: list[tuple[int, int, bytes]] = []    # (row, col, rgce)  (ptgExp cells)
            shared: list[tuple[int, int, int, int, bytes]] = []
            arrays: list[tuple[int, int, int, int, bytes]] = []
            last_formula: Optional[tuple[int, int]] = None
            for _pos, rt, b in self.records(off):
                if rt == 0x0006 and len(b) >= 22:             # FORMULA (BIFF5/8)
                    row, col = struct.unpack_from("<HH", b, 0)
                    cce = struct.unpack_from("<H", b, 20)[0]
                    rgce = b[22:22 + cce]
                    last_formula = (row, col)
                    if rgce[:1] == b"\x01":
                        pending.append((row, col, rgce))
                        continue
                    try:
                        cells[(row, col)] = self.decode(rgce, row, col)
                    except (Unsupported, IndexError, struct.error):
                        cells[(row, col)] = "(formula)"
                    total += 1
                elif rt == 0x04BC and len(b) >= 10:           # SHRFMLA
                    r1, r2, c1, c2 = struct.unpack_from("<HHBB", b, 0)
                    cce = struct.unpack_from("<H", b, 8)[0]
                    shared.append((r1, r2, c1, c2, b[10:10 + cce]))
                elif rt == 0x0221 and len(b) >= 14:           # ARRAY
                    r1, r2, c1, c2 = struct.unpack_from("<HHBB", b, 0)
                    cce = struct.unpack_from("<H", b, 12)[0]
                    arrays.append((r1, r2, c1, c2, b[14:14 + cce]))
                if total > max_cells:
                    break
            for row, col, _rgce in pending:
                f = "(shared formula)"
                for r1, r2, c1, c2, rg in arrays:
                    if r1 <= row <= r2 and c1 <= col <= c2:
                        try:
                            f = "{" + self.decode(rg, r1, c1) + "}"
                        except (Unsupported, IndexError, struct.error):
                            f = "{(array formula)}"
                        break
                else:
                    for r1, r2, c1, c2, rg in shared:
                        if r1 <= row <= r2 and c1 <= col <= c2:
                            try:
                                f = self.decode(rg, row, col)
                            except (Unsupported, IndexError, struct.error):
                                pass
                            break
                cells[(row, col)] = f
            if cells:
                out[si] = cells
        return out


def workbook_formulas(ole) -> tuple[dict, list[str], int]:
    """{sheet_index: {(row, col): '=...'}}, sheet names, biff version"""
    name = "Workbook" if ole.exists("Workbook") else "Book"
    wb = Workbook(ole.openstream(name).read())
    return wb.formulas(), [n for n, _ in wb.sheets], wb.biff
