"""Fixed category taxonomy shared by ingest, API and UI.

items.category holds one of CATEGORY keys. Groups drive the left-hand
category tree in the analyser UI.
"""

GROUPS = [
    ("Communication", ["Email", "Chat", "Contacts", "Calendar"]),
    ("Documents", ["Word Processing", "Spreadsheet", "Presentation", "PDF", "Text", "Web Page"]),
    ("Media", ["Picture", "Video", "Audio"]),
    ("Web & Data", ["Web History", "Database", "Data File", "Log"]),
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
}

ENTITY_TYPES = ["email", "phone", "url", "domain", "ip", "iban", "card", "btc", "eth", "person",
                # names (analyser/extract/names.py)
                "org", "place",
                # Indian identifiers (analyser/extract/pii_in.py)
                "aadhaar", "aadhaar_vid", "pan", "gstin", "tan", "cin", "ifsc", "upi", "bank_account", "passport",
                "voter_id", "driving_licence", "vehicle", "pincode", "imei"]
