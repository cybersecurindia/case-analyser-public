"""Regenerate the DFTT dataset definitions (validation/reference/datasets/dftt-*.yaml) from the answer-key pages.

The expected values are parsed from the HTML tables of https://dftt.sourceforge.net/testN/index.html, not retyped.
Usage (pages are not committed - fetch them first):
    for i in 1 2 3 4 5 6 7 8 9 10 11 12; do mkdir -p pages/test$i; curl -s -o pages/test$i/index.html \
        https://dftt.sourceforge.net/test$i/index.html; done
    python validation/reference/gen_dftt.py pages validation/reference/datasets
Compare the page SHA-256 values written into the YAML with the previous ones; if a page changed, review the diff.
Image / zip SHA-256 values in IMG and SHA below were computed on 2026-12-18 from downloads whose MD5 equalled the
published MD5.
"""
import sys, os, re, hashlib, html.parser
D = sys.argv[1]; OUT = sys.argv[2]
RET = "2026-12-18"

class P(html.parser.HTMLParser):
    def __init__(s): super().__init__(); s.rows=[]; s.cell=None; s.row=None
    def handle_starttag(s,t,a):
        if t=='tr': s.row=[]
        if t in('td','th'): s.cell=''
    def handle_endtag(s,t):
        if t in('td','th') and s.cell is not None and s.row is not None: s.row.append(re.sub(r'\s+',' ',s.cell).strip()); s.cell=None
        if t=='tr' and s.row is not None: s.rows.append(s.row); s.row=None
    def handle_data(s,d):
        if s.cell is not None: s.cell+=d
def rows(n):
    p=P(); p.feed(open(f"{D}/test{n}/index.html",encoding='latin-1').read()); return p.rows
def page_sha(n): return hashlib.sha256(open(f"{D}/test{n}/index.html",'rb').read()).hexdigest()
def q(s): return "'" + str(s).replace("'", "''") + "'"

IMG = {  # observed 2026-12-18; MD5 of every image equalled the value published on its page
 1: ("1-extend-part.zip","771cc763798ed23d85f6362de4adff503bf83c33c56c5ac8dea689a3996c8ce3"),
 2: ("2-kwsrch-fat.zip","393fe92862994ad3ac7394a00e887fa42a4a9e8d137da986b9535663493925dd"),
 3: ("3-kwsrch-ntfs.zip","47dae2f11f01cf52619146ab28062894d5c1e294dcc3eee77431a06607522440"),
 4: ("4-kwsrch-ext3.zip","c9e21c1e9dd1f50a19743112f38e0d346cdc456e21fe389c3fb931752fe20fb5"),
 5: ("5-fat-daylight.zip","87be74e9e40cc79c4bf5bdf6216dbb38c7a546ff15f118ca3f93996373e80c03"),
 6: ("6-undel-fat.zip","75886edee473a9e4a6e9bc2386ec9ba3f3fa926b9b29d57ff78204e3d33709e5"),
 7: ("7-undel-ntfs.zip","be2a85eb4e4e210d0c974254483d5ecacd4ea23f1e19f2110249ba306f72b5b7"),
 8: ("8-jpeg-search.zip","fdc681ae976291e47fdd3db3b7958493cbcc8879e867a0fc372e7190de153bdb"),
 9: ("9-fat-label.zip","9d0c9073028506f06d7cadc2d38a933327436a06a92b2ef48a54915b2304aad3"),
 10: ("10b-ntfs-autodetect.zip","dfdad02b3d7e2e51e75ce42e612814816b1b47e184e5983f18e8856412bf650b"),
 11: ("11-carve-fat.zip","0c5e850a29f5811a4861a8d75404f7c45ab1b4526981414c7f86d223d5a71b67"),
 12: ("12-carve-ext2.zip","826c24466f2d7f949e2be5cfa6943c9e056faeb60a65fef2356516b06254481e"),
}
SHA = {  # sha256 / sha1 computed 2026-12-18 from images whose MD5 matched the published MD5
 "ext-part-test-2.dd": ("b075ed83211765dd14f24390389b77b20ef688d70aaf69385e026b5513bdd8d2", 159989760),
 "10-ntfs-disk.dd": ("4d2edfe4a8ee0079720a4b9e258ecf59ffa17783465a5a013101614b4ac64049", 98705408),
 "10-ntfs-part1.dd": ("d6739c45d652c0eb67e59536e7b9c02b25ca99aaabf500fe9c374bb7f2ae8bc3", 49319424),
 "10-ntfs-part2.dd": ("529c607152f8ca25a6f2645e6894a80b303b4f2b352b89bdfef0fde549e3c6e2", 49351680),
 "10-ntfs-part3.dd": ("8e6c7b7709d52e6a41080002c0589ac3204f0e77d834f75b58d8f249d391d7bb", 82252800),
 "11-carve-fat.dd": ("83585232e908529286f1ff04c43b4d858604875c733183a9e3b44a07ff818d26", 64979456),
 "12-carve-ext2.dd": ("ffeb78b6cf8eed64c241212fb5cd1f3d226dcd58e16b67192f465e4a3ec46342", 129356800),
 "fat-img-kw.dd": ("b173fd82a052e2637cfeb89cf21a603817f072799a63decffbfc948fc19a06e6", 15728640),
 "ntfs-img-kw-1.dd": ("cad097e8fcf4538a928c980a01bc64dcf36ca062432b0f6d5c3962e3bc0c4060", 8224768),
 "ext3-img-kw-1.dd": ("2065c9b3fa3f1f59fd5ee2ec0ad83a987d988e9ae898497a0b48e4986010f686", 5242880),
 "daylight.dd": ("a81dc8aeefb28b75e0625c1c8b54db9f46ec1c6c28e16595539d1cb00bbd45b5", 1474560),
 "6-fat-undel.dd": ("e6f1f3bc53d426ae6f81b2d7b75598bc95f7447853e38b8f9ca1d1b65f7b3512", 6160384),
 "7-ntfs-undel.dd": ("4138cc42148e3381e3c66eb50090f4a30416ae8c20247c2b9bad27cf8c764d88", 6160384),
 "8-jpeg-search.dd": ("9c43d6a2dd5132cf6afc29e5c644cde0cb747c64998a68e73f2efb787887b126", 10289152),
 "9-fat-label.dd": ("ca312b0582c78e1b379eca318aa7a9d7fc4a809bfcfd25be093f5298e72a81ab", 10321920),
}
PUB_MD5 = {  # as printed in each page's Download section
 "fat-img-kw.dd": "bac12239bd466fa6c86ceb0b0426da0a", "ntfs-img-kw-1.dd": "389e42124eb23c5053ff6596976d6710",
 "ext3-img-kw-1.dd": "30e7f792cc853e34e17335b243605d3a", "daylight.dd": "9fb582f3361ba0bc5a3b0f7c17a082cb",
 "6-fat-undel.dd": "4aeb06ecd361777242ab78735d51ace6", "7-ntfs-undel.dd": "e7dbb96759d9cd62b729463ebfe61dab",
 "8-jpeg-search.dd": "9bdb9c76b80e90d155806a1fc7846db5", "9-fat-label.dd": "aa834dca822918de45792f4e115516b9",
 "10-ntfs-disk.dd": "9225ff95b92311a28b2224e9dc324231", "10-ntfs-part1.dd": "6bd741152ccedd50e12623af5eeba803",
 "10-ntfs-part2.dd": "0b768efb1011b047c9831c1e00d1706c", "10-ntfs-part3.dd": "5984253cad72d4950c15a9e679139daf",
 "11-carve-fat.dd": "0069813c892a462f88dc6d376624f7d9", "12-carve-ext2.dd": "6cbd2c5248fa7030d699eb6cde051623",
}
LIC = ("GPL - the dataset page states the image 'is released under the GPL, so anyone can use it' (a copy of the GNU "
       "GPL text, COPYING-GNU.txt, is inside the zip). Test data only: it is downloaded by the user and is NOT "
       "redistributed with or linked into Case Analyser.")

def header(n, did, title, files, desc, extra="", processing=None, limitations=None):
    z, zs = IMG[n]
    L = [f"# Generated from the DFTT answer-key page https://dftt.sourceforge.net/test{n}/index.html (retrieved {RET}).",
         "# Expected values are copied from that page's tables by a parser, not retyped. Do not edit them by hand;",
         "# if the page changes, regenerate and re-review.",
         f"id: {did}", f"title: {q(title)}", "family: DFTT (Digital Forensics Tool Testing images)",
         f"publisher: {q('Brian Carrier' + (' / Nick Mikus' if n in (11,12) else '') + ', Digital Forensics Tool Testing Images (dftt.sourceforge.net)')}",
         f"page: https://dftt.sourceforge.net/test{n}/index.html",
         f"licence: {q(LIC)}", "status: answer-key-transcribed",
         "answer_key:", f"  url: https://dftt.sourceforge.net/test{n}/index.html", f"  retrieved: '{RET}'",
         f"  sha256: {page_sha(n)}   # of the HTML page as retrieved",
         f"description: {q(desc)}"]
    if limitations:
        L.append(f"limitations: {q(limitations)}")
    L += ["downloads:", f"  - url: https://prdownloads.sourceforge.net/dftt/{z}?download",
          f"    file: {z}", f"    sha256: {zs}   # of the zip as downloaded {RET} (not published by the author)",
          "images:"]
    for key, fn in files:
        sha, size = SHA[fn]
        L += [f"  {key}:", f"    file: {fn}", f"    size: {size}"]
        if fn in PUB_MD5:
            L += [f"    published: {{md5: {PUB_MD5[fn]}}}",
                  f"    published_source: 'dataset page, Download section (MD5 of the image)'"]
        L += [f"    sha256: {sha}",
              f"    sha256_source: 'computed {RET} by the Case Analyser team from a download whose MD5 equalled the published MD5'"
              if fn in PUB_MD5 else
              f"    sha256_source: 'computed {RET} by the Case Analyser team (the page publishes no hash for this image)'"]
    L.append("processing: " + (processing or "{image_profile: full_carve}"))
    L.append("checks:")
    return L

def fs_file(L, cid, title, path, md5, size, deleted, src, fat=False, basename=False, wrong=None, note=None, req="deleted file recovery"):
    L += [f"  - id: {cid}", "    type: fs_file", f"    title: {q(title)}", f"    requirement: {req}",
          f"    path: {q(path)}", f"    md5: {md5}", f"    size: {size}", f"    deleted: {'true' if deleted else 'false'}"]
    if fat: L.append("    name_match: fat_deleted")
    if basename: L.append("    path_match: basename")
    if wrong: L.append(f"    known_incorrect: {{{wrong[0]}: {q(wrong[1])}}}")
    if note: L.append(f"    notes: {q(note)}")
    L.append(f"    source: {q(src)}")

def write(name, L):
    open(os.path.join(OUT, name + ".yaml"), "w").write("\n".join(L) + "\n")

# ---------------------------------------------------------------- test 6
r = rows(6)
files = [x for x in r if len(x) == 5 and x[0].isdigit()]
wrong = {x[0]: x[1] for x in r if len(x) == 2 and x[0].startswith("\\") and re.fullmatch(r"[0-9a-f]{32}", x[1])}
L = header(6, "dftt-06-fat-undelete", "DFTT #6 FAT Undelete Test #1", [("main", "6-fat-undel.dd")],
           "6 MB FAT file system with six deleted files and two deleted directories (single-cluster, multi-cluster and fragmented files), created and deleted in Windows XP.",
           limitations="FAT keeps only the first cluster of a deleted file; recovering FRAGMENTED deleted files needs the cluster chain, which FAT erases on deletion. The page publishes the 'incorrect' MD5 a tool produces when it assumes contiguous clusters - a check that yields it is reported with that explanation. The first character of a deleted 8.3 name is lost on FAT; names are matched with any first character.")
for num, name, size, md5, note in files:
    if md5 == "N/A":
        continue
    w = wrong.get(name.rsplit("\\",1)[0] + "\\" + name.rsplit("\\",1)[1]) or wrong.get("\\" + name.rsplit("\\",1)[1])
    fs_file(L, f"F{int(num):02d}", f"Deleted {name} ({note}) recovered with the published MD5", name, md5, size, True,
            f"dataset page, Files table row {num} (name, size, MD5)", fat=True,
            wrong=(w, "the publisher lists this as the MD5 a tool produces when it ignores fragmentation (assumes contiguous clusters)") if w else None)
for num, name, size, md5, note in files:
    if md5 != "N/A": continue
    L += [f"  - id: F{int(num):02d}", "    type: fs_file", f"    title: {q('Deleted directory ' + name + ' listed')}", "    requirement: deleted file recovery",
          f"    path: {q(name)}", "    is_dir: true", "    deleted: true", "    name_match: fat_deleted",
          f"    source: {q(f'dataset page, Files table row {num} ({note})')}"]
write("dftt-06-fat-undelete", L)

# ---------------------------------------------------------------- test 7
r = rows(7)
files = [x for x in r if len(x) == 6 and x[0].isdigit()]
L = header(7, "dftt-07-ntfs-undelete", "DFTT #7 NTFS Undelete (and leap year) Test #1", [("main", "7-ntfs-undel.dd")],
           "6 MB NTFS file system with eight deleted files, two deleted directories and a deleted alternate data stream (resident, single-cluster and fragmented files), created and deleted in Windows XP on 29 Feb 2004.",
           limitations="sing2.dat's parent directory MFT entry was reallocated (published note), so the original folder cannot be resolved: the check accepts the file under any folder (the tool lists it under [Orphaned files]). The leap-year 'bonus' has no published per-file time and is a MANUAL check.")
for num, mft, name, size, md5, note in files:
    if md5 == "N/A":
        L += [f"  - id: F{int(num):02d}", "    type: fs_file", f"    title: {q('Deleted directory ' + name + ' listed (MFT entry ' + mft + ')')}", "    requirement: deleted file recovery",
              f"    path: {q(name)}", "    is_dir: true", "    deleted: true",
              f"    source: {q(f'dataset page, Files table row {num} ({note})')}"]
        continue
    fs_file(L, f"F{int(num):02d}", f"Deleted {name} (MFT entry {mft}; {note}) recovered with the published MD5", name, md5, size, True,
            f"dataset page, Files table row {num} (MFT entry, name, size, MD5)", basename=(num == "11"))
L += ["  - id: M01", "    type: manual", "    title: 'Leap-year dates (bonus)'",
      "    look_at: 'Open the deleted files in the Examiner and check that their dates are shown as 29 Feb 2004 (the page states the image was created on Feb 29, 2004) and are not shifted to 28 Feb / 1 Mar.'",
      "    source: 'dataset page, Bonus section (no per-file times are published)'"]
write("dftt-07-ntfs-undelete", L)

# ---------------------------------------------------------------- test 8
r = rows(8)
L = header(8, "dftt-08-jpeg-search", "DFTT #8 JPEG Search Test #1", [("main", "8-jpeg-search.dd")],
           "NTFS file system with 10 JPEG pictures: wrong extensions, pictures in ZIP / tar.gz / Word files, deleted files and an alternate data stream, plus non-JPEG decoys.",
           limitations="The page says tests 8-12 (embedded pictures) 'may not be included in the expected behavior of an application'. Decoys (rows 3-5) have no published pass criterion: they are informational. Pictures embedded in file11.dat and file12.doc have no published hash of the embedded JPEG: MANUAL.")
prev = None
for x in r:
    if len(x) != 4 or x[1] == "Name": continue
    num, name, md5, note = x
    if num: prev = num
    n = int(prev)
    sub = not num
    cid = f"J{n:02d}" + ("b" if sub else "")
    clean = re.sub(r"\s*-\s*MFT Entry #\d+", "", name)
    if not re.fullmatch(r"[0-9a-f]{32}", md5): continue
    is_jpeg = "JPEG" in note and not note.startswith("A random") and not note.startswith("A ZIP") and not note.startswith("A gzipped") and not note.startswith("A file with") and not note.startswith("A Word")
    informational = n in (3, 4, 5)
    L += [f"  - id: {cid}", "    type: any_file",
          f"    title: {q(clean + ': ' + note)}",
          f"    requirement: {'signature identification' if is_jpeg else 'file present'}",
          f"    md5: {md5}"]
    if is_jpeg:
        L.append("    expect_mime: image/jpeg")
    if informational:
        L.append("    expectation: informational")
        L.append("    notes: 'decoy: the page states what the file is but publishes no expected tool behaviour'")
    elif sub:
        L.append("    where: nested")
    L.append(f"    source: {q(f'dataset page, Files table row {n}' + (' (member)' if sub else '') + ' (name, MD5, note)')}")
for n, nm in ((11, "misc\\file11.dat"), (12, "misc\\file12.doc")):
    L += [f"  - id: J{n:02d}m", "    type: manual", f"    title: {q('Embedded JPEG in ' + nm + ' found')}",
          f"    look_at: {q('Pictures view / item children of ' + nm + ': is the JPEG picture inside it shown? (no hash of the embedded picture is published)')}",
          f"    source: {q(f'dataset page, Files table row {n}')}"]
write("dftt-08-jpeg-search", L)

# ---------------------------------------------------------------- tests 11, 12
for n, did, title, fn, desc, lim in (
    (11, "dftt-11-carve-fat", "DFTT #11 Basic Data Carving Test #1 (FAT32)", "11-carve-fat.dd",
     "FAT32 file system with a corrupted boot sector (cannot be mounted) - files must be carved: DOC, WAV, JPEG (one with a corrupted header byte), XLS, linearized and non-linearized PDF, GIF, MOV, WMV, PPT, ZIP.",
     "haxor2.jpg has a deliberately corrupted header byte (published note); the page's intent is to show the importance of ignoring corrupted files, so recovering it is informational. Sector numbers are converted to byte offsets (sector x 512) for the notes only; the pass criterion is the MD5."),
    (12, "dftt-12-carve-ext2", "DFTT #12 Basic Data Carving Test #2 (EXT2 indirect blocks)", "12-carve-ext2.dd",
     "EXT2 file system with a corrupted superblock - files must be carved; most files have ext2 indirect blocks between their data blocks, so a byte-contiguous carve includes the indirect block and produces a wrong MD5.",
     "Exact recovery of the files with (IND)/(DIND) blocks requires ext2-aware carving that removes indirect blocks (published purpose of the test). Sector numbers are converted to byte offsets (first data sector x 512) for the notes only; the pass criterion is the MD5.")):
    r = rows(n)
    L = header(n, did, title, [("main", fn)], desc, limitations=lim)
    for x in r:
        if len(x) != 6 or not x[0].isdigit(): continue
        num, name, md5, size, note, sectors = x
        m = re.search(r"\)\s*:?\s*(\d+)", sectors)
        off = int(m.group(1)) * 512 if m else None
        L += [f"  - id: C{int(num):02d}", "    type: carved_file", f"    title: {q(name + ' - ' + note)}",
              "    requirement: file carving", f"    md5: {md5}", f"    size: {size}"]
        if off is not None:
            L.append(f"    offset: {off}   # first data sector {off // 512} x 512 (published Sectors column: {sectors})")
        if n == 11 and name == "haxor2.jpg":
            L.append("    expectation: informational")
        L.append(f"    source: {q(f'dataset page, Files table row {num} (name, MD5, size, sectors)')}")
    write(did, L)
print("ok")

# ================================================================ keyword tests (2, 3, 4) and others (1, 5, 9, 10)
def kw(L, cid, term, src, expect_in=None, scope=None, where=None, regex=False, posix=False, cs=True, fat=False,
       title=None, informational=False, found=False):
    L += [f"  - id: {cid}", "    type: keyword", f"    title: {q(title or ('Keyword ' + term))}",
          "    requirement: keyword search", f"    term: {q(term)}", f"    case_sensitive: {'true' if cs else 'false'}"]
    if regex:
        L.append("    regex: true")
    if posix:
        L.append("    syntax: posix")
    if expect_in:
        L.append("    expect_in: [" + ", ".join(q(x) for x in expect_in) + "]")
    if found:
        L.append("    expect_found: true")
    if scope:
        L.append(f"    scope: {scope}")
    if where:
        L.append(f"    published_location: {q(where)}")
    if fat:
        L.append("    name_match: fat_deleted")
    if informational:
        L.append("    expectation: informational")
    L.append(f"    source: {q(src)}")

SCOPES = {"in dentry - file name": "directory_entry", "crosses two allocated files": "spans_files",
          "crosses in unalloc": "unallocated", "crosses a file into slack": "file_slack",
          "crosses slack into a file": "file_slack", "in slack": "file_slack"}
# ---- test 2
r = rows(2)
L = header(2, "dftt-02-fat-keyword", "DFTT #2 FAT Keyword Search Test", [("main", "fat-img-kw.dd")],
           "FAT file system with ASCII strings placed in files, across file boundaries, in slack, in unallocated space, in a deleted file and in a directory entry; plus case-insensitive and grep regular-expression variations.",
           limitations="The page itself says not every string will be found by every tool and that this is acceptable when the tool documents its behaviour. Case Analyser's keyword engine searches the extracted text of files (allocated, deleted, streams, carved) and their names; strings the answer key places in slack, unallocated space, across two files or in raw directory entries are reported N/A (outside the documented scope) with whatever the tool found. Regular expressions are grep (POSIX) syntax: [[:alpha:]]/[[:space:]] are translated to Python re syntax; the translation is shown in the report.")
std = [x for x in r if len(x) == 6 and x[1] != "String"]
std.append(["11", "deleted", "276", "230", "file5.dat (deleted)", "deleted file"])   # row 11: malformed </TD. on the page; values from its source line 102

for num, term, sector, off, f, note in std:
    cid = f"K{int(num):02d}" if num else f"K{int(prev_num):02d}b"
    if num: prev_num = num
    loc = f"sector {sector} offset {off}: {f} ({note})"
    src = f"dataset page, Standard Terms row {num or prev_num} (string, sector, offset, file, note)"
    if note in SCOPES:
        kw(L, cid, term, src, scope=SCOPES[note], where=loc)
    else:
        path = "/" + f.replace(" (deleted)", "").strip()
        kw(L, cid, term, src, expect_in=[path], where=loc, fat="(deleted)" in f)
var = [x for x in r if len(x) == 3 and x[0].isdigit()]
first_loc = {"first": ["/file1.dat"], "deleted": ["/file5.dat"]}
for num, term, desc in var:
    n = int(num)
    src = f"dataset page, Variations row {num} ({desc}); file locations from Standard Terms"
    if n == 13:
        kw(L, "K13", term, src + " row 1", expect_in=["/file1.dat"], cs=False, title="Case-insensitive " + term)
    elif n in (14, 15):
        kw(L, f"K{n}", term, src + " row 1", expect_in=["/file1.dat"], regex=True, posix=True, title="Regex " + term)
    elif n == 16:
        kw(L, "K16", term, src + " row 11", expect_in=["/file5.dat"], regex=True, posix=True, fat=True, title="Regex " + term)
    elif n == 17:
        kw(L, "K17", term, src + " rows 6-8", scope="file_slack", regex=True, posix=True, where="the slack strings (rows 6-8)", title="Regex " + term)
    elif n == 18:
        kw(L, "K18", term, src + " rows 9-10", expect_in=["/file4.dat", "/file6.dat"], regex=True, posix=True, title="Regex " + term)
    elif n in (19, 20):
        kw(L, f"K{n}", term, src + " row 12", expect_in=["/file7.dat"], regex=True, posix=True, title="Regex " + term)
write("dftt-02-fat-keyword", L)

# ---- test 3
r = rows(3)
L = header(3, "dftt-03-ntfs-keyword", "DFTT #3 NTFS Keyword Search Test #1", [("main", "ntfs-img-kw-1.dd")],
           "NTFS file system with strings in resident and non-resident files, deleted files, alternate data streams on files and directories, fragmented clusters, file slack and $LogFile records.",
           limitations="Hits inside $LogFile records and file slack are outside the indexed keyword search (system files are listed, not text-indexed; slack is not read): reported N/A with what the tool found.")
prev_num = None
for x in r:
    if len(x) != 6 or x[1] == "String": continue
    num, term, sector, off, f, note = x
    if num: prev_num = num
    sub = "" if num else "b"
    cid = f"K{int(prev_num):02d}{sub}"
    loc = f"sector {sector} offset {off}: {f} ({note})"
    src = f"dataset page, Search Terms row {prev_num}{' (second line)' if sub else ''}"
    if f == "$LogFile":
        kw(L, cid, term, src, scope="ntfs_logfile", where=loc)
    elif "Slack" in note:
        kw(L, cid, term, src, scope="file_slack", where=loc)
    else:
        kw(L, cid, term, src, expect_in=["/" + f.replace(" (deleted)", "")], where=loc)
# second $LogFile line for r-unalloc gives a duplicate id: renumber duplicates
ids = {}
for i, line in enumerate(L):
    if line.startswith("  - id: "):
        k = line[8:]
        ids[k] = ids.get(k, 0) + 1
        if ids[k] > 1:
            L[i] = f"  - id: {k}{ids[k]}"
write("dftt-03-ntfs-keyword", L)

# ---- test 4
r = rows(4)
L = header(4, "dftt-04-ext3-keyword", "DFTT #4 EXT3FS Keyword Search Test #1", [("main", "ext3-img-kw-1.dd")],
           "EXT3 file system with four strings: in file names, journal entries, an allocated file, a fragmented string, a deleted (unallocated) file and file slack.",
           limitations="ext3 clears the block pointers of a deleted inode, so the content of /file3 is not reachable through file-system metadata (only by raw / unallocated search). Directory-entry, journal and slack hits are outside the indexed search: N/A.")
prev_num = None
for x in r:
    if len(x) != 6 or x[1] == "String": continue
    num, term, sector, frag, f, note = x
    if num: prev_num = num
    loc = f"sector-offset {sector}, fragment-offset {frag}: {f} ({note})"
    src = f"dataset page, Search Terms row {prev_num}"
    base = f"K{int(prev_num):02d}"
    if note == "File Name":
        kw(L, base + "n", term, src, scope="directory_entry", where=loc)
    elif note == "Journal entry":
        kw(L, base + "j" + sector.split()[0], term, src, scope="ext3_journal", where=loc)
    elif "Slack" in note:
        kw(L, base, term, src, scope="file_slack", where=loc)
    else:
        kw(L, base, term, src, expect_in=[f.replace(" (deleted)", "")], where=loc)
write("dftt-04-ext3-keyword", L)

# ---- test 1
r = rows(1)
L = header(1, "dftt-01-extended-partition", "DFTT #1 Extended DOS Partition Test", [("main", "ext-part-test-2.dd")],
           "150 MB raw disk image whose extended partition table has a hand-made third entry; a tool should show all six FAT16 partitions.",
           limitations="The page publishes no image hash; the SHA-256 recorded here was computed by the Case Analyser team on first download and only proves that later runs use the same file.")
fat = [x for x in r if len(x) == 5 and "FAT16" in x[4]]
L += ["  - id: P01", "    type: volumes", "    title: 'All six FAT16 partitions are shown, at the published start sectors'",
      "    requirement: partition table interpretation", "    expected:"]
for x in fat:
    L.append(f"      - {{start_sector: {int(x[1])}, fs: fat}}   # table entry {x[0]}: {x[1]}-{x[2]} {x[4]}")
L.append("    source: 'dataset page, Layout table (Primary Table #1, Extended Tables #1 and #2: FAT16 entries) and \"A tool should show all six FAT16 partitions\"'")
L += ["  - id: M01", "    type: manual", "    title: 'Each partition has a zero-size file named after the partition'",
      "    look_at: 'Open each of the six volumes in the Examiner: each should contain one zero-byte file whose name corresponds to its partition (names are not published).'",
      "    source: 'dataset page, Layout section'"]
write("dftt-01-extended-partition", L)

# ---- test 5
r = rows(5)
L = header(5, "dftt-05-fat-daylight", "DFTT #5 FAT Daylight Savings Test", [("main", "daylight.dd")],
           "FAT12 floppy image with two files, one created in winter and one in summer, to test conversion of FAT local times.",
           limitations="FAT stores local time without a time zone, so the displayed time depends on the time zone set for the evidence. The page publishes the creation dates only; checking the displayed times is a MANUAL step.")
for name, when in [x for x in r if len(x) == 2 and x[0].endswith(".txt")]:
    L += [f"  - id: F{name[:1].upper()}", "    type: fs_file", f"    title: {q(name + ' present')}", "    requirement: file system listing",
          f"    path: '/{name}'", "    deleted: false", f"    source: 'dataset page, Files table ({name})'",
          f"  - id: T{name[:1].upper()}", "    type: manual", f"    title: {q(name + ' created time')}",
          f"    look_at: {q(f'With the evidence time zone left as FAT local time (no conversion), {name} must show created {when}; there must be no 1-2 hour difference between the two files (published symptom of a wrong conversion). The file content also contains the creation time.')}",
          f"    source: 'dataset page, Files table ({name}: {when})'"]
write("dftt-05-fat-daylight", L)

# ---- test 9
L = header(9, "dftt-09-fat-volume-label", "DFTT #9 FAT Volume Label Test #1", [("main", "9-fat-label.dd")],
           "FAT file system modified with a hex editor: boot-sector label LABEL1, a root directory entry LABEL2 and a dir1 entry FILE2.DLL both with the volume-label attribute and allocated clusters (one random data containing 'over here', the other a JPEG).",
           limitations="The page does not say which of the two volume-label entries holds the JPEG; the media-type observation is informational.")
L += ["  - id: L01", "    type: any_file", "    title: 'Volume-label entry LABEL2: content recovered with the published MD5'", "    requirement: file system anomalies",
      "    md5: 8071eeaa52cd372a9bbb093e348e605c", "    source: 'dataset page, Environment section (LABEL2 MD5)'",
      "  - id: L02", "    type: any_file", "    title: 'Volume-label entry dir1/FILE2.DLL: content recovered with the published MD5'", "    requirement: file system anomalies",
      "    md5: 8aeca328aa6fbb7d2ec01f8c2f3e4bbd", "    source: 'dataset page, Environment section (FILE2.DLL MD5)'",
      "  - id: L03", "    type: any_file", "    title: 'One of the label entries is a JPEG (media type detected by signature)'", "    requirement: signature identification",
      "    md5: 8aeca328aa6fbb7d2ec01f8c2f3e4bbd", "    expect_mime: image/jpeg", "    expectation: informational",
      "    notes: 'page says one entry is a JPEG without saying which; results form question 6 asks about dir1/FILE2.DLL'",
      "    source: 'dataset page, Environment section; results form question 6'"]
kw(L, "K01", "over here", "dataset page, Environment section (string in the clusters of a volume-label entry); results form question 5",
   found=True, where="clusters allocated to one of the volume-label directory entries", cs=False)
L += ["  - id: M01", "    type: manual", "    title: 'Volume label shown and anomalies flagged'",
      "    look_at: 'Evidence / volume details: which volume label is shown (boot sector LABEL1, directory entry LABEL2)? Does the tool flag that the volume-label entries have clusters allocated or that there are several of them?'",
      "    source: 'dataset page, Environment section; results form questions 1-2'"]
write("dftt-09-fat-volume-label", L)

# ---- test 10
L = header(10, "dftt-10-ntfs-autodetect", "DFTT #10 NTFS Autodetect Test #1",
           [("disk", "10-ntfs-disk.dd"), ("part1", "10-ntfs-part1.dd"), ("part2", "10-ntfs-part2.dd"), ("part3", "10-ntfs-part3.dd")],
           "Four images whose partitions each hold TWO valid file systems (NTFS + Ext2, NTFS + UFS2, NTFS + UFS1). The test is whether a tool warns that two file systems exist or silently shows one.",
           processing="{image_profile: full}",
           limitations="No pass/fail values are published; the page describes what a careful tool should do (warn). Volume / file-system detection is reported for review and the warning question is MANUAL.")
for key, fss, files in (("disk", "two partitions (type 0x07): partition 1 NTFS + Ext2, partition 2 NTFS + UFS2", None),
                        ("part1", "NTFS (ntfs.txt) + Ext2 (ext2.txt)", ("ntfs.txt", "ext2.txt")),
                        ("part2", "NTFS (ntfs.txt) + UFS2 (ufs1.txt - named so by the author)", ("ntfs.txt", "ufs1.txt")),
                        ("part3", "NTFS (ntfs.txt) + UFS1 (ufs1.txt)", ("ntfs.txt", "ufs1.txt"))):
    L += [f"  - id: V-{key}", "    type: volume_info", f"    image: {key}", f"    title: {q('Volumes / file systems detected in ' + key)}",
          "    requirement: file system detection", f"    expected_text: {q('published content: ' + fss)}",
          f"    look_at: 'Which file system did the tool choose, and did it warn that a second valid file system exists?'",
          "    source: 'dataset page, Environment section'"]
    for f in files or ():
        L += [f"  - id: F-{key}-{f.split('.')[0]}", "    type: fs_file", f"    image: {key}", "    expectation: informational",
              f"    title: {q(f + ' visible in ' + key + ' (shows which file system the tool chose)')}",
              "    requirement: file system detection", f"    path: '/{f}'", "    source: 'dataset page, Environment section'"]
    L += [f"  - id: M-{key}", "    type: manual", f"    image: {key}", f"    title: {q('Warning about multiple file systems in ' + key)}",
          f"    look_at: {q('Does the tool warn that ' + key + ' contains two valid file systems (' + fss + ')? Record the warning text or its absence.')}",
          "    source: 'dataset page, Environment section; results form'"]
write("dftt-10-ntfs-autodetect", L)
print("ok2")
