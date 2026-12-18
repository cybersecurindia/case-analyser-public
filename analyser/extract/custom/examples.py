"""Ready-made EXAMPLE definitions shipped in the shared library (seeded once into <data_dir>/custom_artifacts/).

They are starting points, not validated parsers: app schemas change between versions, so an examiner must check a
definition against the actual data (live test) before relying on it. All are disabled for automatic use at ingest
until an examiner enables them; "Run on case" can use them at any time.
"""
from __future__ import annotations

AUTHOR = "Case Analyser (example)"
CREATED = "2026-12-01T00:00:00Z"
NOTE = ("EXAMPLE definition shipped with Case Analyser. Verify it against your data with the live test before "
        "relying on it; app schemas differ between versions.")

_UPI_VPA = r"(?:(?=.*?\b(?P<vpa>[a-z0-9][a-z0-9.\-_]{1,63}@[a-z][a-z0-9]{1,31})(?![\w@]|\.\w)))?"
_UPI_REF = (r"(?:(?=.*?(?:UPI\s*(?:Ref(?:erence)?)?\s*(?:No\.?|#)?|Ref(?:erence)?\s*(?:No\.?|#)?|RRN|txn\s*id)"
            r"\s*[:#\-]?\s*(?P<ref>\d{12})\b))?")
_UPI_HINT = r"(?=.*?\b(?:UPI|VPA)\b|.*?[a-z0-9.\-_]{2,}@[a-z][a-z0-9]{1,31}(?![\w@]|\.\w))"
_UPI_AMT = r"(?=.*?(?:Rs\.?|INR|\u20b9)\s?(?P<amount>\d[\d,]*(?:\.\d{1,2})?))"
_UPI_ACC = r"(?:(?=.*?\b(?:a/c|acct|account|ac)\.?\s*(?:no\.?\s*)?(?P<account>[x*]*\d{3,6})\b))?"
_UPI_DATE = r"(?:(?=.*?\b(?P<date>\d{1,2}[-/.](?:\d{1,2}|[a-z]{3})[-/.]\d{2,4}|\d{1,2}[a-z]{3}\d{2,4})\b))?"

_UPI_FIELDS = [
    {"name": "amount", "source": "amount", "type": "float", "label": "Amount (INR)"},
    {"name": "account", "source": "account", "type": "text", "label": "Account (masked)"},
    {"name": "vpa", "source": "vpa", "type": "text", "entity": "upi", "label": "Counterparty VPA"},
    {"name": "upi_ref", "source": "ref", "type": "text", "label": "UPI reference (RRN)"},
    {"name": "date_text", "source": "date", "type": "text", "label": "Date as written in the SMS"},
]

EXAMPLES: list[dict] = [
    {
        "id": "example-signal-desktop",
        "name": "Signal Desktop messages (example, schema subset)",
        "description": NOTE + " Signal Desktop's db.sqlite is SQLCipher-encrypted: run this on a decrypted copy "
                               "(the key is in config.json / the OS keychain). Only a subset of the schema is used: "
                               "messages(conversationId, type, body, sent_at, source) and "
                               "conversations(id, e164, name, profileName).",
        "kind": "sqlite",
        "match": {"name": ["db.sqlite", "*signal*.sqlite", "*signal*.db"], "tables": ["messages", "conversations"],
                  "columns": {"messages": ["conversationId", "type", "body", "sent_at"]}},
        "outputs": [
            {"name": "messages", "artifact_type": "custom.signal.message", "category": "Chat",
             "sql": "SELECT m.rowid AS _rowid, m.id, m.type, m.body, m.sent_at, m.received_at, m.source,\n"
                    "       COALESCE(c.name, c.profileName, c.e164, m.conversationId) AS conversation,\n"
                    "       CASE WHEN m.type = 'outgoing' THEN c.e164 ELSE COALESCE(m.source, c.e164) END AS party\n"
                    "FROM messages m LEFT JOIN conversations c ON c.id = m.conversationId\n"
                    "WHERE m.type IN ('incoming', 'outgoing')\nORDER BY m.sent_at",
             "fields": [
                 {"name": "sent", "source": "sent_at", "type": "timestamp", "preset": "unix_ms"},
                 {"name": "received", "source": "received_at", "type": "timestamp", "preset": "unix_ms"},
                 {"name": "direction", "source": "type", "type": "text"},
                 {"name": "party", "source": "party", "type": "text", "entity": "phone"},
                 {"name": "conversation", "source": "conversation", "type": "text"},
                 {"name": "body", "source": "body", "type": "text", "entity": "auto"},
                 {"name": "message_id", "source": "id", "type": "text"}],
             "title": "{direction} · {conversation}: {body}", "ts_field": "sent",
             "comms": {"channel": "chat", "party": "party", "direction_field": "direction", "outgoing": ["outgoing"],
                       "chat": "conversation", "text": "body", "conversation": True}},
            {"name": "conversations", "artifact_type": "custom.signal.conversation", "category": "Contacts",
             "sql": "SELECT rowid AS _rowid, id, e164, name, profileName, type FROM conversations",
             "fields": [
                 {"name": "name", "source": "name", "type": "text"},
                 {"name": "profile_name", "source": "profileName", "type": "text"},
                 {"name": "phone", "source": "e164", "type": "text", "entity": "phone"},
                 {"name": "conversation_type", "source": "type", "type": "text"},
                 {"name": "conversation_id", "source": "id", "type": "text"}],
             "title": "{name} {phone} ({conversation_type})"},
        ],
    },
    {
        "id": "example-sms-backup-restore-xml",
        "name": "SMS Backup & Restore XML (example)",
        "description": NOTE + " Format written by the Android app 'SMS Backup & Restore': <smses><sms address=… "
                               "date=(ms) type=(1 received, 2 sent) body=… contact_name=…/></smses>. "
                               "MMS parts are not parsed by this example.",
        "kind": "xml",
        "match": {"name": ["sms-*.xml", "*.xml"], "root": "smses"},
        "outputs": [
            {"name": "sms", "artifact_type": "custom.sms_backup.sms", "category": "Chat", "xpath": "./sms",
             "fields": [
                 {"name": "address", "source": "@address", "type": "text", "entity": "phone"},
                 {"name": "date", "source": "@date", "type": "timestamp", "preset": "unix_ms"},
                 {"name": "type", "source": "@type", "type": "int"},
                 {"name": "body", "source": "@body", "type": "text", "entity": "auto"},
                 {"name": "contact_name", "source": "@contact_name", "type": "text"},
                 {"name": "read", "source": "@read", "type": "bool"}],
             "title": "{contact_name} {address}: {body}", "ts_field": "date",
             "comms": {"channel": "sms", "party": "address", "direction_field": "type", "outgoing": ["2"],
                       "text": "body", "conversation": True}},
        ],
    },
    {
        "id": "example-android-calllog",
        "name": "Android call log (calllog.db, example)",
        "description": NOTE + " Android call log provider: calls(number, date ms, duration s, type). Types: 1 incoming, "
                               "2 outgoing, 3 missed, 4 voicemail, 5 rejected, 6 blocked. Older Androids keep the "
                               "same table in contacts2.db.",
        "kind": "sqlite",
        "match": {"name": ["calllog.db", "contacts2.db"], "tables": ["calls"],
                  "columns": {"calls": ["number", "date", "duration", "type"]}},
        "outputs": [
            {"name": "calls", "artifact_type": "custom.android.call", "category": "Contacts",
             "sql": "SELECT _id AS _rowid, number, date, duration, type,\n"
                    "       CASE type WHEN 1 THEN 'incoming' WHEN 2 THEN 'outgoing' WHEN 3 THEN 'missed'\n"
                    "                 WHEN 4 THEN 'voicemail' WHEN 5 THEN 'rejected' WHEN 6 THEN 'blocked'\n"
                    "                 ELSE 'type ' || type END AS direction,\n"
                    "       name, geocoded_location\nFROM calls ORDER BY date",
             "fields": [
                 {"name": "number", "source": "number", "type": "text", "entity": "phone"},
                 {"name": "date", "source": "date", "type": "timestamp", "preset": "unix_ms"},
                 {"name": "duration_s", "source": "duration", "type": "int"},
                 {"name": "direction", "source": "direction", "type": "text"},
                 {"name": "name", "source": "name", "type": "text"},
                 {"name": "location", "source": "geocoded_location", "type": "text"}],
             "title": "{direction} call {name} {number} ({duration_s} s)", "ts_field": "date",
             "comms": {"channel": "call", "party": "number", "direction_field": "direction",
                       "outgoing": ["outgoing"]}},
        ],
    },
    {
        "id": "example-callerid-contacts",
        "name": "Caller-ID app contacts cache (Truecaller-like, generic example)",
        "description": NOTE + " GENERIC layout of a caller-ID / spam-lookup app cache: contacts(name, phone, email, "
                               "spam_score, tag, updated_at ms). Real apps (e.g. Truecaller) use different, "
                               "version-specific tables: copy this definition and adapt the SQL and column names.",
        "kind": "sqlite",
        "match": {"name": ["*callerid*.db", "*truecaller*.db", "tc*.db"], "tables": ["contacts"],
                  "columns": {"contacts": ["name", "phone"]}},
        "outputs": [
            {"name": "contacts", "artifact_type": "custom.callerid.contact", "category": "Contacts",
             "sql": "SELECT rowid AS _rowid, * FROM contacts",
             "fields": [
                 {"name": "name", "source": "name", "type": "text"},
                 {"name": "phone", "source": "phone", "type": "text", "entity": "phone"},
                 {"name": "email", "source": "email", "type": "text", "entity": "email"},
                 {"name": "spam_score", "source": "spam_score", "type": "int"},
                 {"name": "tag", "source": "tag", "type": "text"},
                 {"name": "updated", "source": "updated_at", "type": "timestamp", "preset": "unix_ms"}],
             "title": "{name} {phone} {tag}", "ts_field": "updated"},
        ],
    },
    {
        "id": "example-upi-sms",
        "name": "UPI transaction SMS (Indian bank templates, example)",
        "description": NOTE + " Finds UPI debit / credit alerts in SMS exports (text, CSV or XML, one message per "
                               "line): amount, masked account, counterparty VPA, 12-digit UPI reference (RRN) and the "
                               "date as written. Bank wording varies; fields are found in any order. The date is kept "
                               "as text because banks use different day/month formats.",
        "kind": "regex",
        "match": {"name": ["*.txt", "*.csv", "*.xml", "*.log"],
                  "content": r"\b(UPI|VPA)\b|@ok(?:axis|hdfcbank|icici|sbi)\b|@(?:ybl|paytm|ibl|axl|upi)\b"},
        "outputs": [
            {"name": "debit", "artifact_type": "custom.upi.debit", "category": "Data File", "mode": "line",
             "flags": "i",
             "pattern": r"^(?=.*?\b(?:debited|sent|paid|withdrawn)\b)" + _UPI_HINT + _UPI_AMT + _UPI_ACC
                        + _UPI_VPA + _UPI_REF + _UPI_DATE,
             "fields": _UPI_FIELDS,
             "title": "UPI debit \u20b9{amount} from {account} to {vpa} (ref {upi_ref})"},
            {"name": "credit", "artifact_type": "custom.upi.credit", "category": "Data File", "mode": "line",
             "flags": "i",
             "pattern": r"^(?=.*?\b(?:credited\s+(?:to|in(?:to)?)\s+(?:your\s+)?(?:a/c|acct|account|ac)|received)\b)"
                        r"(?!.*?\bdebited\b)" + _UPI_HINT + _UPI_AMT + _UPI_ACC + _UPI_VPA + _UPI_REF
                        + _UPI_DATE,
             "fields": _UPI_FIELDS,
             "title": "UPI credit \u20b9{amount} to {account} from {vpa} (ref {upi_ref})"},
        ],
    },
    {
        "id": "example-generic-app-log",
        "name": "Generic application log (example)",
        "description": NOTE + " Lines such as '2024-03-05 10:15:02,123 ERROR [sync] message' or "
                               "'2024-03-05T10:15:02Z [INFO] message'. Times without an offset are taken as UTC: "
                               "set the timezone of the device that wrote the log if it logged local time.",
        "kind": "regex",
        "match": {"name": ["*.log", "*.log.txt", "*.log.[0-9]"]},
        "outputs": [
            {"name": "events", "artifact_type": "custom.applog.event", "category": "Log", "mode": "line",
             "pattern": r"^(?P<time>\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d{1,6})?(?:Z|[+-]\d{2}:?\d{2})?)\s+"
                        r"\[?(?P<level>TRACE|DEBUG|INFO|WARN|WARNING|ERROR|FATAL|CRITICAL)\]?\s+"
                        r"(?:\[(?P<component>[^\]]{1,80})\]\s+)?(?P<message>.*)$",
             "fields": [
                 {"name": "time", "source": "time", "type": "timestamp", "preset": "iso", "tz": "UTC"},
                 {"name": "level", "source": "level", "type": "text"},
                 {"name": "component", "source": "component", "type": "text"},
                 {"name": "message", "source": "message", "type": "text", "entity": "auto"}],
             "title": "{level} {component} {message}", "ts_field": "time"},
        ],
    },
]


def examples() -> list[dict]:
    import copy
    out = []
    for e in EXAMPLES:
        d = copy.deepcopy(e)
        d.update(version=1, author=AUTHOR, created=CREATED, modified=CREATED, example=True, enabled=False)
        out.append(d)
    return out
