// Deterministic, fictional demo fixtures matching docs/API.md. Used only by the mock dev server.
/* eslint-disable @typescript-eslint/no-explicit-any */
import type {
  Artifact, AuditEntry, CaseSummary, Evidence, GraphMessage, ItemDetail, ItemSummary, Job, KeywordList, Tag,
} from '../api/types';

let seed = 1337;
const rnd = () => { seed = (seed * 1103515245 + 12345) & 0x7fffffff; return seed / 0x7fffffff; };
const pick = <T,>(a: T[]): T => a[Math.floor(rnd() * a.length)];
const randInt = (a: number, b: number) => a + Math.floor(rnd() * (b - a + 1));

export const GROUPS: [string, string[]][] = [
  ['Communication', ['Email', 'Chat', 'Contacts', 'Calendar']],
  ['Documents', ['Word Processing', 'Spreadsheet', 'Presentation', 'PDF', 'Text', 'Web Page']],
  ['Media', ['Picture', 'Video', 'Audio']],
  ['Web & Data', ['Web History', 'Database', 'Data File', 'Log']],
  ['Containers', ['Archive', 'Mail Store', 'Folder']],
  ['Other', ['Executable', 'Encrypted', 'Unknown']],
];
export const GROUP_OF: Record<string, string> = Object.fromEntries(GROUPS.flatMap(([g, cs]) => cs.map((c) => [c, g])));

export interface MockItem extends ItemDetail { text: string; evidence_id: number; near_dup_group: number | null; entity_ids: number[]; kw: Record<number, number> }

export const people = [
  { name: 'Viktor Hale', email: 'viktor.hale@harbourline.test', phone: '+44 7700 900123' },
  { name: 'Mara Quinn', email: 'mara.quinn@harbourline.test', phone: '+44 7700 900456' },
  { name: 'Dmitri Sokol', email: 'd.sokol@blackfin-logistics.test', phone: '+31 6 1234 5678' },
  { name: 'Lena Ortiz', email: 'lena.ortiz@mailbox.test', phone: '+34 600 111 222' },
  { name: 'Felix Brandt', email: 'felix@brandt-import.test', phone: '+49 151 2345 6789' },
  { name: 'Jonas Reed', email: 'jreed@quayside-bank.test', phone: '+44 20 7946 0018' },
  { name: 'Aisha Rahman', email: 'aisha.r@mailbox.test', phone: '+44 7700 900789' },
  { name: 'Tom Becker', email: 'tom.becker@harbourline.test', phone: '+49 160 555 0101' },
  { name: 'Unknown Sender', email: 'noreply@cargo-track.test', phone: '+1 202 555 0147' },
];

const subjects = [
  'Re: shipment schedule for Thursday', 'Invoice 4471 — payment due', 'Container HLX-2291 release', 'Bank transfer confirmation',
  'Meeting at the warehouse', 'Fwd: customs paperwork', 'New wallet address', 'Re: Re: the package', 'Pallet count discrepancy',
  'Cash deposit receipts', 'Weekend plans', 'Quarterly report draft', 'Travel itinerary Rotterdam', 'Re: invoice 4471',
];
const bodies = [
  'The shipment leaves Rotterdam on Thursday. Make sure the container HLX-2291 is cleared before the inspection. Payment via bank transfer to IBAN GB33BUKB20201555555555 as agreed.',
  'Please find attached invoice 4471. The cash deposit should be split across three accounts. Do not mention the cargo on the phone.',
  'Send the BTC to bc1qxy2kgdygjrsqtzq2n0yrf2493p83kkfjhx0wlh — 0.8 BTC total. Confirm when the transfer is done.',
  'The package is ready at the warehouse on Dock Road. Ask for Felix. Bring the documents and the second phone.',
  'Customs paperwork attached. The declared contents are machine parts. Pallet count must match the manifest exactly.',
  'Hi, just checking about the weekend. Are we still going to the lake? Let me know.',
  'Card 4111 1111 1111 1111 used for the hotel booking in Antwerp. Keep the receipts for the accountant.',
  'Meeting moved to 18:00 at the usual place. Visit https://drop.blackfin-logistics.test/manifest for the latest schedule.',
  'Quarterly numbers look fine. Revenue up 12%. Draft attached for review before Friday.',
  'The cocaine shipment is hidden in the machine parts pallets. Nobody talks about this by email again.',
];

const iso = (t: number) => new Date(t).toISOString().replace(/\.\d{3}Z$/, 'Z');
const T0 = Date.UTC(2023, 0, 1);
const T1 = Date.UTC(2025, 5, 30);
const randTime = () => T0 + Math.floor(rnd() * (T1 - T0));

export const items: MockItem[] = [];
const byId = new Map<number, MockItem>();
let nextId = 1;

function mk(p: Partial<MockItem> & { name: string; category: string; parent?: MockItem | null; evidence_id: number }): MockItem {
  const parent = p.parent ?? null;
  const id = nextId++;
  const ext = p.ext ?? (p.name.includes('.') ? p.name.split('.').pop()!.toLowerCase() : '');
  const sep = parent ? (parent.is_container && !parent.is_dir ? '!/' : (parent.vpath.endsWith('/') ? '' : '/')) : '';
  const vpath = parent ? parent.vpath + sep + p.name : `ev${p.evidence_id}:/`;
  const t = p.mtime ?? iso(randTime());
  const it: MockItem = {
    id, name: p.name, vpath, ext, category: p.category, mime: p.mime ?? null, size: p.size ?? randInt(2_000, 4_000_000),
    mtime: t, ctime: p.ctime ?? t, doc_time: p.doc_time ?? null, custodian: p.custodian ?? parent?.custodian ?? null,
    evidence_id: p.evidence_id, status: p.status ?? 'ok', is_dir: p.is_dir ?? false, is_container: p.is_container ?? false,
    archive_depth: (vpath.match(/!\//g) || []).length, is_duplicate: false, family_id: null, parent_id: parent?.id ?? null,
    child_count: 0, has_thumb: p.has_thumb ?? false, ext_mismatch: p.ext_mismatch ?? false, tags: [], email: null,
    md5: null, sha1: null, sha256: null, atime: t, stored: true, status_detail: p.status_detail ?? null, meta: p.meta ?? {},
    lang: 'en', text_len: 0, ancestors: [], family: [], duplicates: [], near_duplicates: [], entities: [], keyword_hits: [],
    artifact_count: 0, text: p.text ?? '', near_dup_group: null, entity_ids: [], kw: {},
  };
  it.text_len = it.text.length;
  const h = (n: number) => Array.from({ length: n }, () => '0123456789abcdef'[randInt(0, 15)]).join('');
  if (!it.is_dir) { it.md5 = h(32); it.sha1 = h(40); it.sha256 = h(64); }
  if (parent) parent.child_count++;
  items.push(it); byId.set(id, it);
  return it;
}
export const getItem = (id: number) => byId.get(id);

export const evidence: Evidence[] = [
  { id: 1, label: 'Laptop export — HALE-LT01', source_root: 'D:\\Exports\\HALE-LT01', custodian: 'Viktor Hale', added_at: '2025-07-02T09:14:00Z', status: 'done', item_count: 0, total_bytes: 0, manifest_sha256: '9f2c1e0a77b4d1c2a8e6f03b5d4c2e1f0a9b8c7d6e5f4a3b2c1d0e9f8a7b6c5d' },
  { id: 2, label: 'Phone extraction (logical) — QUINN-PH', source_root: 'D:\\Exports\\QUINN-PH\\logical', custodian: 'Mara Quinn', added_at: '2025-07-02T11:40:00Z', status: 'done', item_count: 0, total_bytes: 0, manifest_sha256: '1a2b3c4d5e6f708192a3b4c5d6e7f8091a2b3c4d5e6f708192a3b4c5d6e7f809' },
];

// ---------- build tree ----------
function buildEvidence1() {
  const root = mk({ name: evidence[0].label, category: 'Folder', is_dir: true, evidence_id: 1, custodian: 'Viktor Hale', size: null });
  const docs = mk({ name: 'Documents', category: 'Folder', is_dir: true, parent: root, evidence_id: 1, size: null });
  const mail = mk({ name: 'Mail', category: 'Folder', is_dir: true, parent: root, evidence_id: 1, size: null });
  const pics = mk({ name: 'Pictures', category: 'Folder', is_dir: true, parent: root, evidence_id: 1, size: null });
  const dl = mk({ name: 'Downloads', category: 'Folder', is_dir: true, parent: root, evidence_id: 1, size: null });
  const br = mk({ name: 'AppData', category: 'Folder', is_dir: true, parent: root, evidence_id: 1, size: null });

  const docKinds: [string, string, string][] = [
    ['docx', 'Word Processing', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'],
    ['xlsx', 'Spreadsheet', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'],
    ['pptx', 'Presentation', 'application/vnd.openxmlformats-officedocument.presentationml.presentation'],
    ['pdf', 'PDF', 'application/pdf'], ['txt', 'Text', 'text/plain'], ['html', 'Web Page', 'text/html'], ['csv', 'Data File', 'text/csv'],
  ];
  const docNames = ['manifest', 'invoice_4471', 'shipping_schedule', 'accounts_q3', 'notes', 'contacts_backup', 'rotterdam_trip', 'pallet_list', 'customs_declaration', 'wallet_keys', 'meeting_minutes', 'budget', 'letter_to_bank', 'receipts'];
  for (let i = 0; i < 70; i++) {
    const [ext, cat, mime] = pick(docKinds);
    const body = [pick(bodies), pick(bodies)].join('\n\n');
    const it = mk({ name: `${pick(docNames)}${i > 13 ? '_' + i : ''}.${ext}`, category: cat, mime, parent: docs, evidence_id: 1, text: body,
      meta: { title: pick(subjects), author: pick(people).name, pages: randInt(1, 30), application: 'Microsoft Office' } });
    it.doc_time = it.mtime; it.family_id = it.id;
  }
  // ext mismatch
  const fake = mk({ name: 'holiday.jpg', category: 'PDF', mime: 'application/pdf', parent: docs, evidence_id: 1, ext_mismatch: true, text: bodies[9] });
  fake.family_id = fake.id;
  // encrypted & corrupt
  mk({ name: 'private.7z', category: 'Archive', mime: 'application/x-7z-compressed', parent: docs, evidence_id: 1, is_container: true, status: 'encrypted', status_detail: 'Archive is password protected (no password in list matched)' });
  mk({ name: 'ledger.xlsx', category: 'Encrypted', mime: 'application/vnd.ms-office', parent: docs, evidence_id: 1, status: 'encrypted', status_detail: 'Encrypted OOXML (Agile encryption)' });
  mk({ name: 'broken_scan.pdf', category: 'PDF', mime: 'application/pdf', parent: docs, evidence_id: 1, status: 'corrupt', status_detail: 'xref table damaged' });

  // Mail: export.zip -> bob.mbox -> emails -> attachments
  const zip = mk({ name: 'export.zip', category: 'Archive', mime: 'application/zip', parent: mail, evidence_id: 1, is_container: true, size: 48_000_000 });
  const mbox = mk({ name: 'viktor.mbox', category: 'Mail Store', mime: 'application/mbox', parent: zip, evidence_id: 1, is_container: true, size: 46_000_000 });
  const threadIds: number[] = [];
  for (let i = 0; i < 90; i++) {
    const from = pick(people); let to = pick(people); if (to === from) to = people[(people.indexOf(from) + 1) % people.length];
    const subj = pick(subjects); const sent = iso(randTime());
    const hasAtt = rnd() < 0.3;
    const em = mk({ name: `${String(i + 1).padStart(4, '0')} ${subj.replace(/[:/]/g, '-')}.eml`, category: 'Email', mime: 'message/rfc822', parent: mbox,
      evidence_id: 1, is_container: hasAtt, size: randInt(3_000, 900_000), doc_time: sent, mtime: sent,
      text: `${pick(bodies)}\n\n${rnd() < 0.5 ? pick(bodies) : ''}\n\n-- \n${from.name}`, meta: { 'X-Mailer': 'Thunderbird 115', 'Message-ID': `<${i}.${randInt(1000, 9999)}@mail.test>` } });
    em.family_id = em.id;
    const tid = rnd() < 0.6 && threadIds.length ? pick(threadIds) : em.id; if (tid === em.id) threadIds.push(em.id);
    em.email = { from: from.email, from_name: from.name, to: [to.email], subject: subj, sent_at: sent, attachment_count: hasAtt ? 1 : 0,
      cc: rnd() < 0.2 ? [pick(people).email] : [], bcc: [], message_id: `<${i}.mail@mail.test>`, in_reply_to: null, thread_id: tid, thread_count: 1 } as any;
    if (hasAtt) {
      const att = mk({ name: pick(['invoice_4471.pdf', 'manifest.xlsx', 'photo.jpg', 'customs.docx']), category: 'PDF', parent: em, evidence_id: 1, text: pick(bodies), doc_time: sent, mtime: sent });
      if (att.name.endsWith('.xlsx')) att.category = 'Spreadsheet';
      if (att.name.endsWith('.docx')) att.category = 'Word Processing';
      if (att.name.endsWith('.jpg')) { att.category = 'Picture'; att.mime = 'image/jpeg'; att.has_thumb = true; att.text = ''; }
      else if (att.name.endsWith('.pdf')) att.mime = 'application/pdf';
      att.family_id = em.id;
    }
  }
  // pictures
  for (let i = 0; i < 60; i++) {
    const t = iso(randTime());
    const p = mk({ name: `IMG_${2000 + i}.jpg`, category: 'Picture', mime: 'image/jpeg', parent: pics, evidence_id: 1, has_thumb: true, doc_time: t, mtime: t,
      size: randInt(800_000, 5_000_000), meta: { exif: { Make: 'Apple', Model: 'iPhone 13', DateTimeOriginal: t, GPSLatitude: 51.9 + rnd() * 0.1, GPSLongitude: 4.4 + rnd() * 0.1 } } });
    p.family_id = p.id;
  }
  // downloads: nested archive
  const outer = mk({ name: 'backup_2024.zip', category: 'Archive', mime: 'application/zip', parent: dl, evidence_id: 1, is_container: true });
  const inner = mk({ name: 'old_phone.tar.gz', category: 'Archive', mime: 'application/gzip', parent: outer, evidence_id: 1, is_container: true });
  for (let i = 0; i < 12; i++) {
    const x = mk({ name: `note_${i}.txt`, category: 'Text', mime: 'text/plain', parent: inner, evidence_id: 1, text: pick(bodies) });
    x.family_id = x.id;
  }
  mk({ name: 'setup_tool.exe', category: 'Executable', mime: 'application/x-msdownload', parent: dl, evidence_id: 1 });
  mk({ name: 'bomb.zip', category: 'Archive', mime: 'application/zip', parent: dl, evidence_id: 1, is_container: true, status: 'limit', status_detail: 'Expansion ratio exceeded 200:1' });
  for (let i = 0; i < 8; i++) mk({ name: `video_${i}.mp4`, category: 'Video', mime: 'video/mp4', parent: dl, evidence_id: 1, size: randInt(20e6, 300e6) });
  for (let i = 0; i < 6; i++) mk({ name: `voice_${i}.m4a`, category: 'Audio', mime: 'audio/mp4', parent: dl, evidence_id: 1 });
  const hist = mk({ name: 'History', category: 'Web History', mime: 'application/vnd.sqlite3', parent: br, evidence_id: 1, ext: '' });
  hist.artifact_count = 0;
  mk({ name: 'app.log', category: 'Log', mime: 'text/plain', parent: br, evidence_id: 1, text: 'INFO started\nWARN retry connection\nINFO sync complete' });
  return { hist };
}

function buildEvidence2() {
  const root = mk({ name: evidence[1].label, category: 'Folder', is_dir: true, evidence_id: 2, custodian: 'Mara Quinn', size: null });
  const chats = mk({ name: 'WhatsApp', category: 'Folder', is_dir: true, parent: root, evidence_id: 2, size: null });
  const db = mk({ name: 'msgstore.db', category: 'Chat', mime: 'application/vnd.sqlite3', parent: chats, evidence_id: 2, text: bodies.join('\n') });
  const contacts = mk({ name: 'contacts.vcf', category: 'Contacts', mime: 'text/vcard', parent: root, evidence_id: 2, text: people.map((p) => `${p.name} ${p.phone}`).join('\n') });
  const cal = mk({ name: 'calendar.ics', category: 'Calendar', mime: 'text/calendar', parent: root, evidence_id: 2 });
  const dcim = mk({ name: 'DCIM', category: 'Folder', is_dir: true, parent: root, evidence_id: 2, size: null });
  for (let i = 0; i < 40; i++) {
    const t = iso(randTime());
    const p = mk({ name: `PXL_${20240000 + i}.jpg`, category: 'Picture', mime: 'image/jpeg', parent: dcim, evidence_id: 2, has_thumb: true, doc_time: t, mtime: t });
    p.family_id = p.id;
  }
  const data = mk({ name: 'databases', category: 'Folder', is_dir: true, parent: root, evidence_id: 2, size: null });
  mk({ name: 'locations.db', category: 'Database', mime: 'application/vnd.sqlite3', parent: data, evidence_id: 2 });
  mk({ name: 'blob.bin', category: 'Unknown', mime: 'application/octet-stream', parent: data, evidence_id: 2, status: 'unsupported' });
  return { db, contacts, cal };
}

const e1 = buildEvidence1();
const e2 = buildEvidence2();

// duplicates: same sha256 across a few pictures/docs
for (let i = 0; i < 18; i++) {
  const a = pick(items.filter((x) => !x.is_dir && x.status === 'ok' && !x.is_container));
  const b = pick(items.filter((x) => !x.is_dir && x.category === a.category && x.id !== a.id));
  if (b) { b.sha256 = a.sha256; b.md5 = a.md5; b.is_duplicate = true; b.size = a.size; }
}
// near-dup groups
let ndg = 0;
for (let g = 0; g < 6; g++) {
  const docs = items.filter((x) => x.text.length > 150 && !x.is_dir && x.near_dup_group === null);
  const members = [pick(docs), pick(docs), pick(docs)].filter((v, i, a) => a.indexOf(v) === i);
  const gid = Math.min(...members.map((m) => m.id)); ndg++;
  members.forEach((m) => (m.near_dup_group = gid));
}
export const NEAR_DUP_GROUPS = ndg;

// ---------- entities ----------
export interface MockEntity { id: number; type: string; value: string; display: string; itemIds: Set<number>; hits: number }
export const entities: MockEntity[] = [];
function addEntity(type: string, value: string, display = value) {
  let e = entities.find((x) => x.type === type && x.value === value.toLowerCase());
  if (!e) { e = { id: entities.length + 1, type, value: value.toLowerCase(), display, itemIds: new Set(), hits: 0 }; entities.push(e); }
  return e;
}
const entityPatterns: [string, RegExp][] = [
  ['email', /[\w.+-]+@[\w-]+\.[\w.]+/g], ['iban', /GB\d{2}[A-Z]{4}\d{14}/g], ['btc', /bc1q[a-z0-9]{30,}/g],
  ['card', /4111 1111 1111 1111/g], ['url', /https?:\/\/[^\s]+/g], ['phone', /\+\d[\d ]{8,}\d/g],
];
for (const it of items) {
  const text = it.text + ' ' + (it.email ? [it.email.from, ...it.email.to].join(' ') : '');
  for (const [type, re] of entityPatterns) {
    for (const m of text.match(re) || []) {
      const e = addEntity(type, m); e.itemIds.add(it.id); e.hits++;
      if (!it.entity_ids.includes(e.id)) it.entity_ids.push(e.id);
    }
  }
  for (const p of people) if (text.includes(p.name)) { const e = addEntity('person', p.name); e.itemIds.add(it.id); e.hits++; if (!it.entity_ids.includes(e.id)) it.entity_ids.push(e.id); }
  if (text.includes('blackfin-logistics.test')) { const e = addEntity('domain', 'blackfin-logistics.test'); e.itemIds.add(it.id); e.hits++; if (!it.entity_ids.includes(e.id)) it.entity_ids.push(e.id); }
}
const ip = addEntity('ip', '203.0.113.42'); ip.itemIds.add(e1.hist.id); ip.hits = 4; e1.hist.entity_ids.push(ip.id);

// ---------- artifacts ----------
export const artifacts: Artifact[] = [];
const sites = ['https://maps.example.test/rotterdam-port', 'https://drop.blackfin-logistics.test/manifest', 'https://bank.quayside-bank.test/login',
  'https://news.example.test/', 'https://crypto-exchange.test/withdraw', 'https://shipping-tracker.test/HLX-2291', 'https://search.example.test/?q=how+to+clear+customs'];
for (let i = 0; i < 160; i++) {
  const url = pick(sites);
  artifacts.push({ id: artifacts.length + 1, item_id: e1.hist.id, item_name: e1.hist.name, type: url.includes('search') ? 'web.search' : 'web.visit', category: 'Web History',
    ts: iso(randTime()), title: url.includes('search') ? 'how to clear customs' : url.replace(/^https?:\/\//, ''), data: { url, visit_count: randInt(1, 30), browser: 'Chrome' }, locator: `urls:${i + 1}` });
}
for (let i = 0; i < 6; i++) artifacts.push({ id: artifacts.length + 1, item_id: e1.hist.id, item_name: e1.hist.name, type: 'web.download', category: 'Web History', ts: iso(randTime()), title: `setup_tool_v${i}.exe`, data: { url: 'https://files.example.test/setup_tool.exe', target_path: 'C:\\Users\\vhale\\Downloads\\setup_tool.exe' }, locator: `downloads:${i}` });
const chatPairs: [number, number][] = [[1, 2], [0, 1], [1, 3], [1, 6], [2, 4]];
export const comms: { channel: string; sender: string; recipient: string; ts: string; item_id: number; artifact_id: number | null; title: string | null }[] = [];
for (let i = 0; i < 220; i++) {
  const [a, b] = pick(chatPairs); const [s, r] = rnd() < 0.5 ? [a, b] : [b, a];
  const msg = pick(['On my way', 'Is it done?', 'Transfer sent', 'Call me on the other phone', 'Package at dock 4', 'Delete this chat', 'ok', 'Meet at 6', 'Need 2 more pallets', 'Cash ready']);
  const ts = iso(randTime());
  const art: Artifact = { id: artifacts.length + 1, item_id: e2.db.id, item_name: e2.db.name, type: 'chat.message', category: 'Chat', ts, title: msg,
    data: { from: people[s].phone, from_name: people[s].name, to: people[r].phone, body: msg, app: 'WhatsApp', direction: s === 1 ? 'outgoing' : 'incoming' }, locator: `messages:${i + 1}` };
  artifacts.push(art);
  comms.push({ channel: 'chat', sender: people[s].phone, recipient: people[r].phone, ts, item_id: e2.db.id, artifact_id: art.id, title: msg });
}
for (const p of people) artifacts.push({ id: artifacts.length + 1, item_id: e2.contacts.id, item_name: e2.contacts.name, type: 'contact', category: 'Contacts', ts: null, title: p.name, data: { name: p.name, phone: p.phone, email: p.email }, locator: null });
for (let i = 0; i < 14; i++) artifacts.push({ id: artifacts.length + 1, item_id: e2.cal.id, item_name: e2.cal.name, type: 'calendar.event', category: 'Calendar', ts: iso(randTime()), title: pick(['Dock 4 pickup', 'Bank', 'Rotterdam', 'Dentist', 'Meeting F.']), data: { location: pick(['Rotterdam', 'Antwerp', 'London']), duration_min: 60 }, locator: `event:${i}` });
for (const it of items.filter((x) => x.category === 'Picture').slice(0, 40)) {
  const ex = (it.meta as any)?.exif;
  if (ex) artifacts.push({ id: artifacts.length + 1, item_id: it.id, item_name: it.name, type: 'media.gps', category: 'Picture', ts: it.doc_time, title: `${ex.GPSLatitude.toFixed(4)}, ${ex.GPSLongitude.toFixed(4)}`, data: { lat: ex.GPSLatitude, lon: ex.GPSLongitude, device: `${ex.Make} ${ex.Model}` }, locator: 'exif' });
}
for (const it of items) it.artifact_count = artifacts.filter((a) => a.item_id === it.id).length;
for (const it of items.filter((x) => x.category === 'Email' && x.email)) {
  for (const r of it.email!.to) comms.push({ channel: 'email', sender: it.email!.from!, recipient: r, ts: it.email!.sent_at!, item_id: it.id, artifact_id: null, title: it.email!.subject });
}

// ---------- tags ----------
export const tags: Tag[] = [
  { id: 1, name: 'Relevant', color: '#eb6263', count: 0 },
  { id: 2, name: 'Financial', color: '#d28e05', count: 0 },
  { id: 3, name: 'Review later', color: '#338ced', count: 0 },
];
for (const it of items.filter((x) => /transfer|cocaine|BTC|IBAN/i.test(x.text)).slice(0, 26)) it.tags.push({ id: 1, name: 'Relevant', color: '#eb6263' });
for (const it of items.filter((x) => /invoice|deposit|bank/i.test(x.text)).slice(0, 14)) it.tags.push({ id: 2, name: 'Financial', color: '#d28e05' });

// ---------- keyword lists ----------
export const keywordLists: KeywordList[] = [
  { id: 1, name: 'Drugs & logistics', created_at: '2025-07-02T12:00:00Z', last_run: '2025-07-02T12:03:11Z', items: 0,
    terms: ['cocaine', 'shipment', 'pallet*', 'container', '"machine parts"'].map((t, i) => ({ id: i + 1, term: t, is_regex: false, case_sensitive: false, items: 0, hits: 0 })) },
  { id: 2, name: 'Finance', created_at: '2025-07-02T12:10:00Z', last_run: '2025-07-02T12:12:40Z', items: 0,
    terms: ['transfer', 'invoice', 'cash deposit', '/bc1q[a-z0-9]+/', 'IBAN'].map((t, i) => ({ id: i + 6, term: t, is_regex: t.startsWith('/'), case_sensitive: false, items: 0, hits: 0 })) },
];
export function termRegex(term: string): RegExp {
  if (term.startsWith('/') && term.endsWith('/')) return new RegExp(term.slice(1, -1), 'gi');
  const t = term.replace(/^"|"$/g, '').replace(/[.*+?^${}()|[\]\\]/g, (m) => (m === '*' ? '\\w*' : '\\' + m));
  return new RegExp(t, 'gi');
}
export function runKeywords() {
  for (const it of items) it.kw = {};
  for (const l of keywordLists) {
    const all = new Set<number>();
    for (const t of l.terms) {
      const re = termRegex(t.term); t.items = 0; t.hits = 0;
      for (const it of items) {
        const n = (it.text.match(re) || []).length + (it.name.match(re) || []).length;
        if (n) { it.kw[t.id] = n; t.items++; t.hits += n; all.add(it.id); }
      }
    }
    l.items = all.size;
  }
}
runKeywords();

// ---------- jobs / audit ----------
export const jobs: Job[] = [
  { id: 1, kind: 'ingest', status: 'done', phase: 'done', done: 0, total: 0, message: 'Completed', params: { evidence_id: 1 }, result: { items: 0 }, started_at: '2025-07-02T09:14:02Z', finished_at: '2025-07-02T09:21:47Z' },
  { id: 2, kind: 'ingest', status: 'done', phase: 'done', done: 0, total: 0, message: 'Completed', params: { evidence_id: 2 }, result: { items: 0 }, started_at: '2025-07-02T11:40:03Z', finished_at: '2025-07-02T11:43:55Z' },
  { id: 3, kind: 'keywords', status: 'done', phase: 'done', done: 2, total: 2, message: '2 lists scanned', params: { list_id: 2 }, result: null, started_at: '2025-07-02T12:12:10Z', finished_at: '2025-07-02T12:12:40Z' },
];
for (const ev of evidence) {
  const its = items.filter((i) => i.evidence_id === ev.id);
  ev.item_count = its.length; ev.total_bytes = its.reduce((s, i) => s + (i.is_dir ? 0 : i.size || 0), 0);
  const j = jobs.find((x) => x.params?.evidence_id === ev.id)!; j.done = j.total = its.length; j.result = { items: its.length, bytes: ev.total_bytes };
}
export const audit: AuditEntry[] = [];
const auditSeed: [string, string, string, unknown][] = [
  ['DS Kerr', 'case.create', 'case', { name: 'Operation Nightjar' }],
  ['DS Kerr', 'evidence.add', 'evidence:1', { path: 'D:\\Exports\\HALE-LT01' }],
  ['system', 'ingest.done', 'evidence:1', { items: evidence[0].item_count }],
  ['DS Kerr', 'evidence.add', 'evidence:2', { path: 'D:\\Exports\\QUINN-PH\\logical' }],
  ['system', 'ingest.done', 'evidence:2', { items: evidence[1].item_count }],
  ['DS Kerr', 'keywords.create', 'keyword_list:1', { name: 'Drugs & logistics' }],
  ['DS Kerr', 'keywords.create', 'keyword_list:2', { name: 'Finance' }],
  ['DC Patel', 'search', 'case', { q: 'cocaine OR shipment' }],
  ['DC Patel', 'tag.items', 'tag:1', { count: 26 }],
  ['DC Patel', 'item.export', 'item:12', { download: true }],
];
let at = Date.UTC(2025, 6, 2, 9, 10);
for (const [actor, action, target, detail] of auditSeed) { at += randInt(60, 3600) * 1000; audit.push({ id: audit.length + 1, at: iso(at), actor, action, target, detail }); }
for (let i = 0; i < 60; i++) { at += randInt(30, 900) * 1000; audit.push({ id: audit.length + 1, at: iso(at), actor: pick(['DS Kerr', 'DC Patel']), action: pick(['search', 'item.view', 'tag.items', 'item.export']), target: `item:${randInt(1, items.length)}`, detail: { q: pick(['transfer', 'HLX-2291', 'invoice', '']) } }); }
audit.reverse();

export const cases: CaseSummary[] = [
  { id: 'operation-nightjar', path: 'C:\\Cases\\Operation Nightjar.case', name: 'Operation Nightjar', description: 'Suspected import of controlled substances via Rotterdam; two custodians.', examiner: 'DS Kerr', created_at: '2025-07-02T09:10:00Z', items: items.length, bytes: evidence.reduce((s, e) => s + e.total_bytes, 0) },
  { id: 'fraud-2291', path: 'C:\\Cases\\Fraud 2291.case', name: 'Fraud ref 2291', description: 'Invoice fraud — empty case for demo.', examiner: 'DC Patel', created_at: '2025-08-11T14:02:00Z', items: 0, bytes: 0 },
];

export function summary(it: MockItem): ItemSummary {
  const { md5: _m, sha1: _s1, sha256: _s, atime: _a, stored: _st, status_detail: _sd, meta: _me, lang: _l, text_len: _tl, ancestors: _an, family: _f, duplicates: _d,
    near_duplicates: _n, entities: _e, keyword_hits: _k, artifact_count: _ac, text: _t, near_dup_group: _ng, entity_ids: _ei, kw: _kw, ...rest } = it;
  const email = it.email ? { from: it.email.from, from_name: it.email.from_name, to: it.email.to, subject: it.email.subject, sent_at: it.email.sent_at, attachment_count: it.email.attachment_count } : null;
  return { ...rest, email, tags: [...it.tags] } as ItemSummary;
}

export const sendersOf = (it: MockItem) => it.email?.from ?? null;
export type { GraphMessage };

/** GET /cases/{c}/process/info — case record shown in the Overview subtitle. */
export function caseInfo(c: CaseSummary, empty: boolean) {
  return {
    id: c.id, path: c.path ?? null, name: c.name, description: c.description ?? '', examiner: c.examiner ?? '',
    case_number: empty ? '' : 'CA-2026-0417', agency: empty ? '' : 'Metropolitan Police', unit: empty ? '' : 'Economic Crime Unit',
    offence: empty ? '' : 'Fraud by false representation', notes: '', created_at: c.created_at, tool: 'Case Analyser (mock)', tool_version: 'mock',
  };
}
