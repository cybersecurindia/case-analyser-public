# Encryption & Credentials

Magnet AXIOM "Encryption & Credentials" parity. Backend: `analyser/extract/parsers/windows/{dpapi,credentials,recovery_keys}.py`, `analyser/extract/parsers/macos/keychain.py`, feature `analyser/features/crypto_credentials.py` (schema `analyser/core/schema_crypto_credentials.sql`, catalogue `analyser/data/antiforensics_tools.json`). UI `web/src/features/crypto/` (route `crypto`, More views). Tests `tests/test_crypto_credentials*.py` (+ `tests/crypto_fixtures.py`).

## Legal / ethical note

Secrets are **masked by default** (SHA-256 + length; the value is `[masked…]`). A value is ever revealed only when the examiner enabled the `include_secrets` processing option, or supplies a password for the decrypt action — i.e. a password the investigation **lawfully holds** (from the case password list). Nothing here brute-forces; a password is tried only when the examiner provides it. Every decryption and every "use recovery key" decision is written to the case audit trail. The `crypto/decrypt` route **writes/changes case state** (audit entries; it reveals secrets) and so is **blocked on read-only / portable cases** by the default-deny read-only guard. The anti-forensics correlation is an **investigative aid**: the presence of a tool is not proof it was used to destroy or hide evidence — many of these tools have legitimate uses, and the UI/API say so.

## What it does

### 1. BitLocker recovery keys found IN the evidence (`crypto.recovery_key`)
- Saved `BitLocker Recovery Key <GUID>.TXT` files, and the same text printed to PDF / pasted into a document or email — caught at ingest **finalise** by scanning the extracted text of every item for the 48-digit pattern (`\d{6}` ×8) in a BitLocker context, so it works whatever file the key reached (TXT, PDF, DOCX, email). The drive *Identifier* (GUID) is captured when present.
- `.BEK` external startup keys — recognised at ingest by the parser (binary VMK protector; reported, not transcribed).
- **Use action** (`POST …/crypto/recovery-keys/{id}/use`): the examiner may add a found key to the case BitLocker unlock-key store (`crypto_unlock_keys`). This is explicit and audited, **never automatic**; to actually unlock other volumes, re-process the image with the key in the BitLocker keys list. Blocked on read-only cases.

### 2. Encryption & anti-forensics tools (`crypto.tool`)
Finalise correlates a **versioned catalogue** (VeraCrypt/TrueCrypt/DiskCryptor/BestCrypt/AxCrypt/7-Zip/Cryptomator, Tor Browser, CCleaner/BleachBit/PrivaZer, Eraser/SDelete/File Shredder, `cipher /w`, timestomp tools, OpenStego/Steghide/SilentEye/OpenPuff, VPN clients, Orbot) against the artifacts the engine already parsed — installed programs, Prefetch, Amcache, ShimCache, BAM, UserAssist, autoruns, LNK/Jump Lists, SRUM, `program.install`, and mobile `phone.app`. Each tool gets a card with category, evidence-of (installed / executed / autostart / …), first/last seen, examples, and a disclaimer.

### 3. Windows stored credentials
- **Credential Manager** files (`…/Microsoft/Credentials/*`) → `crypto.credential` with the DPAPI metadata (description, protecting master-key GUID). Optional **DPAPI decryption** (`POST …/crypto/decrypt`) when the examiner supplies the user's Windows password: the feature gathers the `crypto.dpapi_masterkey` for the user's SID, unlocks the master key (PBKDF2 + HMAC per the documented algorithm), decrypts the blob and parses the CREDENTIAL (target, username, secret).
- **DPAPI master keys** (`…/Microsoft/Protect/<SID>/<GUID>`) → `crypto.dpapi_masterkey` (locator for the decrypt action; user vs SYSTEM scope).
- **Vaults** (`…/Microsoft/Vault/*.vcrd/*.vpol`) → cleartext header metadata (friendly name, last-written, schema GUID).
- **Wi-Fi profiles** (`…/Wlansvc/Profiles/Interfaces/*/*.xml`) → `crypto.wifi` (SSID, authentication, key present/protected). The key is a SYSTEM-DPAPI blob; decryption needs the SYSTEM master key + the `DPAPI_SYSTEM` LSA secret from the SECURITY hive (not yet implemented → honest "unsupported" for the user-password path; metadata always available).
- **Chromium saved logins** (`Login Data`) → `crypto.browser_login` (origin, username, created/last-used, scheme). `Local State` → `crypto.credential` (os_crypt key metadata + protecting master-key GUID). v10/v11 keys are DPAPI-protected (decryptable with the user master key); **v20 app-bound is reported unsupported**.

### 4. macOS keychains (`crypto.credential`)
`login.keychain-db`, `System.keychain`, legacy `*.keychain` — the CSSM "kych" header → schema → tables → records walk extracts each generic/internet password record's cleartext attributes (service, account, label, dates). Password **data** is encrypted under the keychain master key; its unwrap is **not implemented** and reported honestly (`support_level: partial`).

### 5. Unified "Encrypted files" list
`GET …/crypto/encrypted-files` lists every item the extraction engine marked `status='encrypted'` (password-protected Office/PDF/ZIP/7z/RAR, OpenPGP/S-MIME, EPUB DRM, Signal/WhatsApp backups, VeraCrypt containers by entropy, EFS/BitLocker-To-Go where detected), with the reason and how it could be opened, and a type facet.

## Method / determinism
DPAPI decryption is deterministic (documented PBKDF2/HMAC/CBC). Correlation and recovery-key scanning are idempotent (the finalise step removes its previous output before rewriting). The catalogue carries a `catalogue_version` recorded in the tools response.

## AXIOM "Encryption & Credentials" coverage

| AXIOM artifact | This tool | Status |
| --- | --- | --- |
| BitLocker recovery keys (saved files / printouts) | `crypto.recovery_key` (text scan + .BEK) | **Full** (metadata + value per include_secrets) |
| Use a found key to unlock other volumes | `crypto_unlock_keys` + re-process | **Partial** (audited decision; unlock on re-process, not in-place) |
| Encryption / anti-forensics tools | `crypto.tool` catalogue correlation | **Full** (presence/execution; use is inferred, labelled an aid) |
| Credential Manager | `crypto.credential` + DPAPI decrypt | **Full** (metadata; decrypt with user password) |
| Windows Vaults | `crypto.credential` (vcrd/vpol metadata) | **Partial** (metadata; vault-key decryption not implemented) |
| Wi-Fi passwords | `crypto.wifi` | **Partial** (metadata; SYSTEM-key decryption not implemented) |
| Chromium saved logins | `crypto.browser_login` + Local State | **Partial** (metadata; v10/v11 decrypt via master key; v20 unsupported) |
| macOS keychain | `crypto.credential` (keychain) | **Partial** (metadata; password-data decryption not implemented) |
| Encrypted files overview | `…/crypto/encrypted-files` | **Full** (unified list + how-to-open) |

## Limits / what needs real-data validation
- The clean-room DPAPI is exercised only against synthetic master keys/blobs built by `tests/crypto_fixtures.py` (an independent encryption side). **Validate against real Windows DPAPI material** (local and domain accounts, Vista→11) before relying on decrypted values in court.
- The CREDENTIAL and `.vcrd` structure offsets vary by Windows build; field mapping is best-effort and labelled as such.
- The macOS keychain record attribute mapping is heuristic (strings classified into dates vs. names); validate field precision against real keychains if exact service/account separation is required.
- Wi-Fi SYSTEM-DPAPI, Chromium v10/v11 end-to-end per-login decryption and keychain/vault master-key unwrap are not implemented; they are reported honestly rather than guessed. These are candidate follow-ups.
- Anti-forensics matching is substring/name based: validate the catalogue against real installs to tune false positives (e.g. generic `eraser`/`shredder` names).
