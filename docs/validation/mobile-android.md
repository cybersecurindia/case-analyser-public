# Android app decoders - validation notes

Code: `analyser/extract/parsers/mobile/android/` (registered in the mobile registry; SQLite decoders run before the
socials / generic phone-DB parsers, file decoders from `analyse._mobile_file`). Tests: `tests/test_mobile_android.py`,
`tests/test_mobile_android_system.py`, `tests/test_mobile_android_apps.py`.

**Every decoder below is validated on SYNTHETIC fixtures only** (schemas recreated from AOSP public contracts and
ALEAPP schema notes). None has yet been run against a real device extraction by this project. Before court use,
validate each on a reference image (e.g. Joshua Hickman's public Android images) and record app versions here.

| Decoder name (`mobile_apps`) | Input | Output | Schema assumed / notes |
|---|---|---|---|
| `whatsapp` | msgstore.db (modern `message`/`chat`/`jid` and legacy `messages`), WhatsApp + Business (`com.whatsapp.w4b` path hint) | chat.message, media.gps, phone.call, social.group, finance.transaction (WhatsApp Pay) | media path/mime/hash, quoted replies, revoked (message_revoked / type 15), forwarded, reactions, system actions, jid_map LID->phone, group participants + rank. message_type / action / call_result labels are community knowledge (raw kept). Owner's own number is not in msgstore. |
| `whatsapp_contacts` | wa.db wa_contacts (+ wa_vnames) | contact | @newsletter / status@broadcast rows skipped (counted). |
| `whatsapp_backup` (file) | msgstore*.db.crypt12/14/15 | as `whatsapp` + meta (integrity, key source, decrypted SHA-256) | Keys from case password list: device `key` file as hex/base64 (crypt12/14), 64-hex root key (crypt15, HKDF "backup encryption"), Java-serialised key file. Key accepted only if it inflates to a SQLite header; GCM tag + MD5 trailer verified and reported. No key -> status note. Tested with synthetic encryptions only. |
| `android_sms` | mmssms.db sms + pdu/part/addr | chat.message (SMS + MMS), finance.transaction | type/msg_box per AOSP; drafts not counted as comms; OEM `deleted` column honoured. |
| (in `android_sms`) bank / UPI SMS | incoming SMS from alphanumeric headers | finance.transaction | Conservative regexes (`_finance.py`): amount + past-tense debit/credit verb + account/card/VPA/ref; OTP, reminders, collect requests, promotions excluded; numeric senders skipped (counted). Tested on 7 synthesised formats (SBI, HDFC, ICICI, Axis, Kotak, NEFT credit, card spend) and 7 negatives. Real-world recall unknown. `finance.from_messages()` can be reused for other SMS sources (iOS sms.db, UFDR) - not wired. |
| `android_contacts` | contacts2.db | contact (aggregated per contact_id; deleted flag; linked messenger apps), phone.call (legacy `calls`) | |
| `android_calllog` | calllog.db `calls` | phone.call | Requires number/date/duration/type + >=2 Android-only columns (a generic `calls` table is not claimed). |
| `android_accounts` | accounts_ce.db / accounts_de.db | phone.account, phone.event (debug_table) | Passwords / tokens never copied (presence only). |
| `android_packages` / `android_packages_list` (file) | packages.xml (text or ABX), packages.list | phone.app | it/ut/ft hex epoch ms. packages.list needs the path hint. |
| `android_wifi` (file) | WifiConfigStore.xml (text/ABX), SoftAp, wpa_supplicant.conf | phone.wifi | PSK reported as stored. CreationTime has no year (text kept). |
| `android_usagestats` (file) | usagestats XML / protobuf v1 / obfuscated v2 | app.usage | Path hint `/usagestats/` required for protobuf; times = file-name begin + offset. v2 package tokens NOT resolved (needs `mappings`). |
| `android_notifications` (file) | notification_history protobuf (Android 11+) | app.notification | Path hint required. |
| `android_bluetooth` (file) | bt_config.conf | device.bluetooth | Link keys never copied. |
| `telegram` | cache4.db | chat.message, media.gps, contact | TL decode best effort: text via date anchor, from_id, media constructor table, trailing media path. Service actions not named. Names from lower-cased search names. |
| `instagram`, `messenger`, `messenger_msys` | direct.db, threads_db2, msys_database_* | chat.message, phone.call, contact | Direction only when the owner id is in the same DB. |
| `truecaller` | tc.db history / raw_contact | phone.call (no direction inferred), contact (spam names) | |
| `gmail` | bigTopDataDB.* item_messages | phone.email (metadata + stripped body) | Field positions undocumented (ALEAPP); address roles not established. |
| `google_maps`, `google_maps_storage`, `google_maps_searches` (file) | gmm_myplaces.db, gmm_storage.db, new_recent_history_cache_search.cs | maps.place, web.search | |
| `phonepe`, `paytm`, `google_pay` | phonepe_core, passbook.db, conversation/data.db | finance.transaction, finance.account | Field maps from single-device ALEAPP contributions. BHIM: no public schema - not decoded. |

Chrome for Android `History` is decoded by `parsers/browser.py` (urls + visits), which runs before the mobile hook.

Not covered: Signal (handled elsewhere), Google Messages RCS (bugle_db), Samsung-specific stores, deleted-record
recovery (WAL/freelist - plumbing), encrypted PhonePe `mdb` store.
