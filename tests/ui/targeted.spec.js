// Targeted processing UX (web/src/features/targeted): per-source one-click scope, Processing scope card, review.
// BASE=http://localhost:8862 node tests/ui/targeted.spec.js   (server: python -m analyser serve --workspace <ews>)
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const BASE = process.env.BASE || 'http://localhost:8862';
const S = '/tmp/claude-0/s/310654599290/scratchpad';
const SHOTS = path.join(S, 'redesign', 'targeted');
const SRC = process.env.SRC || path.join(S, 'tgt', 'srcfolder');
const CASE_ID = process.env.CASE_ID || 'Operation-Silver-Harbour';
fs.mkdirSync(SHOTS, { recursive: true });
const results = [];
const ok = (n, c, x = '') => { results.push(c); console.log(c ? 'PASS' : 'FAIL', n, x); };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function until(f, ms = 8000) { const t = Date.now(); while (Date.now() - t < ms) { try { if (await f()) return true; } catch (e) { /* retry */ } await sleep(150); } return false; }

(async () => {
  const browser = await chromium.launch();
  const errors = [];
  for (const theme of ['light', 'dark']) {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    await ctx.addInitScript((t) => { try { localStorage.setItem('cp.theme.v2', t); localStorage.setItem('ca.theme.choice', t); localStorage.setItem('ca.examiner', 'Examiner One'); } catch (e) {} }, theme);
    const page = await ctx.newPage();
    page.on('pageerror', (e) => errors.push(String(e)));
    await page.goto(`${BASE}/process/?case=${CASE_ID}&add=1`);
    await page.evaluate((t) => { document.documentElement.dataset.theme = t; }, theme);
    const input = page.locator('input[placeholder*="Folder"], input[placeholder*="folder"]').first();
    ok(`[${theme}] add-evidence wizard`, await until(async () => (await input.count()) > 0));
    await input.fill(SRC);
    await page.locator('button[type="submit"]', { hasText: 'Add' }).first().click();
    const scope = page.locator('[data-testid="source-scope"]');
    ok(`[${theme}] per-source scope offered`, await until(async () => (await scope.count()) > 0));
    await scope.getByText('Analyse remote access only').click();
    ok(`[${theme}] one click selects remote access`, await until(async () => /Only remote-access tools/.test(await scope.innerText())));
    await sleep(800);
    await page.screenshot({ path: path.join(SHOTS, `sources-${theme}.png`) });
    await page.locator('button', { hasText: 'Next: Processing options' }).click();
    const card = page.locator('[data-testid="processing-scope"]');
    ok(`[${theme}] Processing scope card`, await until(async () => (await card.count()) > 0));
    await card.getByText('Targeted — selected modules only').click();
    ok(`[${theme}] modules + skipped list`, await until(async () => /Remote access & file transfers/.test(await card.innerText()) && /Skipped in targeted mode/.test(await card.innerText())));
    await sleep(600);
    await page.screenshot({ path: path.join(SHOTS, `options-${theme}.png`) });
    await page.locator('button', { hasText: 'Next: Review' }).click();
    ok(`[${theme}] review states targeted scope`, await until(async () => /Targeted: Remote access/.test(await page.locator('.pp-wiz__body').innerText())));
    await page.screenshot({ path: path.join(SHOTS, `review-${theme}.png`) });
    await ctx.close();
  }
  ok('no page errors', errors.length === 0, errors.join(' | '));
  await browser.close();
  const n = results.filter(Boolean).length;
  console.log(`\n${n}/${results.length} passed`);
  process.exit(n === results.length ? 0 : 1);
})();
