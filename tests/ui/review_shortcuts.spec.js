// Playwright checks for keyboard review shortcuts + tag statistics (web/src/features/tagkeys,
// analyser/features/tag_stats.py). Run against a served COPY of the demo workspace:
//   BASE=http://localhost:8803 node tests/ui/review_shortcuts.spec.js
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const BASE = process.env.BASE || 'http://localhost:8803';
const CASE_ID = process.env.CASE_ID || 'Operation-Silver-Harbour';
const SHOTS = process.env.SHOTS || '/tmp/claude-0/s/310654599290/scratchpad/redesign/tag-shortcuts-stats';
const EXAMINER = 'Spec Examiner';
const H = { 'X-Examiner': EXAMINER, 'Content-Type': 'application/json' };
fs.mkdirSync(SHOTS, { recursive: true });

const results = [];
const ok = (name, cond, extra = '') => { results.push([cond ? 'PASS' : 'FAIL', name]); console.log(cond ? 'PASS' : 'FAIL', name, extra); };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const A = (p) => `${BASE}/api/cases/${CASE_ID}${p}`;

async function itemTags(page, id) {
  const d = await (await page.request.get(A(`/items/${id}`), { headers: H })).json();
  return d.tags.map((t) => t.id);
}
async function until(fn, ms = 6000) {
  const end = Date.now() + ms;
  while (Date.now() < end) { if (await fn()) return true; await sleep(100); }
  return false;
}
const currentItem = (page) => Number(new URL(page.url()).searchParams.get('item'));

(async () => {
  const browser = await chromium.launch();
  const errors = [];
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 860 } });
  await ctx.addInitScript((ex) => { try { localStorage.setItem('ca.examiner', ex); localStorage.setItem('ca.theme', 'light'); } catch (e) {} }, EXAMINER);
  const page = await ctx.newPage();
  page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
  page.on('console', (m) => { if (m.type() === 'error' && !/404|500|Failed to load resource/.test(m.text())) errors.push(`console: ${m.text()}`); });

  // a tag to put on key 1
  // fresh tag each run (the spec can be re-run against the same workspace)
  for (const t of await (await page.request.get(A('/tags'), { headers: H })).json()) {
    if (t.name === 'Spec Relevant') await page.request.delete(A(`/tags/${t.id}`), { headers: H });
  }
  const tag = await (await page.request.post(A('/tags'), { headers: H, data: { name: 'Spec Relevant' } })).json();
  ok('tag created', !!tag.id);

  await page.goto(`${BASE}/examine/cases/${CASE_ID}/analyse`);
  await page.waitForSelector('.res-row[role=option]');
  await page.locator('.res-row[role=option]').first().click();
  await page.waitForSelector('.tk-strip');
  ok('strip shown in detail pane', await page.locator('.tk-strip').isVisible());

  // choose key 1 in the Review keys dialog
  await page.locator('.tk-strip').getByRole('button', { name: /Review keys|Keys/ }).click();
  await page.getByRole('button', { name: /Tag for key 1/ }).click();
  await page.locator('.ui-pillselect__opt', { hasText: 'Spec Relevant' }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Save' }).click();
  const sc = await (await page.request.get(A('/tag-shortcuts'), { headers: H })).json();
  ok('favourite stored server-side per examiner', await until(async () => {
    const s = await (await page.request.get(A('/tag-shortcuts'), { headers: H })).json();
    return s.slots[0].tag_id === tag.id && s.user === EXAMINER;
  }), JSON.stringify(sc.slots[0]));
  const key1 = page.locator('.tk-key').first();
  await key1.waitFor();
  ok('strip key has aria-keyshortcuts', (await key1.getAttribute('aria-keyshortcuts')) === '1 Shift+1');

  // key 1 toggles on the current item
  await page.locator('.ax-vlist').first().focus();
  const id1 = currentItem(page);
  await page.keyboard.press('1');
  ok('key 1: optimistic pressed state', await until(async () => (await key1.getAttribute('aria-pressed')) === 'true', 2000));
  ok('key 1: tag applied on the server', await until(async () => (await itemTags(page, id1)).includes(tag.id)));
  await page.keyboard.press('1');
  ok('key 1 again: tag removed', await until(async () => !(await itemTags(page, id1)).includes(tag.id)));

  // Shift+1 applies and moves to the next item
  await page.keyboard.press('Shift+Digit1');
  ok('Shift+1: tag applied', await until(async () => (await itemTags(page, id1)).includes(tag.id)));
  ok('Shift+1: moved to the next item', await until(async () => currentItem(page) !== id1 && currentItem(page) > 0), `${id1} -> ${currentItem(page)}`);
  const id2 = currentItem(page);
  await page.keyboard.press('k');
  ok('K: previous result', await until(async () => currentItem(page) === id1));
  await page.keyboard.press('j');
  ok('J: next result', await until(async () => currentItem(page) === id2));

  // never while typing in the search box
  const search = page.getByRole('searchbox').first();
  await search.click();
  await page.keyboard.press('1');
  await sleep(600);
  ok('typing 1 in the search box does not tag', !(await itemTags(page, id2)).includes(tag.id));
  await search.fill('');
  await page.locator('.ax-vlist').first().focus();

  // rollback on server error
  await page.route('**/tag-items', (r) => r.fulfill({ status: 500, contentType: 'application/json', body: '{"detail":"simulated failure"}' }));
  await page.keyboard.press('1');
  ok('error: optimistic state rolled back', await until(async () => (await page.locator('.tk-key').first().getAttribute('aria-pressed')) === 'false', 4000));
  ok('error: toast shown', await until(async () => (await page.getByText('simulated failure').count()) > 0, 3000));
  await page.unroute('**/tag-items');

  // cheat sheet
  await page.keyboard.press('?');
  const dlg = page.getByRole('dialog', { name: /Review keyboard shortcuts/ });
  ok('? opens the cheat sheet', await until(async () => dlg.isVisible(), 2000));
  ok('cheat sheet lists favourite tag', (await dlg.getByText('Spec Relevant').count()) > 0);
  await page.screenshot({ path: path.join(SHOTS, 'cheatsheet-light.png') });
  await page.keyboard.press('1');           // dialog open: no tagging
  await sleep(500);
  ok('keys do not fire while a dialog is open', !(await itemTags(page, id2)).includes(tag.id));
  await page.keyboard.press('Escape');
  ok('Escape closes the cheat sheet', await until(async () => !(await dlg.isVisible()), 2000));
  await page.screenshot({ path: path.join(SHOTS, 'analyse-strip-light.png') });

  // audit
  const audit = await (await page.request.get(A('/audit?page_size=200'), { headers: H })).json();
  const rows = audit.items || audit;
  ok('tag changes audited', JSON.stringify(rows).includes('tag.add') && JSON.stringify(rows).includes('tag.shortcuts'));

  // Overview card -> Analyse filtered by tag
  await page.goto(`${BASE}/examine/cases/${CASE_ID}/overview`);
  const card = page.locator('.tk-ovcard');
  ok('Overview Tags card', await until(async () => card.isVisible(), 8000));
  await card.scrollIntoViewIfNeeded();
  await page.screenshot({ path: path.join(SHOTS, 'overview-card-light.png') });
  await card.locator('.tk-row', { hasText: 'Spec Relevant' }).click();
  ok('card row opens Analyse filtered by the tag', await until(async () => /analyse/.test(page.url()) && decodeURIComponent(page.url()).includes(String(tag.id))));

  // statistics page + review progress
  await page.goto(`${BASE}/examine/cases/${CASE_ID}/tag-stats`);
  await page.getByRole('heading', { name: 'Tag statistics' }).waitFor();
  await page.getByRole('checkbox', { name: 'Spec Relevant' }).click();
  ok('review progress bars', await until(async () => (await page.getByRole('progressbar').count()) >= 2, 6000));
  await page.screenshot({ path: path.join(SHOTS, 'tag-stats-light.png'), fullPage: true });
  await page.evaluate(() => { document.documentElement.dataset.theme = 'dark'; });
  await sleep(300);
  await page.screenshot({ path: path.join(SHOTS, 'tag-stats-dark.png'), fullPage: true });
  await page.goto(`${BASE}/examine/cases/${CASE_ID}/analyse?item=${id2}`);
  await page.evaluate(() => { document.documentElement.dataset.theme = 'dark'; });
  await page.waitForSelector('.tk-strip');
  await page.screenshot({ path: path.join(SHOTS, 'analyse-strip-dark.png') });

  ok('no page errors', errors.length === 0, errors.join(' | '));
  await browser.close();
  const failed = results.filter((r) => r[0] === 'FAIL').length;
  console.log(`\n${results.length - failed}/${results.length} passed`);
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
