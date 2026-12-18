# iOS app decoders (analyser/extract/parsers/mobile/ios)

Scope: structure-matched decoders for databases and files of a full file-system iOS extraction. They register with
the mobile registry (`analyser/extract/parsers/mobile/__init__.py`) and run from `analyse()` (SQLite hook before the
socials / generic phone-database parsers; file hook for SEGB and property lists; see `mobile-plumbing.md`).

Tests: `tests/test_mobile_ios.py` - **synthetic data only**. Every database / file is built in the test with Python's
`sqlite3`, `plistlib`, `gzip` and a protobuf writer, following the published schemas (iLEAPP, MIT, used as schema
reference only). Fictional names, test phone numbers, example.com / example.org URLs. No decoder in this document has
been run against a real device image yet; see "Needs real-device validation" below.

Messages / iMessage (`sms.db`, `chat.db`) are NOT decoded here: `analyser/extract/parsers/socials/imessage.py` owns
them (a test checks that no iOS decoder claims an `sms.db` schema).

## Common rules

* Matching is by table + column signature; the path is only used as a hint (WhatsApp Business vs WhatsApp, Biome
  stream name). Every optional column is selected through `pick()` (NULL when the column is absent), so schema drift
  between iOS / app versions does not raise. Any exception inside a decoder is caught by the registry and reported as
  `decoder_error` in the item meta.
* Locator: `mobile:ios:<store>:table=<TABLE>;pk=<Z_PK>` (or `segb;offset=<n>`, `plist;network=<ssid>`), so every
  artifact points at the exact row / record of the source file. `data.app` (the app the record belongs to, e.g.
  WhatsApp for a CallKit call in CallHistory) and `data.platform = "ios"` on every artifact.
* Times: Cocoa / Mac absolute time (seconds since 2001-01-01 UTC; values > 1e14 are treated as nanoseconds; 0 /
  NULL / `NSDate.distantFuture` = no time). `ts` = UTC epoch; `data.ts_raw` keeps the stored value,
  `data.time_basis = "utc"`. Legacy `call_history.db` uses Unix seconds. Plist dates (Wi-Fi) are UTC.
* Comms edges: calls (`channel: call`) and WhatsApp messages (`channel: chat`, group fan-out via `comm_fanout`). The
  device owner is `(device owner)` as in the other phone parsers. interactionC rows do not create edges (they
  corroborate communications already present in the app databases).

## Decoders

| Decoder | Source (typical path) | Tables / structure | Artifacts |
|---|---|---|---|
| `ios.callhistory` | CallHistory.storedata (`/private/var/mobile/Library/CallHistoryDB/`); legacy call_history.db | ZCALLRECORD (+ ZHANDLE / Z_nREMOTEPARTICIPANTHANDLES for group / FaceTime participants); legacy `call` | `phone.call` (direction out / in / missed, duration, service provider -> app: Phone, FaceTime, WhatsApp, Telegram ... via CallKit, call type, country code, participants), comms |
| `ios.addressbook` | AddressBook.sqlitedb (`/private/var/mobile/Library/AddressBook/`) | ABPerson, ABMultiValue (+Label / Entry / EntryKey), ABGroup(Members), ABStore.MeIdentifier | `contact` (phones, e-mails, postal address, IM, URLs, related names, groups, birthday, owner card flag) |
| `ios.whatsapp` | ChatStorage.sqlite (WhatsApp shared app-group container) | ZWACHATSESSION, ZWAMESSAGE, ZWAGROUPMEMBER, ZWAMEDIAITEM, ZWAPROFILEPUSHNAME | `chat.message` (sender, chat, direction, message type, local media path `attachment` + `attachment_container_path` = `Message/<ZMEDIALOCALPATH>`, lat/lon of location messages, deleted-by-sender flag), `media.gps` per location message, comms |
| `ios.whatsapp.contacts` | ContactsV2.sqlite | ZWAADDRESSBOOKCONTACT | `contact` (WhatsApp id, about text + time) |
| `ios.whatsapp.calls` | CallHistory.sqlite (WhatsApp container) | ZWACDCALLEVENT, ZWACDCALLEVENTPARTICIPANT, ZWAAGGREGATECALLEVENT | `phone.call`, comms |
| `ios.knowledgec` | knowledgeC.db (`/private/var/mobile/Library/CoreDuet/Knowledge/`) | ZOBJECT + ZSOURCE + ZSTRUCTUREDMETADATA (all metadata columns read generically) | `app.usage` (/app/inFocus, /app/usage, /app/activity, /app/webUsage, /app/intents, /media/nowPlaying ...), `app.notification` (/notification/usage), `device.state` (/device/isLocked, /display/isBacklit, /device/isPluggedIn, /device/batteryPercentage, /settings/doNotDisturb ...), `web.visit` (/safari/history), `phone.event` for every other stream (capped at max(1000, limit/4) rows so they cannot crowd out the normalised streams; skipped count in meta) |
| `ios.interactionc` | interactionC.db (`/private/var/mobile/Library/CoreDuet/People/`) | ZINTERACTIONS + ZCONTACTS (sender) | `phone.event` (`event_kind: contact_interaction`; bundle id, raw direction / mechanism, recipient count, group name) |
| `ios.biome` (file) | Biome SEGB files (`.../Biome/streams/{public,restricted}/<Stream>/{local,remote/<dev>}/<n>`) | SEGB v1 (magic at 52) and v2 (magic at 0 + trailer); payload protobuf decoded generically, raw hex kept | `app.usage` (App.InFocus / AppLaunch, App.WebUsage), `app.notification` (Notification.Usage), `device.state` (Backlight), `phone.event` (any other stream: decoded field tree). Deleted SEGB records kept with `segb_state: deleted`; CRC result in `crc_ok` |
| `ios.routined` | Cache.sqlite / Local.sqlite / Cloud-V2.sqlite (`.../Caches/com.apple.routined/`) | ZRTCLLOCATIONMO, ZRTVISITMO, ZRTLEARNEDLOCATIONOFINTERESTVISITMO, ZRTLEARNEDVISITMO (+ place / map item / address) | `media.gps` (`location_kind`: fix, visit, significant_visit, learned_visit; accuracy, entry / exit, place name, address) |
| `ios.photos` | Photos.sqlite (`/private/var/mobile/Media/PhotoData/`) | ZASSET (iOS 14+) / ZGENERICASSET (11-13), ZADDITIONALASSETATTRIBUTES | `media.gps` for geotagged assets (ZLATITUDE/ZLONGITUDE, -180 = none), `photos.metadata` for the rest; filename, `/private/var/mobile/Media/<dir>/<file>`, created / modified / added, trashed (Recently Deleted) + trashed time, hidden, favourite, original filename, time zone |
| `ios.consolidated` | consolidated.db (iOS 4, legacy) | CellLocation, WifiLocation | `media.gps` |
| `ios.safari` | History.db (`/private/var/mobile/Library/Safari/`) | history_items, history_visits, history_tombstones | `web.visit` (title, URL, visit count, origin this device / iCloud-synced, redirect ids); tombstones as `web.visit` with `history_cleared: true`, no visit time |
| `ios.notes` / `ios.notes.legacy` | NoteStore.sqlite; legacy notes.sqlite | ZICCLOUDSYNCINGOBJECT + ZICNOTEDATA (gzip + protobuf body: field 2 -> 3 -> 2); ZNOTE + ZNOTEBODY | `note` (title, full text, folder, created / modified, locked notes listed with `encrypted: true` and no body, marked-for-deletion) |
| `ios.screentime` | RMAdminStore-Local.sqlite / -Cloud.sqlite | ZUSAGEBLOCK, ZUSAGECATEGORY, ZUSAGETIMEDITEM, ZUSAGECOUNTEDITEM, ZUSAGE -> ZCOREUSER / ZCOREDEVICE | `app.usage` (`screen_time`: seconds per app / web domain per hour block; `screen_time_counts`: pickups, notifications), with the user / device the block belongs to |
| `ios.applicationstate` | applicationState.db (`/private/var/mobile/Library/FrontBoard/`) | application_identifier_tab, key_tab, kvs; compatibilityInfo NSKeyedArchiver | `phone.app` (bundle id, bundle path, sandbox / data container path) |
| `ios.datausage` | DataUsage.sqlite (`/private/var/wireless/Library/Databases/`) | ZPROCESS, ZLIVEUSAGE (ZKIND 257 skipped as in iLEAPP) | `app.usage` (`network`: Wi-Fi / cellular bytes in / out per process) |
| `ios.accounts` | Accounts3.sqlite (`/private/var/mobile/Library/Accounts/`) | ZACCOUNT, ZACCOUNTTYPE | `phone.account` |
| `ios.wifi` (file) | com.apple.wifi.plist (<= iOS 13), com.apple.wifi.known-networks.plist (iOS 14+) | "List of known networks"; `wifi.network.ssid.*` dicts | `phone.wifi` (SSID, BSSID, last joined / added / updated, joined by user / system, security, captive portal, BSS list) |

New artifact types (block `# --- mobile-ios ---` in `analyser/core/categories.py`): `app.usage`, `app.notification`,
`device.state`; and the existing UFDR types `phone.call`, `phone.app`, `phone.wifi`, `phone.account`, `phone.event`
are now registered centrally with the UFDR parser's categories (shared with the Android decoders).
Locations: `media.gps` artifacts from these decoders use `mobile:ios:` locators, so the Locations page lists them
under source `other`.

## Schemas assumed / interpretation notes

* CallHistory: `ZORIGINATED = 1` outgoing; incoming with `ZANSWERED = 0` reported as missed (includes rejected /
  declined calls - `ZDISCONNECTED_CAUSE` is kept raw because its meaning differs per CallKit provider).
  `ZCALLTYPE`: 1 phone, 8 FaceTime video, 16 FaceTime audio, 0 third-party app (CallKit).
* WhatsApp: `ZMESSAGETYPE` labels (0 text, 1 image, 2 video, 3 audio, 4 contact, 5 location, 6 group event, 7 link,
  8 document, 10 system / call, 11 gif, 14 deleted, 15 sticker, 46 poll) are the community reading; the raw value is
  kept in `message_type_raw`. Group sender = ZWAGROUPMEMBER.ZMEMBERJID. Types 6 / 10 create no comms edge.
  WhatsApp call direction: ZWAAGGREGATECALLEVENT.ZINCOMING when present, else group creator vs participants.
* KnowledgeC: `/app/webUsage` and `/app/inFocus` bundle id = ZVALUESTRING (iLEAPP); `ZSOURCE.ZDEVICEID` set ->
  `synced_from_other_device` (event recorded on a paired device); `ZSECONDSFROMGMT` kept as `utc_offset_s`.
* Biome field numbers: App.InFocus 3 = starting, 4 = time, 6 = bundle id (iLEAPP biomeInfocus.py);
  Notification.Usage per iLEAPP biomeNotificationUsage.py; App.WebUsage / Backlight per iLEAPP. Without a logical
  path the stream is unknown; only App.InFocus is then recognised by its field shape (marked "inferred").
* Photos: `ZTRASHEDSTATE = 1` = in Recently Deleted; assets purged from the library are not in Photos.sqlite.
* Notes: only the plain text of the note body is decoded (no formatting / attachments content); attachment
  placeholders (U+FFFC) become `[attachment]`.

## Needs real-device validation (not yet done)

All decoders above are validated on synthetic fixtures only. Before court use, run each against reference images
(e.g. public iOS test images used by the DFIR community) and compare with a second tool:
1. CallHistory direction / missed logic for third-party CallKit providers (WhatsApp, Telegram, Signal).
2. WhatsApp iOS: message type map on current app versions; `@lid` JIDs (newer WhatsApp hides phone numbers -
   LID.sqlite mapping is NOT implemented); media path resolution against the extracted `Message/Media` tree.
3. KnowledgeC metadata column names on iOS 15-17 (streams are fewer since Biome took over in iOS 16).
4. Biome: SEGB v2 trailer handling on files with reused / stale entries; field maps for Notification.Usage and
   App.WebUsage on iOS 17 / 18; remote (synced) streams.
5. routined: Local.sqlite / Cloud-V2.sqlite join variants on iOS 17 / 18.
6. Photos.sqlite: ZASSET column renames on iOS 17 / 18 (e.g. ZTRASHEDSTATE semantics, hidden / shared library).
7. NoteStore protobuf on iOS 17+ (body layout), password-protected notes (decryption not implemented).
8. applicationState.db compatibilityInfo variants (plain plist vs NSKeyedArchiver).
9. Timestamps: check ts against the device's own display for a few records per store.

Not implemented: deleted-record recovery inside these databases (freelist / WAL carving is handled, where it is, by
the shared SQLite sidecar machinery, not by these decoders), AddressBookImages, iMessage (owned by socials),
encrypted stores (keychain-protected), LID.sqlite, Safari tabs / bookmarks, Health, Maps history.
