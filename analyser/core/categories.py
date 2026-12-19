"""Fixed category taxonomy shared by ingest, API and UI.

items.category holds one of CATEGORY keys. Groups drive the left-hand
category tree in the analyser UI.
"""

GROUPS = [
    ("Communication", ["Email", "Chat", "Contacts", "Calendar"]),
    ("Documents", ["Word Processing", "Spreadsheet", "Presentation", "PDF", "Text", "Web Page"]),
    ("Media", ["Picture", "Video", "Audio"]),
    ("Web & Data", ["Web History", "Database", "Data File", "Log", "Financial"]),
    ("Containers", ["Archive", "Mail Store", "Folder"]),
    ("Other", ["Executable", "Encrypted", "Unknown"]),
]

CATEGORIES = [c for _, cs in GROUPS for c in cs]
GROUP_OF = {c: g for g, cs in GROUPS for c in cs}

# Artifact type -> category (artifacts.category)
ARTIFACT_TYPES = {
    "web.visit": "Web History",
    "web.download": "Web History",
    "web.search": "Web History",
    "web.bookmark": "Web History",
    "chat.message": "Chat",
    "contact": "Contacts",
    "calendar.event": "Calendar",
    "media.gps": "Picture",
    "db.table": "Database",
    "log.event": "Log",
    # Google Takeout (analyser/extract/parsers/takeout)
    "chrome.autofill": "Web History",
    "chrome.autofill.use": "Web History",
    "chrome.autofill.profile": "Contacts",
    "chrome.extension": "Web History",
    "chrome.setting": "Web History",
    "travel.journey": "Calendar",
    "activity.event": "Web History",
    "location.point": "Data File",
    "location.visit": "Data File",
    "location.trip": "Data File",
    "payment.transaction": "Data File",
    "account.login": "Log",
    "account.device": "Log",
    "account.info": "Contacts",
    "account.credential": "Data File",   # keychain items (analyser/ingest/logical/vendor_dumps.py; secrets masked)
    "note": "Text",
    "maps.place": "Data File",
    "youtube.comment": "Web History",
    "youtube.subscription": "Web History",
    "fit.daily": "Data File",
    "drive.metadata": "Data File",
    "photos.metadata": "Picture",
    "takeout.archive": "Data File",
    # Windows artifacts (analyser/extract/parsers/windows)
    "win.system": "Data File",
    "win.user": "Data File",
    "win.usb": "Log",
    "win.mounted_device": "Data File",
    "win.mountpoint": "Data File",
    "win.network.interface": "Data File",
    "win.network.profile": "Log",
    "win.program.installed": "Executable",
    "win.autorun": "Executable",
    "win.bam": "Executable",
    "win.userassist": "Executable",
    "win.amcache": "Executable",
    "win.prefetch": "Executable",
    "win.srum.app": "Executable",
    "win.srum.network": "Log",
    "win.mru": "Data File",
    "win.typed_url": "Web History",
    "win.shellbag": "Data File",
    "win.lnk": "Data File",
    "win.jumplist": "Data File",
    "win.recycle": "Data File",
    "win.usn": "Log",
    "win.event": "Log",
    "win.evtx.record": "Log",
    # account data exports of social / messaging platforms (analyser/extract/parsers/socials)
    "social.account": "Contacts",
    "social.connection": "Contacts",
    "social.group": "Chat",
    "social.post": "Web History",
    "social.comment": "Web History",
    "social.search": "Web History",
    "social.record": "Data File",
    # --- mobile-ios --- (analyser/extract/parsers/mobile/ios; phone.* categories = the UFDR parser's, shared with
    # the Android decoders)
    "phone.call": "Log",
    "phone.app": "Executable",
    "phone.wifi": "Log",
    "phone.account": "Contacts",
    "phone.event": "Log",
    "app.usage": "Log",
    "app.notification": "Log",
    "device.state": "Log",
    # --- end mobile-ios ---
    # --- ntfs-history --- (analyser/extract/parsers/windows/ntfs_history.py; USN records stay "win.usn")
    "fs.logfile": "Log",
    "fs.i30_slack": "Data File",
    # --- end ntfs-history ---
    # --- mobile-android --- (analyser/extract/parsers/mobile/android)
    "finance.transaction": "Financial",
    "finance.account": "Financial",
    "device.bluetooth": "Log",
    "phone.email": "Email",
    "phone.record": "Data File",
    # --- end mobile-android ---
    # --- mobile-containers --- (analyser/ingest/logical: CLBX / UFD / iTunes backup / ADB backup / FFS dumps)
    "device.info": "Data File",
    # --- end mobile-containers ---
    # --- mobile-plumbing --- (analyser/extract/sqlite_sidecars.py: records recovered from -wal / -journal / free pages)
    "db.recovered_record": "Database",
    # --- end mobile-plumbing ---
    # --- tally --- (analyser/extract/parsers/tally.py: Tally ERP 9 / TallyPrime XML exports)
    "finance.voucher": "Financial",
    "finance.ledger": "Financial",
    # --- end tally ---
    # --- os-artifacts --- (analyser/extract/parsers/windows/{shimcache,activities,tasks,defender,remote_access,wmi,
    # usbextra,pshistory}.py, analyser/extract/parsers/macos/*, analyser/extract/parsers/linux/*)
    "win.shimcache": "Executable",
    "win.activity": "Log",
    "win.task": "Executable",
    "win.defender": "Log",
    "win.remote_access": "Log",
    "win.wmi": "Executable",
    "win.powershell_history": "Log",
    "win.setupapi": "Log",
    "shell.command": "Log",
    "os.log": "Log",
    "os.logon": "Log",
    "os.event": "Log",
    "persistence.task": "Executable",
    "persistence.autostart": "Executable",
    "remote.ssh": "Data File",
    "program.install": "Executable",
    "fs.event": "Log",
    "privacy.permission": "Data File",
    "user.recent_item": "Data File",
    # --- end os-artifacts ---
    # --- media-artifacts --- (analyser/extract/parsers/media_artifacts, parsers/browser_cache,
    # parsers/windows/media_mru.py; analyser/features/media_artifacts.py; docs/validation/media-artifacts.md)
    "media.thumbnail": "Picture",         # thumbnail cache entry (thumbcache / Thumbs.db / Quick Look)
    "media.live_photo": "Picture",        # Apple Live Photo still + movie pair (derived at ingest finalise)
    "media.motion_photo": "Picture",      # Samsung / Google Motion Photo (JPEG with embedded MP4)
    "media.played": "Video",              # media-player history (VLC, WMP, MPC-HC/BE, PotPlayer, RealPlayer)
    "web.cache_object": "Web History",    # object present in a browser cache (never "viewed")
    "web.video_fragment": "Video",        # grouped cached web-video pieces (derived)
    # --- end media-artifacts ---
    # --- document-artifacts --- (analyser/extract/parsers/documents, parsers/windows/docmru.py;
    # docs/validation/document-artifacts.md)
    "document.note": "Text",            # Sticky Notes (plum.sqlite / StickyNotes.snt)
    "document.unsaved": "Text",         # unsaved buffers / recovered documents (Notepad TabState, Notepad++ backup,
                                        # Office AutoRecover / UnsavedFiles)
    "document.recent": "Data File",     # recent / opened documents (WordPad, Paint, Acrobat, Foxit, LibreOffice,
                                        # Notepad++, Office Reading Locations ...)
    "document.owner_file": "Data File", # Office ~$ owner files (who had a document open)
    "document.cloud": "Data File",      # Google Docs offline / Drive for desktop documents, Office upload cache
    # --- end document-artifacts ---
    # --- crypto-credentials --- (analyser/extract/parsers/windows/{credentials,recovery_keys,dpapi}.py,
    # analyser/extract/parsers/macos/keychain.py, analyser/features/crypto_credentials.py; secrets masked by
    # default per the include_secrets processing option)
    "crypto.recovery_key": "Encrypted",        # BitLocker recovery keys / .BEK startup keys found in the evidence
    "crypto.credential": "Data File",          # Credential Manager / Vault / keychain / Chromium os_crypt key
    "crypto.dpapi_masterkey": "Data File",     # DPAPI master key (locator for the decryption action)
    "crypto.wifi": "Log",                      # Wi-Fi profile (SSID / auth / key metadata)
    "crypto.browser_login": "Web History",     # Chromium saved login (origin / username / dates)
    "crypto.tool": "Executable",               # encryption / anti-forensics tool presence or execution
    # --- end crypto-credentials ---
    # --- remote-access --- (parsers: analyser/extract/parsers/remote/*, parsers/mobile/{android,ios}/remote_apps.py;
    # correlation: analyser/features/remote_access.py; docs/validation/remote-access.md)
    "remote.session": "Log",              # one remote-control session (AnyDesk, TeamViewer, RDP, AirDroid, ...)
    "remote.file_transfer": "Log",        # one file sent / received through a remote tool (inferred=true for RDP)
    "remote.tool": "Executable",          # presence / installation / configuration of a remote tool
    # --- end remote-access ---
}

ENTITY_TYPES = ["email", "phone", "url", "domain", "ip", "iban", "card", "btc", "eth", "person",
                # names (analyser/extract/names.py)
                "org", "place",
                # Indian identifiers (analyser/extract/pii_in.py)
                "aadhaar", "aadhaar_vid", "pan", "gstin", "tan", "cin", "ifsc", "upi", "bank_account", "passport",
                "voter_id", "driving_licence", "vehicle", "pincode", "imei"]
