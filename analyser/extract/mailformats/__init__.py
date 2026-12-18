"""Own (licence-clean) parsers for e-mail formats.

* ``cfb``     — Compound File Binary writer (re-materialise OLE attachments; test fixtures). Reading uses olefile (BSD).
* ``lzfu``    — MS-OXRTFCP compressed RTF (LZFu / MELA) decompressor + CRC.
* ``rtf``     — RTF de-encapsulation (MS-OXRTFEX: HTML / plain text wrapped in RTF) and RTF -> text.
* ``mapi``    — MAPI property constants, a property-bag base class and builders that turn a MAPI item
                (MSG, PST/OST, TNEF) into RFC 822 / iCalendar / vCard / text.
* ``msg``     — Outlook .msg / .oft parser (olefile): properties, recipients, attachments, embedded
                messages, OLE attachments, named properties, compressed-RTF bodies.
* ``tnef``    — TNEF (winmail.dat / application/ms-tnef) parser.
* ``smime``   — CMS / PKCS#7 (S/MIME) parser: signed content, signer certificate, signature verification
                (``cryptography``), enveloped-data recipients.
* ``pgp``     — OpenPGP (PGP/MIME and inline) armour/packet parser: key ids, signed text.
* ``charsets``— charset aliases and an ISCII decoder (Indian scripts).
* ``mime``    — robust RFC 822 / MIME walker used by analysis, container expansion and the viewer.
* ``dbx``     — Outlook Express 5/6 .dbx (messages + folders) parser with chain carving.
* ``stores``  — best-effort readers: Lotus Notes NSF, Exchange EDB (libesedb), GroupWise, OE4 .mbx/.idx,
                Eudora .toc, Maildir flags.
"""
