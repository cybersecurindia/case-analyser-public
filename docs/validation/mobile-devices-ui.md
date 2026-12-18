# Devices & apps view (mobile extraction pack — UI)

Route `/examine/cases/<id>/devices` (rail → More views → **Devices & apps**; deliberately not in the View menu).
Backend `analyser/features/devices.py`; UI `web/src/features/devices/`.

## What it shows

| Section | Source artifacts | Notes |
|---|---|---|
| Device cards | `device.info` (container / platform detection), `phone.device` (Cellebrite UFDR) | Model, OS + version, IMEI, serial, phone numbers, owner; **extraction provenance**: extraction type, tool + version, container, acquisition time, examiner, evidence, source record (open / bookmark). An evidence with decoded `mobile:*` records but no device record gets a card marked **Derived** (platform from the locators). |
| Apps | every artifact whose locator starts with `mobile:<platform>:<app>:` | Grouped per evidence + locator prefix: records per artifact type, first / last timestamp, records with `data.recovered` set (breakdown by `recovered_from` / string value, e.g. wal / journal / freelist). "Open artifacts" opens the Artifacts page with `?locator=<prefix>` (new additive filter, see below); each type chip opens `?locator=<prefix>&type=<type>`. |
| Installed apps | `app.installed`, `app.install*`, `app.package*`, `installed.app`, `app.info`, `mobile.app`, `android.package`, `ios.app`, `phone.app` | Grouped by bundle id / package (`bundle_id`, `package`, `package_name`, `identifier`, `app_id`, else `name`). Uninstalled when `deleted` / `uninstalled` / `removed` is true. |
| Usage | `app.usage*`, `app.event`, `app.focus`, `device.state*`, `device.usage`, `screen.state`, `usage.event` | Records per day (per month when the span exceeds 120 days); top apps by foreground time (`duration_s` / `duration` / `seconds` / `foreground_s`, or `duration_ms` / `foreground_ms` / `total_time_ms`), else by events. Device-state records are excluded from "top apps". |
| Financial transactions | `finance.transaction` | Direction (normalised from `direction` / `txn_type` / `dr_cr` / `kind`: debit, dr, debited, sent, paid … / credit, cr, credited, received …; anything else = "not stated"), amount (INR unless `currency`), counterparty (`counterparty_vpa`, `vpa`, `payee_vpa`, `payer_vpa`, `counterparty`, `payee`, `payer`, `merchant`, `counterparty_account`, `beneficiary`), UPI ref (`upi_ref`, `utr`, `rrn`, `ref`, `reference`, `txn_id`), bank, account. "Source SMS" opens the record named by `source_artifact_id` (else the transaction's own source item). Totals per counterparty and debit / credit sums are labelled DERIVED. CSV export `GET …/devices/finance.csv` (same filters; audit `devices.finance_export`; SHA-256 in `X-Content-SHA256`; cells starting with = + - @ are prefixed with `'`). |

All endpoints are SQL aggregates over `artifacts` (no full scans in Python); app / installed / finance lists paginate.

## Shared-file edits (additive)

* `analyser/api/routes/analytics.py` — `GET /cases/{c}/artifacts?locator=<prefix>` (LIKE prefix, wildcards escaped).
* `web/src/pages/Artifacts.tsx` — reads `?locator=`, passes it to the API, shows an "App <prefix>" chip with Clear,
  keeps the filter when a type is picked; the Excel button is hidden while the locator filter is active (the XLSX
  export does not take a locator filter).
* `analyser/features/__init__.py` KNOWN, `web/src/examine/{App.tsx,chrome.tsx,menus.tsx}` (route, More views entry,
  ViewDef excluded from the View menu).

## Validation status

* Validated on **synthetic data only**: `tests/test_devices_feature.py` (API, 3 tests) and `tests/ui/devices.spec.js`
  (31 browser checks, light + dark) on the demo seeded by `tests/ui/devices_seed.py` (invented devices, VPAs, UPI
  references; no real data).
* The field aliases above are an assumption about what the mobile decoders / containers agents write. Once real
  `device.info`, `app.installed`, `app.usage` and `finance.transaction` producers land, check their key names against
  the alias lists (`*_KEYS` in `devices.py`) — unknown keys simply show as "—".
* Apps are grouped per evidence; if one evidence contains two devices, their apps are listed under both cards.
* Needs real-device validation: large extractions (100k+ app records) for response time of `/devices/apps`
  (one GROUP BY over `artifacts` filtered by `locator LIKE 'mobile:%'`; there is no index on `locator`). Synthetic
  benchmark: 300k mobile + 200k other artifacts → `/devices/apps` 1.2 s, `/devices/summary` 1.5 s.
