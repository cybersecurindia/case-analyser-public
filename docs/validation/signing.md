# Digital signatures (DSC) — validation notes

Feature: `analyser/features/signing.py`, `signing_core.py`, `signing_texts.py`; UI `web/src/features/signing/`
(More views › Digital signatures, Tools › Court workflow). Tests: `tests/test_signing.py`.

## What it does
* Signs a file under the case's `exports/` folder with the examiner's Class 3 DSC (USB token via PKCS#11) or, for
  testing/training only, a `.pfx` software certificate:
  * PDF → **PAdES-B-B** (or **B-T** with a time stamp), invisible signature, written to a new file
    `<name>.signed.pdf` as an *incremental update* (the original bytes are the unchanged prefix of the signed file;
    the source file itself is never modified);
  * any file → detached **CAdES-B-B/B-T** signature `<name>.p7s` (DER CMS SignedData, SHA-256,
    signingCertificateV2).
* **Case hash manifest**: `case-manifest-<UTC stamp>.json` (evidence manifest hashes, audit-chain head, SHA-256 of
  `manifest.json`, every file under `exports/` with SHA-256) + detached `.p7s`.
* **Verify**: a signed PDF or a file + `.p7s` (from the case, or uploaded — nothing stored): integrity (digest),
  signature value, signer certificate, chain to an *imported* trust anchor, time stamp, PDF coverage / later
  modifications. Offline: **revocation (CRL/OCSP) is not checked** and every result says so.
* Trust anchors / intermediates: user-imported (.cer/.crt/.pem/.der/.p7b) into `<data dir>/signing/trust/`.
  No certificates are shipped (licensing): the user downloads the CCA India root(s) and licensed-CA certificates.
* Settings per computer (`<data dir>/signing/config.json`): PKCS#11 module path (known default locations for
  ePass2003, PROXKey, mToken, SafeNet, SoftHSM are listed with "found" markers), TSA URL (off by default),
  default reason / location, test `.pfx` path.
* Every signature: row in `sign_records` (both SHA-256 values, signer subject/issuer/serial, certificate SHA-256,
  level, token label + module file name) and audit action `signing.sign` (hash-chained). Verification of a case
  file is audited as `signing.verify`. **The PIN is never stored, logged or audited.**

## Method / libraries
pyHanko (MIT) for PAdES/CMS/validation, python-pkcs11 (MIT) for tokens. Token login is per operation;
key/certificate chosen by CKA_ID (the UI lists the certificates on the token without login; CA certificates on
the token are hidden; the certificate with nonRepudiation is preferred when none is chosen).

## Limits
* Signatures are invisible (no stamp image on the page).
* No LTV (PAdES-B-LT/LTA): validation material is not embedded; long-term validation needs revocation data
  from the CA at verification time.
* The "signing time" in a B-B signature is the signer computer's clock (shown as such); only B-T carries a
  trusted time.
* Default PKCS#11 paths are taken from vendor documentation / common installs and are **not verified** on real
  drivers here — the UI shows which exist; any path can be entered.

## Needs real-data validation
* Real ePass2003, PROXKey and mToken tokens on Windows 10/11 with current drivers (64-bit DLL path, PIN lock
  behaviour, two-certificate tokens (signing + encryption), tokens with protected-auth PIN pads).
* Signed PDFs opened in Adobe Acrobat Reader with the CCA India root trusted; detached `.p7s` verified with an
  independent tool (e.g. OpenSSL `cms -verify -binary -content`).
* python-pkcs11 Windows wheel availability for the shipped Python version (packaging).
* A real RFC 3161 TSA (network access required; off by default).

Tested here: synthetic 3-level test PKI (root → sub CA → examiner), PFX and SoftHSM 2 token; tamper (byte flip in
signed range, appended data) detected; wrong PIN refused without writing files.
