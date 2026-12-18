/**
 * Entity types added by the Indian-PII / name recognisers (analyser/extract/pii_in.py, names.py):
 * human label, lucide-react icon name, and presentation hints. Pure data - no imports, safe to use anywhere.
 *
 * `sensitive`: personal / financial identifier - mark it in the UI and keep it out of casual exports.
 * `mono`: render the value in the monospace identifier style.
 * Aadhaar numbers and virtual IDs arrive already masked in `display` (XXXX XXXX 1234); the API keeps the
 * full value in `value` - never show `value` for those two types.
 */
export interface PiiTypeInfo {
  label: string;      // plural, list heading ("Aadhaar numbers")
  short: string;      // badge / chart label ("Aadhaar")
  icon: string;       // lucide-react icon component name
  sensitive?: boolean;
  mono?: boolean;
  group: 'identity' | 'financial' | 'vehicle' | 'device' | 'address' | 'name';
}

export const PII_TYPES: Record<string, PiiTypeInfo> = {
  aadhaar: { label: 'Aadhaar numbers', short: 'Aadhaar', icon: 'Fingerprint', sensitive: true, mono: true, group: 'identity' },
  aadhaar_vid: { label: 'Aadhaar virtual IDs', short: 'Aadhaar VID', icon: 'Fingerprint', sensitive: true, mono: true, group: 'identity' },
  pan: { label: 'PAN (income tax)', short: 'PAN', icon: 'IdCard', sensitive: true, mono: true, group: 'identity' },
  passport: { label: 'Passport numbers', short: 'Passport', icon: 'BookUser', sensitive: true, mono: true, group: 'identity' },
  voter_id: { label: 'Voter IDs (EPIC)', short: 'Voter ID', icon: 'Vote', sensitive: true, mono: true, group: 'identity' },
  driving_licence: { label: 'Driving licences', short: 'Driving licence', icon: 'IdCard', sensitive: true, mono: true, group: 'identity' },
  gstin: { label: 'GSTINs', short: 'GSTIN', icon: 'ReceiptText', mono: true, group: 'financial' },
  tan: { label: 'TAN (tax deduction)', short: 'TAN', icon: 'ReceiptText', mono: true, group: 'financial' },
  cin: { label: 'Company CINs', short: 'CIN', icon: 'Building2', mono: true, group: 'financial' },
  ifsc: { label: 'IFSC codes', short: 'IFSC', icon: 'Landmark', mono: true, group: 'financial' },
  upi: { label: 'UPI IDs', short: 'UPI', icon: 'IndianRupee', sensitive: true, mono: true, group: 'financial' },
  bank_account: { label: 'Bank account numbers', short: 'Bank A/c', icon: 'Landmark', sensitive: true, mono: true, group: 'financial' },
  vehicle: { label: 'Vehicle registrations', short: 'Vehicle', icon: 'Car', mono: true, group: 'vehicle' },
  imei: { label: 'IMEI numbers', short: 'IMEI', icon: 'Smartphone', mono: true, group: 'device' },
  pincode: { label: 'PIN codes', short: 'PIN code', icon: 'MapPin', mono: true, group: 'address' },
  org: { label: 'Organisations', short: 'Organisation', icon: 'Building2', group: 'name' },
  place: { label: 'Places', short: 'Place', icon: 'MapPin', group: 'name' },
};

/** entity type -> list heading; spread into Entities' ENTITY_LABELS. */
export const PII_ENTITY_LABELS: Record<string, string> = Object.fromEntries(
  Object.entries(PII_TYPES).map(([t, v]) => [t, v.label]),
);
/** entity type -> short badge label; spread into Overview / Automation ENTITY_LABEL maps. */
export const PII_ENTITY_SHORT: Record<string, string> = Object.fromEntries(
  Object.entries(PII_TYPES).map(([t, v]) => [t, v.short]),
);
/** entity type -> lucide-react icon name. */
export const PII_ENTITY_ICON: Record<string, string> = Object.fromEntries(
  Object.entries(PII_TYPES).map(([t, v]) => [t, v.icon]),
);
/** types to render in the monospace identifier style (add to Entities' MONO set). */
export const PII_MONO: string[] = Object.entries(PII_TYPES).filter(([, v]) => v.mono).map(([t]) => t);
/** personal / financial identifiers (card and iban included). */
export const PII_SENSITIVE: string[] = [...Object.entries(PII_TYPES).filter(([, v]) => v.sensitive).map(([t]) => t), 'card', 'iban'];

export const isSensitiveEntity = (type: string): boolean => PII_SENSITIVE.includes(type);
