/** Fictional demo data for the showcase (no real cases, people or numbers). */
export const CASE = {
  name: 'Operation Silver Harbour',
  ref: 'CA-2026-0417',
  unit: 'Economic Offences Wing · Unit 3',
};

export const CUSTODIANS = [
  { name: 'Ravi Mehta', role: 'Primary custodian', items: 142, devices: 'Laptop, phone' },
  { name: 'Laura Finch', role: 'Finance controller', items: 118, devices: 'Laptop, mailbox' },
  { name: 'Sam Okoro', role: 'Logistics manager', items: 106, devices: 'Phone, cloud drive' },
];

export const EXAMINERS = [{ name: 'Priya Nair' }, { name: 'Daniel Cho' }, { name: 'Laura Finch' }];

export const STATUS = [
  { label: 'OK', value: 216 },
  { label: 'Encrypted', value: 92 },
  { label: 'Damaged', value: 58 },
  { label: 'Unsupported', value: 0 },
];

export const INSIGHTS = [
  { id: 'i1', title: 'Offshore e-mails', who: 'Laura Finch', meta: 'Nov 26, 10:24', done: true },
  { id: 'i2', title: 'Verify INV-011', who: 'Sam Okoro', meta: 'Nov 26, 11:00', done: true },
  { id: 'i3', title: '92 encrypted items', who: 'Ravi Mehta', meta: 'Nov 26, 13:00', done: false },
  { id: 'i4', title: '7 ext. mismatches', who: 'Laura Finch', meta: 'Nov 26, 15:30', done: false },
  { id: 'i5', title: 'Night activity', who: 'Sam Okoro', meta: 'Nov 26, 17:00', done: false },
  { id: 'i6', title: 'Shared contact', who: 'Ravi Mehta', meta: 'Nov 27, 09:00', done: false },
];

export const LIST_ITEMS = [
  {
    id: 'r1', title: 'INV-2024-011.pdf', status: 'ok', size: '1.2 MB', hits: 3, path: 'Documents › Invoices', who: 'Ravi Mehta',
  },
  {
    id: 'r2', title: 'Q3-ledger.xlsx', status: 'encrypted', size: '864 KB', hits: 7, path: 'Spreadsheets › Finance', who: 'Laura Finch',
    warning: 'Encrypted · extension mismatch', trailing: '7 hits',
  },
  {
    id: 'r3', title: 'RE: shipment to Jebel Ali.eml', status: 'ok', size: '48 KB', hits: 2, path: 'E-mail › Inbox', who: 'Sam Okoro', note: 'Reviewed',
  },
  {
    id: 'r4', title: 'IMG_20241102_0214.jpg', status: 'ok', size: '3.4 MB', hits: 0, path: 'Images › Camera roll', who: 'Ravi Mehta', note: 'Tagged',
  },
  {
    id: 'r5', title: 'backup_2024.zip', status: 'damaged', size: '210 MB', hits: 1, path: 'Archives', who: 'Laura Finch', note: 'On hold',
  },
  {
    id: 'r6', title: 'chat-store.db-wal', status: 'unsupported', size: '12 MB', hits: 0, path: 'Databases › Messaging', who: 'Sam Okoro', note: 'Not parsed',
  },
] as const;
