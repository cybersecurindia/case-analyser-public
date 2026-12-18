// Playwright checks for the key-evidence star (web/src/features/keyevidence): list rows, thumbnail tiles, detail
// header, chat bubbles, artifact rows, bulk star (checked items and "Star all N results"), persistence after reload,
// the Analyse "Key evidence" filter, and light/dark screenshots.
// Needs a WRITABLE copy of the demo workspace:
//   BASE=http://localhost:8805 node tests/ui/key_evidence.spec.js
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const BASE = process.env.BASE || 'http://localhost:8805';
const CASE_ID = process.env.CASE_ID || 'Operation-Silver-Harbour';
const SHOTS = process.env.SHOTS || '/tmp/claude-0/s/310654599290/scratchpad/redesign/key-evidence-ui';
fs.mkdirSync(SHOTS, { recursive: true });
const API = `${BASE}/api/cases/${CASE_ID}`;
const APP = `${BASE}/examine/cases/${CASE_ID}`;

const results = [];
const ok = (name, cond, extra = '') => { results.push([cond ? 'PASS' : 'FAIL', name, extra]); console.log(cond ? 'PASS' : 'FAIL', name, extra); };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function api(method, p, body) {
  const r = await fetch(API + p, { method, headers: { 'Content-Type': 'application/json', 'X-Examiner': 'UI test' }, body: body ? JSON.stringify(body) : undefined });
  return r.json();
}
async function status(items = [], artifacts = []) {
  return api('GET', `/key-evidence/status?items=${items.join(',')}&artifacts=${artifacts.join(',')}`);
}
async function clearAll() {
  const l = await api('GET', '/key-evidence?page_size=1000');
  const targets = (l.items || []).map((e) => ({ kind: e.kind, id: e.target_id }));
  if (targets.length) await api('POST', '/key-evidence/remove', { targets });
}
const starOf = (scope) => scope.locator('button.ke-star').first();

(async () => {
  await clearAll();
  const browser = await chromium.launch();
  const errors = [];
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  await ctx.addInitScript(() => { try { localStorage.setItem('ca.examiner', 'DS Kerr'); localStorage.setItem('ca.theme.v', '"light"'); } catch (e) {} });
  const page = await ctx.newPage();
  page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
  page.on('console', (m) => { if (m.type() === 'error' && !/404|Failed to load resource/.test(m.text())) errors.push(`console: ${m.text()}`); });
  let statusRequests = 0;
  page.on('request', (r) => { if (r.url().includes('/key-evidence/status')) statusRequests++; });

  // ------------------------------------------------------------ list rows
  await page.goto(`${APP}/analyse`);
  await page.waitForSelector('.ax-vslot.res-row');
  await sleep(600);
  const rows = page.locator('.ax-vslot.res-row');
  const nRows = await rows.count();
  ok('one batched status request for the visible page', statusRequests >= 1 && statusRequests <= 2, `${statusRequests} request(s) for ${nRows} rows`);
  const row0 = rows.nth(0);
  const id0 = Number((await row0.getAttribute('id')).replace('ax-opt-', ''));
  const s0 = starOf(row0);
  ok('row star present, not pressed', (await s0.getAttribute('aria-pressed')) === 'false');
  ok('row star has accessible name', /key evidence/i.test(await s0.getAttribute('aria-label') || ''), await s0.getAttribute('aria-label'));
  await row0.hover();
  await s0.click();
  await page.waitForFunction((id) => document.querySelector(`#ax-opt-${id} button.ke-star`)?.getAttribute('aria-pressed') === 'true', id0);
  ok('row star toggles on (filled)', (await s0.getAttribute('aria-pressed')) === 'true' && (await s0.getAttribute('class')).includes('is-on'));
  await sleep(300);
  ok('row star persisted on server', (await status([id0])).items[String(id0)] === true);
  ok('clicking the star does not select the row', (await row0.getAttribute('aria-selected')) === 'false');
  await page.screenshot({ path: path.join(SHOTS, 'list-light.png') });

  // keyboard focus is visible
  await s0.focus();
  await page.keyboard.press('Shift+Tab'); await page.keyboard.press('Tab');
  const outline = await page.evaluate(() => getComputedStyle(document.activeElement).outlineStyle);
  ok('star shows a visible focus ring', outline !== 'none', outline);

  // ------------------------------------------------------------ persistence after reload
  await page.reload();
  await page.waitForSelector(`#ax-opt-${id0} button.ke-star`);
  await page.waitForFunction((id) => document.querySelector(`#ax-opt-${id} button.ke-star`)?.getAttribute('aria-pressed') === 'true', id0, { timeout: 5000 }).catch(() => {});
  ok('star persisted after reload', (await page.locator(`#ax-opt-${id0} button.ke-star`).getAttribute('aria-pressed')) === 'true');

  // ------------------------------------------------------------ detail header
  await row0.click();
  await page.waitForSelector('.ax-dp__actions button.ke-star');
  const ds = page.locator('.ax-dp__actions button.ke-star');
  ok('detail star reflects row state (shared cache)', (await ds.getAttribute('aria-pressed')) === 'true');
  await ds.click();
  await page.waitForFunction((id) => document.querySelector(`#ax-opt-${id} button.ke-star`)?.getAttribute('aria-pressed') === 'false', id0);
  ok('detail star toggles off and the row star follows', (await ds.getAttribute('aria-pressed')) === 'false');
  await sleep(300);
  ok('removal persisted on server', (await status([id0])).items[String(id0)] === false);
  await ds.click();
  await sleep(400);
  ok('detail star toggles on again', (await status([id0])).items[String(id0)] === true);
  await page.screenshot({ path: path.join(SHOTS, 'detail-light.png') });

  // ------------------------------------------------------------ Key evidence filter
  await page.locator('.ax-resbar__tools button', { hasText: 'Key evidence' }).click();
  await page.waitForFunction(() => /\b1\b/.test(document.querySelector('.ax-resbar__meta')?.textContent || ''), null, { timeout: 5000 }).catch(() => {});
  const meta = await page.locator('.ax-resbar__meta').innerText();
  ok('Key evidence filter shows starred items only', /^1 result/.test(meta.trim()), meta);
  ok('filter chip shown', await page.locator('.ax-chips', { hasText: 'Key evidence' }).count() === 1);
  await page.goto(`${APP}/analyse`);
  await page.waitForSelector('.ax-vslot.res-row');

  // ------------------------------------------------------------ bulk star (checked items)
  const ids = [];
  for (let i = 1; i <= 3; i++) {
    const r = rows.nth(i);
    ids.push(Number((await r.getAttribute('id')).replace('ax-opt-', '')));
    await r.locator('.ax-check').click();
  }
  await page.waitForSelector('.ax-bulkbar');
  const bulkStar = page.locator('.ax-bulkbar button.ke-bulk');
  ok('bulk bar has Star beside Tag', await bulkStar.count() === 1 && (await page.locator('.ax-bulkbar').innerText()).match(/Tag[\s\S]*Star/) !== null);
  await page.screenshot({ path: path.join(SHOTS, 'bulkbar-light.png') });
  await bulkStar.click();
  await page.waitForSelector('.toast, [role="status"]', { timeout: 5000 }).catch(() => {});
  await sleep(600);
  const st3 = await status(ids);
  ok('bulk star marks the checked items', ids.every((i) => st3.items[String(i)] === true), JSON.stringify(st3.items));
  await page.waitForFunction((xs) => xs.every((id) => document.querySelector(`#ax-opt-${id} button.ke-star`)?.getAttribute('aria-pressed') === 'true'), ids, { timeout: 5000 }).catch(() => {});
  ok('row stars updated after bulk star', (await page.locator(`#ax-opt-${ids[0]} button.ke-star`).getAttribute('aria-pressed')) === 'true');

  // ------------------------------------------------------------ star all N results (with confirm)
  await page.goto(`${APP}/analyse?q=${encodeURIComponent('invoice')}`);
  await page.waitForSelector('.ax-vslot.res-row');
  const allBtn = page.locator('.ax-resbar__tools button.ke-bulk');
  const label = await allBtn.innerText();
  const n = Number((label.match(/Star all ([\d,]+)/) || [])[1]?.replace(/,/g, ''));
  ok('"Star all N results" shown in the results header', n > 0, label);
  await allBtn.click();
  await page.waitForSelector('[role="dialog"]');
  const dlg = page.locator('[role="dialog"]');
  ok('confirm dialog states the count', (await dlg.innerText()).includes(`Mark ${n.toLocaleString('en-GB')}`) || (await dlg.innerText()).includes(`Mark ${n}`), (await dlg.innerText()).split('\n')[0]);
  await page.screenshot({ path: path.join(SHOTS, 'star-all-confirm-light.png') });
  await dlg.locator('button', { hasText: /^Mark / }).click();
  await page.waitForSelector('[role="dialog"]', { state: 'detached', timeout: 8000 }).catch(() => {});
  await sleep(500);
  const resIds = await page.$$eval('.ax-vslot.res-row', (els) => els.map((e) => Number(e.id.replace('ax-opt-', ''))));
  const stAll = await status(resIds);
  ok('star all marks every result', resIds.length > 0 && resIds.every((i) => stAll.items[String(i)] === true), `${resIds.length} visible`);

  // ------------------------------------------------------------ thumbnail grid
  await page.goto(`${APP}/analyse?view=grid&f=${encodeURIComponent(JSON.stringify({ category: ['Picture'] }))}`);
  await page.waitForSelector('.ax-thumb');
  const tile = page.locator('.ax-thumb').nth(0);
  const tid = Number((await tile.getAttribute('id')).replace('ax-opt-', ''));
  const ts = starOf(tile);
  const hiddenBefore = await ts.evaluate((e) => getComputedStyle(e).opacity);
  await tile.hover();
  await sleep(250);
  const shownOnHover = await ts.evaluate((e) => getComputedStyle(e).opacity);
  ok('tile star hidden until hover', hiddenBefore === '0' && shownOnHover === '1', `${hiddenBefore} → ${shownOnHover}`);
  await ts.click();
  await sleep(500);
  ok('tile star toggles', (await status([tid])).items[String(tid)] === true && (await ts.getAttribute('aria-pressed')) === 'true');
  await page.mouse.move(5, 5);
  await sleep(250);
  ok('starred tile star stays visible', (await ts.evaluate((e) => getComputedStyle(e).opacity)) === '1');
  await page.screenshot({ path: path.join(SHOTS, 'grid-light.png') });

  // ------------------------------------------------------------ chat bubble
  await page.goto(`${APP}/conversations`);
  await page.waitForSelector('.xa-msg[data-aid] .xa-bubble');
  const msg = page.locator('.xa-msg[data-aid]:not(.xa-msg--system)').nth(1);
  const aid = Number(await msg.getAttribute('data-aid'));
  await msg.hover();
  const bs = starOf(msg);
  await bs.click();
  await sleep(500);
  ok('bubble star toggles (artifact)', (await status([], [aid])).artifacts[String(aid)] === true && (await bs.getAttribute('aria-pressed')) === 'true');
  ok('bubble star click does not select the message', (await msg.getAttribute('aria-selected')) === 'false');
  await page.screenshot({ path: path.join(SHOTS, 'chat-light.png') });
  await page.reload();
  await page.waitForSelector(`.xa-msg[data-aid="${aid}"] button.ke-star`);
  await sleep(500);
  ok('bubble star persisted after reload', (await page.locator(`.xa-msg[data-aid="${aid}"] button.ke-star`).getAttribute('aria-pressed')) === 'true');

  // ------------------------------------------------------------ artifacts page rows
  await page.goto(`${APP}/artifacts`);
  await page.waitForSelector('.art-row');
  const ar = page.locator('.art-row').nth(0);
  await ar.hover();
  const as = starOf(ar);
  const arId = Number(await as.getAttribute('data-ke-id'));
  await as.click();
  await sleep(500);
  ok('artifact row star toggles', (await status([], [arId])).artifacts[String(arId)] === true);
  await page.screenshot({ path: path.join(SHOTS, 'artifacts-light.png') });

  // ------------------------------------------------------------ dark theme screenshots
  await page.evaluate(() => { document.documentElement.dataset.theme = 'dark'; });
  await page.screenshot({ path: path.join(SHOTS, 'artifacts-dark.png') });
  await page.goto(`${APP}/analyse`);
  await page.waitForSelector('.ax-vslot.res-row');
  await page.evaluate(() => { document.documentElement.dataset.theme = 'dark'; });
  await page.locator('.ax-vslot.res-row').nth(0).click();
  await page.waitForSelector('.ax-dp__actions button.ke-star');
  await sleep(500);
  await page.screenshot({ path: path.join(SHOTS, 'list-detail-dark.png') });
  await page.goto(`${APP}/analyse?view=grid&f=${encodeURIComponent(JSON.stringify({ category: ['Picture'] }))}`);
  await page.waitForSelector('.ax-thumb');
  await page.evaluate(() => { document.documentElement.dataset.theme = 'dark'; });
  await sleep(500);
  await page.screenshot({ path: path.join(SHOTS, 'grid-dark.png') });
  await page.goto(`${APP}/conversations`);
  await page.waitForSelector('.xa-msg[data-aid] .xa-bubble');
  await page.evaluate(() => { document.documentElement.dataset.theme = 'dark'; });
  await sleep(500);
  await page.screenshot({ path: path.join(SHOTS, 'chat-dark.png') });

  // ------------------------------------------------------------ optimistic rollback on error
  await page.goto(`${APP}/analyse`);
  await page.waitForSelector('.ax-vslot.res-row');
  await page.route('**/key-evidence', (r) => (r.request().method() === 'POST' ? r.fulfill({ status: 403, contentType: 'application/json', body: JSON.stringify({ detail: 'Read-only case' }) }) : r.continue()));
  const rr = page.locator('.ax-vslot.res-row').nth(8);
  await rr.scrollIntoViewIfNeeded();
  const rs = starOf(rr);
  const was = await rs.getAttribute('aria-pressed');
  if (was === 'false') {
    await rr.hover(); await rs.click();
    await sleep(700);
    ok('failed star rolls back', (await rs.getAttribute('aria-pressed')) === 'false');
    ok('failed star shows an error toast', (await page.locator('body').innerText()).includes('Could not mark as key evidence'));
  } else ok('failed star rolls back (row already starred; skipped)', true);
  await page.unroute('**/key-evidence');

  ok('no page errors', errors.length === 0, errors.slice(0, 3).join(' | '));
  await browser.close();
  await clearAll();
  const failed = results.filter((r) => r[0] === 'FAIL').length;
  console.log(`\n${results.length - failed}/${results.length} passed`);
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(2); });
