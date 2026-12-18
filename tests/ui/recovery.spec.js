// Playwright checks for the deleted-data recovery UI (web/src/features/images/recovery.tsx): Overview counts card,
// Analyse facets / signature markers, detail-pane signature row, File-system tab recovery section, Refine dialog.
//   .venv/bin/python tests/ui/recovery_seed.py /tmp/rc_ws
//   .venv/bin/python -m analyser serve --workspace /tmp/rc_ws/recovery-case --port 8941
//   BASE=http://localhost:8941 node tests/ui/recovery.spec.js
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const BASE = process.env.BASE || 'http://localhost:8941';
const CASE_ID = process.env.CASE_ID || 'Recovery-validation';
const SHOTS = process.env.SHOTS || '/tmp/claude-0/s/310654599290/scratchpad/recovery-ui';
fs.mkdirSync(SHOTS, { recursive: true });
const results = [];
const ok = (name, cond, extra = '') => { results.push([cond ? 'PASS' : 'FAIL', name]); console.log(cond ? 'PASS' : 'FAIL', name, extra); };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function until(fn, ms = 10000) {
  for (let t = 0; t < ms; t += 150) { try { if (await fn()) return true; } catch (e) { /* retry */ } await sleep(150); }
  return false;
}

(async () => {
  const browser = await chromium.launch();
  const errors = [];
  const ctx = await browser.newContext({ viewport: { width: 1500, height: 1000 } });
  await ctx.addInitScript(() => { try { localStorage.setItem('ca.examiner', 'UI Test'); } catch (e) { /* */ } });
  const page = await ctx.newPage();
  page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
  page.on('console', (m) => { if (m.type() === 'error' && !/404|Failed to load resource/.test(m.text())) errors.push(`console: ${m.text()}`); });

  // Overview card
  await page.goto(`${BASE}/examine/cases/${CASE_ID}`);
  ok('overview shows the signatures & deleted files card', await until(async () => (await page.locator('[data-testid=recovery-counts]').count()) === 1));
  const txt = await page.locator('[data-testid=recovery-counts]').innerText().catch(() => '');
  ok('card lists overwritten and recovered counts', /Overwritten/i.test(txt) && /Recovered entries/i.test(txt), txt.replace(/\n/g, ' | ').slice(0, 200));
  await page.screenshot({ path: path.join(SHOTS, 'overview.png'), fullPage: true });

  // drill into overwritten deleted files -> Analyse
  await page.locator('[data-testid=recovery-counts] button[data-status=overwritten]').click();
  ok('drill-down opens Analyse filtered by deleted-file status', await until(async () => /analyse/.test(page.url()) && (await page.locator('.ax-irow').count()) >= 3));
  const rows = await page.locator('.ax-irow').allInnerTexts();
  ok('only overwritten entries listed', rows.some((r) => /overwr_secret1\.txt/.test(r)) && !rows.some((r) => /deleted_secret\.txt/.test(r)), rows.length);
  await page.locator('.ax-irow', { hasText: 'overwr_secret1.txt' }).first().click();
  await sleep(800);
  const fsTab = page.getByRole('tab', { name: /File system/i });
  if (await fsTab.count()) await fsTab.first().click();
  ok('File-system tab shows the recovery section', await until(async () => (await page.locator('[data-testid=recovery-section]').count()) === 1));
  const sec = await page.locator('[data-testid=recovery-section]').innerText().catch(() => '');
  ok('overwritten warning + metadata-carving provenance shown', /not presented/.test(sec) && /Recovered by metadata carving/i.test(sec) && /offset/.test(sec), sec.replace(/\n/g, ' | ').slice(0, 220));
  await page.screenshot({ path: path.join(SHOTS, 'detail-recovery.png') });

  // signature facet + marker
  await page.goto(`${BASE}/examine/cases/${CASE_ID}/analyse`);
  ok('Analyse shows the Signature facet', await until(async () => (await page.getByText('Signature', { exact: true }).count()) >= 1));
  await page.screenshot({ path: path.join(SHOTS, 'analyse.png') });

  // Refine dialog on the Evidence page
  await page.goto(`${BASE}/examine/cases/${CASE_ID}/evidence`);
  ok('Evidence page offers Refine', await until(async () => (await page.locator('[data-testid=refine-open]').count()) >= 1));
  await page.locator('[data-testid=refine-open]').first().click();
  ok('Refine dialog lists the steps', await until(async () => (await page.locator('[data-testid=refine-dialog] input[type=checkbox]').count()) >= 7));
  await page.screenshot({ path: path.join(SHOTS, 'refine-dialog.png') });
  ok('no page errors', errors.length === 0, errors.slice(0, 3).join(' / '));
  await browser.close();
  const fail = results.filter((r) => r[0] === 'FAIL').length;
  console.log(`\n${results.length - fail}/${results.length} passed`);
  process.exit(fail ? 1 : 0);
})();
