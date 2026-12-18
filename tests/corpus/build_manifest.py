"""Merge provenance records into tests/corpus/manifest.json and regenerate tests/corpus/README.md.

  sources_downloaded.json  real-world samples (upstream raw URL pinned to a commit, licence, sha256)
  sources_synthetic.json   files written by make_synthetic.py (synthetic / derived)

    python tests/corpus/build_manifest.py
"""
from __future__ import annotations

import hashlib
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))

# human format label for the downloaded samples (file name -> label); default = upper-case extension
LABELS = {
    "testWORD.doc": "DOC (Word 97-2003)", "testWORD6.doc": "DOC (Word 6.0)", "Word95.doc": "DOC (Word 95)",
    "testWORD_protected_passtika.doc": "DOC (password-protected)", "encrypted.doc": "DOC (RC4 encrypted)",
    "testWORD_embeded.doc": "DOC with embedded OLE objects", "testWORD.docx": "DOCX",
    "testWORD_protected_passtika.docx": "DOCX (password-protected, agile encryption)",
    "protected_sample.docx": "DOCX (document protection)", "testWORD_embedded_pdf.docx": "DOCX with embedded PDF",
    "embedded-simple-2007.docx": "DOCX with embedded OLE", "testWORD_macros.docm": "DOCM (VBA macros)",
    "embedded-simple-2007.dotm": "DOTM", "testWORD_template.dotx": "DOTX", "testWORD2003.xml": "WordprocessingML 2003 XML",
    "testRTF.rtf": "RTF", "testRTFJapanese.rtf": "RTF (Japanese)", "testRTFEmbeddedFiles.rtf": "RTF with embedded objects",
    "testODTMacro.fodt": "FODT (flat ODF text)", "testOpenOffice2.odt": "ODT", "testODTEncrypted.odt": "ODT (encrypted)",
    "testWordPerfect.wpd": "WPD (WordPerfect 6+)", "testWordPerfect_5_1.wp": "WP (WordPerfect 5.1)",
    "testWORKS.wps": "WPS (MS Works 8 / Kingsoft)", "testWORKSWordProcessor4.0.wps": "WPS (MS Works 4)",
    "testMSWriteFile.wri": "WRI (MS Write)", "testStarOffice-6.0-writer.sxw": "SXW (StarOffice 6 Writer)",
    "testStarOffice-6.0-writer-template.stw": "STW (StarOffice template)", "testHWP_5.0.hwp": "HWP (Hangul 5)",
    "testPUBLISHER.pub": "PUB (Publisher)", "Sample98.pub": "PUB (Publisher 98)", "Sample2_2010.pub": "PUB (Publisher 2010)",
    "testPages.pages": "Pages (iWork '09)", "testPages2013.pages": "Pages (iWork 2013, IWA)",
    "testEXCEL.xls": "XLS (BIFF8)", "testEXCEL_5.xls": "XLS (BIFF5)", "testEXCEL_95.xls": "XLS (Excel 95)",
    "testEXCEL_4.xls": "XLS (BIFF4)", "testEXCEL.xlsx": "XLSX", "testEXCEL.strict.xlsx": "XLSX (OOXML Strict)",
    "testEXCEL_macro.xlsm": "XLSM (VBA macros)", "testEXCEL_macro.xls": "XLS with VBA macros", "testEXCEL.xlsb": "XLSB",
    "encrypted.xlsb": "XLSB (encrypted)", "testEXCEL_template.xltx": "XLTX",
    "testEXCEL_protected_passtika.xls": "XLS (password-protected)",
    "testEXCEL_protected_passtika.xlsx": "XLSX (password-protected)", "testEXCEL_embeded.xlsx": "XLSX with embedded objects",
    "testEXCEL2003.xml": "SpreadsheetML 2003 XML", "testODSMacro.ods": "ODS", "testODSMacro.fods": "FODS",
    "testCSV.csv": "CSV", "testNumbers.numbers": "Numbers ('09)", "testNumbers2013.numbers": "Numbers (2013, IWA)",
    "testLotus123.wk1": "Lotus 1-2-3 WK1", "testQuattro.wb2": "Quattro Pro WB2", "testWORKSSpreadsheet7.0.xlr": "XLR (Works spreadsheet)",
    "testStarOffice-6.0-calc.sxc": "SXC (StarOffice Calc)", "excel4_sample_macro.slk": "SYLK (.slk)",
    "testPPT.ppt": "PPT", "testPPT.pptx": "PPTX", "testPPT.ppsx": "PPSX", "testPPT.potm": "POTM", "testPPT.pptm": "PPTM (macros)",
    "embedded-simple-2007.potx": "POTX", "embedded-simple-2007.pps": "PPS (with embedded OLE)", "encrypted.ppt": "PPT (encrypted)",
    "testPPT_protected_passtika.pptx": "PPTX (password-protected)", "testPPT_embeded.ppt": "PPT with embedded objects",
    "testODPMacro.odp": "ODP", "testODPMacro.fodp": "FODP", "testKeynote.key": "Keynote ('09)",
    "testKeynote2013.key": "Keynote (2013, IWA)", "testStarOffice-6.0-draw.sxi": "SXI (StarOffice Impress)",
    "testVISIO.vsd": "VSD (Visio)", "Test_Visio-Some_Random_Text.vsd": "VSD (Visio)", "testVISIO.vsdx": "VSDX",
    "test_text_extraction.vsdx": "VSDX", "testXPS_various.xps": "XPS", "testEPUB.epub": "EPUB", "testMOBI.mobi": "MOBI",
    "testMOBI_kf8.azw3": "AZW3 (Kindle KF8)", "test.fb2": "FB2", "testChm.chm": "CHM", "testDJVU.djvu": "DjVu",
    "testPDF.pdf": "PDF", "testPDF_protected.pdf": "PDF (encrypted)", "testPDF_Version.11.x.PDFA-1b.pdf": "PDF/A-1b",
    "testOCR.pdf": "PDF (scanned, image only)", "testPDF_childAttachments.pdf": "PDF with file attachments",
    "testOneNote.one": "ONE (OneNote 2010)", "testOneNote2016.one": "ONE (OneNote 2016)",
    "testPROJECT2007.mpp": "MPP (Project 2007)", "testPROJECT2003.mpp": "MPP (Project 2003)", "testACCESS.mdb": "MDB (Access)",
    "testAccess2.accdb": "ACCDB (Access 2007+)", "testDBF.dbf": "DBF (dBase)", "testHTML.html": "HTML",
    "testMHTMLFirefox.mhtml": "MHTML", "testXML.xml": "XML", "test.json": "JSON", "testMARKDOWN.md": "Markdown",
    "testTXT_win-1252.txt": "TXT (Windows-1252)", "testTXTNonASCIIUTF8.txt": "TXT (UTF-8)", "russian.cp866.txt": "TXT (CP866)",
    "testBIBTEX.bib": "BibTeX", "testiBooks.ibooks": "iBooks", "testWEBARCHIVE.webarchive": "Safari webarchive",
    "testIndesign.idml": "IDML (InDesign)", "testMIF.mif": "MIF (FrameMaker)", "testRDF.rdf": "RDF", "testJupyter.ipynb": "Jupyter notebook",
    "testOpenOffice2.odf": "ODF formula", "LibreOfficeDraw_odg_1.3.odg": "ODG", "LibreOfficeBase_odb_1.3.odb": "ODB",
    "testOptionalHyphen.docx": "DOCX",
    # mail
    "testMSG.msg": "MSG", "testMSG_chinese.msg": "MSG (Unicode, Chinese)", "testMSG_att_msg.msg": "MSG with embedded MSG",
    "testMSG_att_doc.msg": "MSG with DOC attachment", "testMSG_nativeBodyRtf.msg": "MSG (RTF-only body)",
    "testMSG_Appointment.msg": "MSG (appointment)", "testMSG_Contact.msg": "MSG (contact)", "test-outlook2003.msg": "MSG (Outlook 2003)",
    "example_received_regular.msg": "MSG (ANSI)", "example_received_unicode.msg": "MSG (Unicode)",
    "attachment_msg_pdf.msg": "MSG with PDF attachment", "msgClassAppointment.msg": "MSG (calendar invite)",
    "cyrillic_message.msg": "MSG (Cyrillic)", "outlook_30_msg.msg": "MSG (Outlook 3.0)",
    "testWINMAIL.dat": "TNEF (winmail.dat)", "winmail-sample1.dat": "TNEF (winmail.dat)",
    "bug52400-winmail-with-attachments.dat": "TNEF with attachments", "testPST.pst": "PST (Unicode)",
    "testPST_variousBodyTypes.pst": "PST (Unicode, mixed body types)", "testEMLX.emlx": "EMLX (Apple Mail)",
    "testEMLX_multipart_html.emlx": "EMLX (multipart HTML)", "testMBOX_complex.mbox": "MBOX", "testFOXMAIL.box": "Foxmail .box",
    "testThunderbirdEml.eml": "EML (Thunderbird)", "testLotusEml.eml": "EML (Lotus Notes export)",
    "testGroupWiseEml.eml": "EML (GroupWise)", "testRFC822_multipart_attachments.eml": "EML multipart with attachments",
    "testRFC822_i18nheaders": "EML (no extension, i18n headers)", "testEML_embedded_xhtml_and_img.eml": "EML (xhtml + image)",
    "testPKCS7_signed_data_def.p7m": "P7M (PKCS#7 signed-data)", "testPKCS7_enveloped_def.p7m": "P7M (PKCS#7 enveloped)",
    "testDetached.p7s": "P7S (detached signature)", "testPGPEncrypted.gpg": "PGP encrypted", "testICalendar.ics": "ICS",
    "testVCalendar.vcs": "VCS (vCalendar)", "testMessageNews.txt": "Usenet news message (.txt)",
    "attachment_message_rfc822.eml": "EML with message/rfc822 attachment", "japanese_iso_2022.eml": "EML (ISO-2022-JP)",
    "ks_c_5601-1987.eml": "EML (Korean KS C 5601)", "raw_email_with_nested_attachment.eml": "EML nested multipart",
    "multi_address_bounce1.eml": "EML (DSN bounce, multipart/report)", "content_transfer_encoding_x_uuencode.eml": "EML (uuencode)",
    "attachment_nonascii_filename.eml": "EML (non-ASCII attachment name)", "mail_outlook_1.eml": "EML (Outlook generated)",
}


def main():
    down = json.load(open(os.path.join(HERE, "sources_downloaded.json"), encoding="utf-8"))
    syn_path = os.path.join(HERE, "sources_synthetic.json")
    syn = json.load(open(syn_path, encoding="utf-8")) if os.path.exists(syn_path) else []
    items = []
    for e in down:
        name = e["path"].rsplit("/", 1)[1]
        ext = name.rsplit(".", 1)[1].upper() if "." in name else "(none)"
        items.append({"path": e["path"], "group": e["path"].split("/")[1], "format": LABELS.get(name, ext),
                      "origin": "real-world", "source": e["source"], "licence": e["licence"],
                      "sha256": e["sha256"], "size": e["size"]})
    for e in syn:
        items.append({"path": e["path"], "group": "mail" if "/mail/" in e["path"] else "docs",
                      "format": e["format"], "origin": e["source"],
                      "source": "tests/corpus/make_synthetic.py" + (f" (from {e['derived_from']})" if e.get("derived_from") else ""),
                      "licence": e["licence"] if e["source"] == "synthetic" else
                      next((d["licence"] for d in down if d["path"] == e.get("derived_from")), "CC0-1.0"),
                      "sha256": e["sha256"], "size": e["size"], "note": e.get("note", "")})
    for it in items:      # verify bytes on disk
        with open(os.path.join(HERE, it["path"]), "rb") as f:
            assert hashlib.sha256(f.read()).hexdigest() == it["sha256"], it["path"]
    items.sort(key=lambda x: (x["group"], x["path"]))
    with open(os.path.join(HERE, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(items, f, indent=1, ensure_ascii=False)
    total = sum(i["size"] for i in items)
    lines = [
        "# Format coverage corpus", "",
        "Small real-world and synthetic samples of document and mail formats, used by",
        "`tests/test_format_coverage.py` and `tools/coverage_report.py` (results: `docs/FORMATS.md`).", "",
        f"{len(items)} files, {total / 1e6:.1f} MB. Machine-readable provenance: `manifest.json` (path, format, origin,",
        "source URL pinned to an upstream commit, licence, sha256, size).", "",
        "* **real-world** — copied unchanged from permissively licensed open-source test suites "
        "(Apache Tika, Apache POI: Apache-2.0; python-oletools: BSD-2-Clause; mikel/mail: MIT; SpamScope/mail-parser: Apache-2.0).",
        "* **synthetic** — written from scratch by `make_synthetic.py` (CC0-1.0); fictional names, example.* domains.",
        "* **derived** — produced by `make_synthetic.py` from a real-world corpus file (licence of that file applies).", "",
        "Some files are deliberately odd (password-protected, encrypted, macro-enabled, legacy versions). Macro samples are",
        "benign test documents from the upstream suites. Password for the Tika `*_passtika*` files: `tika`; synthetic",
        "`encrypted_userpw_secret.pdf`: `secret`; oletools `encrypted.*`: password not published upstream —",
        "these must be reported as encrypted (status `encrypted`), not decrypted.", "",
        "Regenerate: `python tests/corpus/make_synthetic.py` (needs openssl, gpg, LibreOffice), then",
        "`python tools/coverage_report.py --update-expected`.", "",
        "| File | Format | Origin | Licence | Size | sha256 | Source |", "|---|---|---|---|---:|---|---|"]
    for it in items:
        src = it["source"]
        src_md = f"[{it['source'].split('/')[3]}/{it['source'].split('/')[4]}]({src})" if src.startswith("http") else src
        lines.append(f"| `{it['path'][6:]}` | {it['format']} | {it['origin']} | {it['licence']} | {it['size']:,} | "
                     f"`{it['sha256'][:16]}…` | {src_md} |")
    with open(os.path.join(HERE, "README.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print(f"manifest: {len(items)} files, {total / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
