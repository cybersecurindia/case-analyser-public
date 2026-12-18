// API client for person profiles / entity resolution (analyser/features/persons.py, persons_profile.py) and
// co-location (analyser/features/colocation.py).
import { req, cpath } from '../exports/api';

export interface Identifier {
  id: number; person_id: number | null; kind: string; kind_label: string; value: string; display: string | null; key: string;
  source: 'examiner' | 'suggestion'; added_at: string | null; added_by: string | null;
  basis: { suggestion?: string; links?: { with: string; conf: number; bases: string[]; explain: string[] }[] } | null;
  activity?: number; records?: number; aliases?: string[]; shared?: boolean;
}
export interface Person {
  id: number; name: string; notes: string | null; status: 'active' | 'merged' | 'deleted'; merged_into: number | null;
  merged_into_name?: string | null; photo_item_id: number | null; created_at: string; created_by: string | null;
  updated_at: string | null; updated_by: string | null; identifiers?: Identifier[]; label?: string;
}
export interface PersonListItem extends Person { n_ident: number; n_items: number; kinds: Record<string, number>; sample: { kind: string; display: string }[] }
export interface Node { key: string; kind: string; kind_label: string; value: string; display: string; activity: number; records: number; shared: boolean; person_id?: number; aliases?: string[] }
export interface Link { a: string; b: string; conf: number; bases: string[]; basis_labels: string[]; records: number; explain: string[]; sources: { basis: string; artifact_id: number; item_id: number; evidence_id: number; type: string; title: string }[] }
export interface Suggestion {
  sig: string; type: 'new' | 'add' | 'merge' | 'name'; title: string; proposed_name: string | null; confidence: number;
  strength: 'strong' | 'good' | 'moderate' | 'weak'; persons: { id: number; name: string | null }[]; identifiers: Node[];
  new_keys: string[]; aliases: { name: string; count: number; sources: string[] }[]; links: Link[]; activity: number; explain: string[];
}
export interface SuggestionList { items: Suggestion[]; counts: Record<string, number>; total: number; page: number; page_size: number; records: number; identifiers: number; params: Record<string, unknown>; label: string }
export interface Decision { id: number; at: string; actor: string | null; action: string; summary: string; ops: Record<string, unknown>[]; evidence: unknown; undone_at: string | null; undone_by: string | null; undo_of: number | null }

export interface LocationFix {
  lat: number; lon: number; acc: number | null; artifact_id: number; item_id: number; evidence_id: number | null; vpath: string | null;
  source: string; basis: string; attribution: string; attribution_label?: string; time_basis: string | null; time_uncertain: boolean; ts: string | null;
  place?: { name: string; country: string | null; distance_km: number } | null; maps_url?: string; kind?: string; key?: string; sha256?: string | null; distance_m?: number;
}
export interface Profile {
  person: Person; label: string; identifiers: Identifier[]; aliases: { name: string; count: number; sources: string[] }[];
  photo_item_id: number | null; photo_basis?: string;
  contact_cards: { artifact_id: number; item_id: number; type: string; title: string; evidence_id: number; vpath: string; app?: string; name?: string; has_photo: boolean }[];
  devices: { evidence_id: number; label: string; custodian: string | null; items: number; device?: Record<string, unknown> }[];
  comms: { total: number; channels: { channel: string; count: number; first: string | null; last: string | null }[];
    counterparts: { party: string; key?: string; alias?: string; person_id?: number; person?: string; count: number; sent: number; received: number }[] };
  emails: { item_id: number; subject: string | null; from: string | null; to: string[]; sent_at: string | null; sha256: string | null; vpath: string }[];
  money: { totals: Record<'own' | 'counterparty', { debit: number; credit: number; count: number }>; note: string;
    items: { artifact_id: number; item_id: number; ts: string | null; role: string; direction: string; amount: number | null; currency: string; counterparty: string | null; counterparty_name: string | null; upi_ref: string | null; bank: string | null }[] };
  locations: { total: number; by_attribution: Record<string, number>; places: { place: string; count: number }[]; first: string | null; last: string | null; items: LocationFix[] };
  intel: { available: boolean; error?: string; note?: string; watchlist: { list: string; priority: string | null; kind: string; matched: string; entry_person: string | null; match: string; items: number }[];
    other_cases: { type: string; label: string; value: string; other_cases: { case_key: string; name: string; openable: boolean }[] }[] };
  findings: { id: number; title: string; significance: string; item_id: number | null }[];
  facts: { id: number; date_local: string | null; description: string; status: string }[];
  decisions: Decision[]; items: number; generated_at: string;
}
export interface CommRow { id: number; channel: string; sender: string; recipient: string; ts: string | null; item_id: number | null; artifact_id: number | null; title: string | null; item_name: string | null; vpath: string | null; direction: 'in' | 'out' }
export interface TimelineEvent { ts: string; kind: string; direction: string | null; text: string; item_id: number | null; artifact_id: number | null }

export interface Side extends LocationFix { attribution_label: string }
export interface Meeting {
  n: number; start: string; end: string; kinds: string[]; pairs: number; time_uncertain: boolean; attributions: string[];
  lat: number | null; lon: number | null; min_distance_m: number | null; min_dt_s: number; place: { name: string; country: string | null; distance_km: number } | null;
  maps_url: string | null; network?: string; evidence: { kind: string; distance_m: number | null; dt_s: number; a: Side; b: Side }[];
}
export interface ColocParams { a: string; b: string; distance_m: number; window_min: number; date_from?: string; date_to?: string; kinds?: string; use_accuracy?: boolean }
export interface ColocResult {
  params: Record<string, unknown>; a: { spec: string; label: string; devices: number[] }; b: { spec: string; label: string; devices: number[] };
  fixes: { a: Record<string, number>; b: Record<string, number> }; meetings: Meeting[]; pairs: number; excluded: Record<string, number>; truncated: boolean; notes: string[];
}
export interface NearResult {
  params: Record<string, unknown>; place: { name: string; country: string | null; distance_km: number } | null; maps_url: string; fixes: number; notes: string[];
  subjects: { subject: string; label: string; fixes: number; closest_m: number; first: string | null; last: string | null; attributions: string[]; time_uncertain: boolean; evidence: (Side & { distance_m: number })[] }[];
}
export interface Subjects { persons: { spec: string; label: string }[]; devices: { spec: string; label: string }[]; custodians: { spec: string; label: string }[] }
export type ExportResult = { file: string; sha256: string; bytes: number; format: string };

const base = (cid: string) => `${cpath(cid)}/persons`;

export const personsApi = {
  list: (cid: string, q?: string, status = 'active') => req<{ items: PersonListItem[]; counts: Record<string, number>; label: string }>('GET', base(cid), undefined, { q, status }),
  get: (cid: string, id: number) => req<Person>('GET', `${base(cid)}/${id}`),
  create: (cid: string, b: { name: string; notes?: string; identifiers?: { kind: string; value: string }[]; move?: boolean }) => req<Person>('POST', base(cid), b),
  update: (cid: string, id: number, b: { name?: string; notes?: string | null; photo_item_id?: number | null }) => req<Person>('PUT', `${base(cid)}/${id}`, b),
  remove: (cid: string, id: number) => req<{ deleted: number; decision: number }>('DELETE', `${base(cid)}/${id}`),
  addIdentifiers: (cid: string, id: number, identifiers: { kind: string; value: string }[], move = false) => req<Person>('POST', `${base(cid)}/${id}/identifiers`, { identifiers, move }),
  removeIdentifier: (cid: string, id: number, iid: number) => req<Person>('DELETE', `${base(cid)}/${id}/identifiers/${iid}`),
  merge: (cid: string, id: number, person_ids: number[], reason?: string) => req<Person>('POST', `${base(cid)}/${id}/merge`, { person_ids, reason }),
  split: (cid: string, id: number, identifier_ids: number[], name: string) => req<Person>('POST', `${base(cid)}/${id}/split`, { identifier_ids, name }),
  suggestions: (cid: string, p: { min_conf?: number; type?: string; q?: string; page?: number; page_size?: number }) => req<SuggestionList>('GET', `${base(cid)}/suggestions`, undefined, p),
  accept: (cid: string, sig: string, name?: string, min_conf?: number) => req<{ decision: number; person: Person | null }>('POST', `${base(cid)}/suggestions/accept`, { sig, name, min_conf }),
  reject: (cid: string, b: { sig?: string; title?: string; pair?: [string, string]; reason?: string }) => req<{ decision: number }>('POST', `${base(cid)}/suggestions/reject`, b),
  decisions: (cid: string, person?: number) => req<{ items: Decision[] }>('GET', `${base(cid)}/decisions`, undefined, { person, limit: 300 }),
  undo: (cid: string, did: number) => req<{ decision: number }>('POST', `${base(cid)}/decisions/${did}/undo`),
  lookup: (cid: string, q: string) => req<{ matches: Node[]; parsed: { kind: string; value: string } | null }>('GET', `${base(cid)}/lookup`, undefined, { q }),
  profile: (cid: string, id: number) => req<Profile>('GET', `${base(cid)}/${id}/profile`),
  comms: (cid: string, id: number, p: { channel?: string; page?: number; page_size?: number }) => req<{ total: number; page: number; page_size: number; items: CommRow[] }>('GET', `${base(cid)}/${id}/comms`, undefined, p),
  timeline: (cid: string, id: number, page = 1) => req<{ total: number; page: number; page_size: number; items: TimelineEvent[] }>('GET', `${base(cid)}/${id}/timeline`, undefined, { page, page_size: 200 }),
  export: (cid: string, id: number, format: 'docx' | 'pdf' | 'xlsx', timezone?: string) => req<ExportResult>('POST', `${base(cid)}/${id}/export`, { format, timezone }),
};

export const colocApi = {
  subjects: (cid: string) => req<Subjects>('GET', `${cpath(cid)}/colocation/subjects`),
  run: (cid: string, p: ColocParams) => req<ColocResult>('GET', `${cpath(cid)}/colocation`, undefined, { ...p }),
  near: (cid: string, p: { lat: number; lon: number; radius_m: number; date_from?: string; date_to?: string }) => req<NearResult>('GET', `${cpath(cid)}/colocation/near`, undefined, { ...p }),
  export: (cid: string, b: Record<string, unknown>) => req<ExportResult>('POST', `${cpath(cid)}/colocation/export`, b),
};

export const KINDS: { kind: string; label: string; hint?: string }[] = [
  { kind: 'phone', label: 'Phone' }, { kind: 'email', label: 'E-mail' }, { kind: 'whatsapp', label: 'WhatsApp', hint: 'JID or number' },
  { kind: 'telegram', label: 'Telegram' }, { kind: 'signal', label: 'Signal' }, { kind: 'instagram', label: 'Instagram' },
  { kind: 'facebook', label: 'Facebook' }, { kind: 'twitter', label: 'X / Twitter' }, { kind: 'snapchat', label: 'Snapchat' },
  { kind: 'upi', label: 'UPI ID' }, { kind: 'bank_account', label: 'Bank account' }, { kind: 'imei', label: 'IMEI' },
  { kind: 'device', label: 'Device (evidence id)' }, { kind: 'custodian', label: 'Custodian' },
  { kind: 'name', label: 'Name (weak)', hint: 'Matches chat senders shown by name; names are not unique' },
];
