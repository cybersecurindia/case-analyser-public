# Case Analyser — HTTP API contract (v1)

Base: `http://127.0.0.1:8765/api`. JSON everywhere. Timestamps in responses: **ISO-8601 UTC strings**
(`"2025-03-04T10:22:31Z"`) or `null`. Sizes in bytes. Errors: `{"detail": "message"}` with 4xx/5xx.
`{c}` = case id (folder slug). Actor for audit = header `X-Examiner` (optional).

## Shared shapes

```ts
ItemSummary = {
  id: number, name: string, vpath: string, ext: string, category: string, mime: string|null,
  size: number|null, mtime: string|null, ctime: string|null, doc_time: string|null,
  custodian: string|null, evidence_id: number, status: string, is_dir: boolean, is_container: boolean,
  archive_depth: number, is_duplicate: boolean, family_id: number|null, parent_id: number|null,
  child_count: number, has_thumb: boolean, ext_mismatch: boolean,
  tags: {id: number, name: string, color: string|null}[],
  email: null | {from: string|null, from_name: string|null, to: string[], subject: string|null, sent_at: string|null, attachment_count: number},
  hit_count?: number,       // keyword-hit count when filtering by keyword list/keyword
  snippet?: string,         // search results only; matched terms wrapped in <mark>…</mark>, everything else HTML-escaped
  score?: number
}
Facet = { value: string, label?: string, count: number }
```

## Cases

| Method | Path | Body / query | Response |
|---|---|---|---|
| GET | `/cases` | | `CaseSummary[]` = `{id, name, description, examiner, created_at, items, bytes}` |
| POST | `/cases` | `{name, description?, examiner?}` | `CaseSummary` |
| GET | `/cases/{c}` | | `CaseSummary & {evidence: Evidence[], running_jobs: Job[]}` |
| GET | `/cases/{c}/overview` | | Overview (below) |

`Evidence = {id, label, source_root, custodian, added_at, status, item_count, total_bytes, manifest_sha256}`

```ts
Overview = {
  totals: {items, files, containers, folders, bytes, emails, artifacts, entities, duplicates, near_dup_groups, tagged},
  by_category: {category, group, count, bytes}[],
  by_status: Facet[],                 // ok / encrypted / corrupt / limit / unsupported / error
  by_custodian: Facet[],
  by_year: {year: number, count: number}[],    // from doc_time else mtime
  top_ext: Facet[],                   // top 15
  top_senders: {address, name, count}[],       // top 10 email senders
  top_entities: {type, value, display, items}[], // top 15 across types (items = distinct items)
  insights: {level: 'info'|'warn'|'alert', title: string, detail: string, action?: {view: string, params: object}}[]
}
```
`insights` are auto-generated highlights, e.g. "12 encrypted items could not be examined" (action → search
filter status=encrypted), "37 files have an extension that does not match content", "Card numbers found in
5 items", "Most active pair: a@x ↔ b@y (124 messages)", "Keyword list 'Drugs' hit 48 items, mostly Chat".

## Evidence & jobs

| Method | Path | Body | Response |
|---|---|---|---|
| POST | `/cases/{c}/evidence` | `{path, label?, custodian?, options?}` (options per ARCHITECTURE.md) | `{evidence_id, job_id}` — 400 if path missing |
| GET | `/cases/{c}/jobs` | | `Job[]` newest first |
| GET | `/cases/{c}/jobs/{id}` | | `Job` |
| POST | `/cases/{c}/jobs/{id}/cancel` | | `Job` |

`Job = {id, kind, status, phase, done, total, message, params, result, started_at, finished_at}`

## Browse

| Method | Path | Query | Response |
|---|---|---|---|
| GET | `/cases/{c}/tree` | `parent_id?` (omit → evidence roots) | `TreeNode[]` = `{id, name, is_dir, is_container, category, size, child_count, status}` folders/containers first, then name |
| GET | `/cases/{c}/categories` | | `{group, categories: {category, count, bytes}[]}[]` (all groups/categories, zero counts included) |

## Search (the analyser's core)

`POST /cases/{c}/search`

```ts
SearchRequest = {
  q?: string,                         // query language below; empty = match all
  filters?: {
    category?: string[], group?: string[], ext?: string[], custodian?: string[], evidence?: number[],
    tag?: number[], status?: string[], mime?: string[],
    entity?: number[],                // entity ids (AND across ids)
    keyword_list?: number[], keyword?: number[],   // items with hits
    date_field?: 'doc_time'|'mtime'|'ctime'|'sent_at',  // default doc_time (fallback mtime)
    date_from?: string, date_to?: string,           // ISO date or datetime
    size_min?: number, size_max?: number,
    in_archive?: boolean, has_text?: boolean, ext_mismatch?: boolean,
    hide_duplicates?: boolean,        // default false
    deleted?: boolean,                // true = only items deleted on the file system (fs_meta.deleted), false = exclude
    listed_only?: boolean,            // true = only listed-only items (meta.processing = 'listed_only'), false = exclude
    family_id?: number, parent_id?: number, thread_id?: number, near_dup_group?: number,
    from?: string[], to?: string[],   // email addresses; several values = OR within the list, from AND to AND participant
    participant?: string[],           // address is the sender OR any recipient
    recipient_fields?: ('to'|'cc'|'bcc')[],   // recipient fields used by to[] / participant[] / recipient facet (default all)
    to_mode?: 'any'|'all',            // 'all' = every listed to[] address must be a recipient (default any)
    merge_identities?: boolean,       // expand each from/to/participant address to the same person's addresses
    ids?: number[]
  },
  include_dirs?: boolean,             // default false
  sort?: {field: 'score'|'name'|'size'|'mtime'|'doc_time'|'category'|'ext'|'hits'|'from'|'to', dir: 'asc'|'desc'},
                                      // from = sender address then display name; to = first To recipient; non-e-mails last
  facet_limit?: number,               // sender / recipient facet size (default 50, max 1000)
  page?: number, page_size?: number,  // default 1 / 100, max 1000
  facets?: boolean,                   // default true
  fuzzy?: boolean,                    // expand every plain word (see Fuzzy search)
  exclude_alts?: string[]             // fuzzy alternatives not to search
}
SearchResponse = {
  total: number, took_ms: number, page: number, page_size: number,
  items: ItemSummary[],
  facets?: { category: Facet[], group: Facet[], ext: Facet[], custodian: Facet[], status: Facet[],
             tag: Facet[], year: Facet[], entity_type: Facet[], size_band: Facet[],
             sender?: Facet[], recipient?: Facet[] },  // only when the result has e-mails; {value: address, label: name, count}
                                      // each ignores its own filter (from[] / to[]) so more addresses can be added
  facet_totals?: {sender: number, recipient: number},   // distinct addresses behind the top-N facets
  address_aliases?: {[addr: string]: string[]},          // with merge_identities: the linked addresses used
  query_error?: string                // if q was invalid; items empty
}
```

### Query language (user-facing; translated to FTS5 + SQL)
* Words: `cocaine shipment` (implicit AND). `OR`, `AND`, `NOT`, parentheses.
* Phrase: `"bank transfer"`. Prefix: `transf*`. Proximity: `NEAR(cash deposit, 5)`.
* Field scopes: `name:invoice`, `content:...`, `meta:...`.
* Shortcuts turned into filters: `ext:pdf`, `cat:Email` / `category:"Web History"`, `from:alice@x.test`, `to:...`
  (To, Cc and Bcc), `participant:...` (either side); comma lists are OR (`from:alice,bob`); substring match,
  `custodian:Bob`, `tag:Relevant`, `size>10mb`, `after:2024-01-01`, `before:2024-06-30`, `status:encrypted`, `dup:no`.
* `is:deleted` (file-system deleted, recovered from an image; `fs_meta.deleted`), `is:listed` (listed only, content
  not processed); also as filters `deleted: bool`, `listed_only: bool` and facets `deleted` / `processing`
  (`listed_only` / `processed`), present only when the result has such items.
* Invalid FTS syntax → `query_error`, never 500.
* Bare searches also match file names.
* A parenthesised group next to another term gets an explicit AND (`a (b OR c)` = `a AND (b OR c)`).

#### Fuzzy search (analyser/features/fuzzy.py)
* `term~` — misspellings: Damerau/OSA edit distance, auto 1 for words of ≤ 5 letters, 2 for longer;
  `term~1` / `term~2` to choose (words of ≤ 3 letters: max 1).
* `~~term` or `sounds:term` — sounds-like: Indian-name phonetic key (aa/a, ee/i, oo/u, sh/s, ph/f, v/w, z/j, th/t,
  dh/d, kh/k, x/ks, doubled letters, trailing h, vowel runs: Mohammad/Mohammed/Muhammad, Laxmi/Lakshmi,
  Srinivas/Shreenivas, Chaudhary/Chowdhury), Double Metaphone (English) and Devanagari ↔ Latin transliteration
  (राजेश ↔ rajesh / rajes / rajeshh). `sounds:"rajesh kumar"` applies to every word.
* Works with field scopes (`name:invoce~`, `content:(rajesh~ cash)`), negation (`-rajes~`), inside phrases
  (`"rajesh~ kumar"` → OR of the phrases of every combination, ≤ 64) and NEAR (`NEAR(rajesh~ kumar, 5)`).
* Request `fuzzy: true` (the search bar's *Fuzzy* toggle) expands every plain word of ≥ 4 letters with spelling +
  sounds-like alternatives (quoted phrases stay exact). `exclude_alts: string[]` removes alternatives.
* Each term expands to at most 50 real terms of this case (ranked by distance, then document frequency).
  Response (only when fuzzy was used): `expansions: {term: [alt…]}` (every alternative found, excluded ones too),
  `expansion_info: {term: [{term, why: edit|phonetic|metaphone|transliteration, distance, df, excluded}]}`,
  `fuzzy_index: {built, terms, built_at, stale}`. Snippets highlight the variant that matched.
* The vocabulary index is DERIVED: built at ingest finalise and on demand —
  `GET /cases/{c}/fuzzy/status`, `POST /cases/{c}/fuzzy/index` (job, audited `fuzzy.index`),
  `GET /cases/{c}/fuzzy/expand?term=&mode=edit|sounds|both&distance=` (explain one term). Without an index,
  fuzzy terms are searched literally and `fuzzy_index.built` is false.

### E-mail address picker
`GET /cases/{c}/email-addresses?role=sender|recipient&q=&limit=50&within=<SearchRequest JSON>&recipient_fields=to,cc`
→ `{role, total, items: Facet[]}` — addresses (display name, e-mail count) of all e-mails or of those matching `within`
(its own from[] / to[] is ignored); `q` matches address or display name.
`GET /cases/{c}/email-addresses/aliases?addr=a&addr=b` → `{addr: [same person's addresses]}` (identity resolution).

## Item detail & content

| Method | Path | Response |
|---|---|---|
| GET | `/cases/{c}/items/{id}` | `ItemDetail` |
| GET | `/cases/{c}/items/{id}/children?page=&page_size=` | `{total, items: ItemSummary[]}` |
| GET | `/cases/{c}/items/{id}/content` | native bytes; `Range` supported; `?download=1` → attachment; mime from item. Logs audit `item.export` when download |
| GET | `/cases/{c}/items/{id}/text?q=` | `{text, length, truncated, highlights: [start, end][]}` (highlights of q terms; text capped 2 MB) |
| GET | `/cases/{c}/items/{id}/hex?offset=0&length=4096` | `{offset, length, total, data_b64}` |
| GET | `/cases/{c}/items/{id}/thumb` | image/jpeg (404 if none) |

```ts
ItemDetail = ItemSummary & {
  md5, sha1, sha256: string|null, atime: string|null, stored: boolean, status_detail: string|null,
  meta: object, lang: string|null, text_len: number,
  ancestors: {id, name, is_container}[],          // root → parent
  email: null | {...ItemSummary.email, cc: string[], bcc: string[], message_id, in_reply_to, thread_id, thread_count},
  family: ItemSummary[],                           // other members of same family (max 200)
  duplicates: ItemSummary[],                       // same sha256 elsewhere (max 200)
  near_duplicates: ItemSummary[],                  // same near_dup_group (max 50)
  entities: {id, type, value, display, count}[],
  keyword_hits: {keyword_id, term, list_id, list_name, count, snippet}[],
  artifact_count: number
}
```

## Artifacts (parsed records)

`GET /cases/{c}/artifacts?type=&category=&q=&item_id=&date_from=&date_to=&page=&page_size=&sort=ts&dir=desc`
→ `{total, types: Facet[], items: Artifact[]}`;
`Artifact = {id, item_id, item_name, type, category, ts, title, data, locator}`.

## Entities

`GET /cases/{c}/entities?type=&q=&page=&page_size=&sort=items|value` → `{total, types: Facet[], items: {id, type, value, display, items, hits, custodians}[]}`
`GET /cases/{c}/entities/{id}` → `{entity, items: ItemSummary[] (max 500)}`

## Communications graph

`GET /cases/{c}/graph?channel=&min_weight=1&limit=150&focus=` →
`{nodes: {id, label, type: 'email'|'phone'|'name', count, custodian_owner: bool}[], edges: {source, target, weight, first, last, channels: string[]}[]}`
(top `limit` nodes by message count; `focus` = node id → its ego network).
`GET /cases/{c}/graph/messages?a=&b=&page=` → messages between two parties: `{total, items: {ts, channel, sender, recipient, item_id, artifact_id, title}[]}`

## Timeline

`GET /cases/{c}/timeline?date_from=&date_to=&bucket=auto|year|month|day|hour&category=&q=` →
`{bucket, buckets: {t: string, count: number, by_category: {[cat]: number}}[]}` — events = items (doc_time or mtime) + artifacts (ts).
`GET /cases/{c}/timeline/events?date_from=&date_to=&category=&page=&page_size=` → `{total, items: {ts, kind: 'item'|'artifact', id, item_id, category, title, field}[]}`

## Keyword lists

| Method | Path | Body | Response |
|---|---|---|---|
| GET | `/cases/{c}/keyword-lists` | | `{id, name, created_at, last_run, terms: {id, term, is_regex, case_sensitive, items, hits}[], items}[]` |
| POST | `/cases/{c}/keyword-lists` | `{name, terms: string}` (one per line; `/re/` = regex; `"Exact Case"` with `case:` prefix = case-sensitive) | list; starts a `keywords` job automatically → `{..., job_id}` |
| PUT | `/cases/{c}/keyword-lists/{id}` | same | list + job_id |
| DELETE | `/cases/{c}/keyword-lists/{id}` | | `{ok: true}` |
| POST | `/cases/{c}/keyword-lists/{id}/run` | | `{job_id}` |
| GET | `/cases/{c}/keyword-matrix?list_id=` | | `{terms: {id, term}[], columns: string[] (categories with hits), cells: number[][] (items per term×category), row_totals, col_totals}` |

## Tags

| Method | Path | Body | Response |
|---|---|---|---|
| GET | `/cases/{c}/tags` | | `{id, name, color, count}[]` |
| POST | `/cases/{c}/tags` | `{name, color?}` | tag |
| DELETE | `/cases/{c}/tags/{id}` | | `{ok}` |
| POST | `/cases/{c}/tag-items` | `{tag_id, item_ids: number[], note?, include_family?: boolean}` | `{tagged: number}` |
| POST | `/cases/{c}/untag-items` | `{tag_id, item_ids}` | `{untagged}` |

## Saved searches

`GET/POST /cases/{c}/saved-searches` (`{name, query: SearchRequest}`), `DELETE /cases/{c}/saved-searches/{id}`.

## Verify, export, audit

| Method | Path | Body | Response |
|---|---|---|---|
| POST | `/cases/{c}/verify` | | `{job_id}` — re-hashes every stored blob; result `{checked, ok, failed: [sha]}` |
| POST | `/cases/{c}/export` | `{item_ids?: number[], search?: SearchRequest, tag_id?: number, include_natives: boolean, include_family?: boolean, format: 'zip'}` | `{job_id}`; result `{file, count, bytes}` |
| GET | `/cases/{c}/exports/{name}` | | file download |
| POST | `/cases/{c}/report` | `{tag_id?: number, title?: string}` | HTML report (text/html) of case summary + tagged items |
| GET | `/cases/{c}/audit?page=` | | `{total, items: {id, at, actor, action, target, detail}[]}` |
| POST | `/cases/{c}/items/{id}/save` | `{dst}` (absolute path from the native Save dialog) | `{path, bytes, sha256, verified}` — desktop "Save native as…"; audited `item.export` |
| POST | `/cases/{c}/report/save` | `{dst, tag_id?, title?}` | `{path, bytes, sha256}` — desktop "Generate report…"; audited `report` |

Export zip contains: `natives/` (files named `<id>_<name>`), `items.csv` (id, vpath, name, category, size, dates, md5, sha256, custodian, tags),
`manifest.json` (sha256 of every exported file), `report.html`.
