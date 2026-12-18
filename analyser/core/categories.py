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
}

ENTITY_TYPES = ["email", "phone", "url", "domain", "ip", "iban", "card", "btc", "eth", "person",
                # names (analyser/extract/names.py)
                "org", "place",
                # Indian identifiers (analyser/extract/pii_in.py)
                "aadhaar", "aadhaar_vid", "pan", "gstin", "tan", "cin", "ifsc", "upi", "bank_account", "passport",
                "voter_id", "driving_licence", "vehicle", "pincode", "imei"]
