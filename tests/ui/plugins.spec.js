// Playwright checks for the Plugins page (web/src/features/plugins) against the REAL backend (analyser/features/plugins.py).
//   ANALYSER_DATA_DIR=/tmp/plg_app .venv/bin/python tests/ui/plugins_seed.py /tmp/plg_ws      (creates Plugins-Demo)
//   ANALYSER_DATA_DIR=/tmp/plg_app .venv/bin/python -m analyser serve --workspace /tmp/plg_ws --port 8817
//   BASE=http://localhost:8817 node tests/ui/plugins.spec.js
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const BASE = process.env.BASE || 'http://localhost:8817';
const CASE_ID = process.env.CASE_ID || 'Plugins-Demo';
const SHOTS = process.env.SHOTS || '/tmp/claude-0/s/310654599290/scratchpad/redesign/plugins';
fs.mkdirSync(SHOTS, { recursive: true });
const APP = `${BASE}/examine/cases/${CASE_ID}`;

const results = [];
const ok = (name, cond, extra = '') => { results.push([cond ? 'PASS' : 'FAIL', name]); console.log(cond ? 'PASS' : 'FAIL', name, extra); };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function menu(page, top, item) {
  await page.locator('.menubar .mb-item', { hasText: top }).first().dispatchEvent('mousedown');
  await page.waitForSelector('.cm');
  if (item) await page.locator('.cm .cm-item', { hasText: item }).first().click();
}

(async () => {
  const browser = await chromium.launch();
  const errors = [];
  for (const theme of ['light', 'dark']) {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    await ctx.addInitScript((t) => { try { localStorage.setItem('ca.examiner', 'DC Demo'); localStorage.setItem('ca.theme', t); localStorage.setItem('ca.ui2.theme', t); } catch (e) { /* */ } }, theme);
    const page = await ctx.newPage();
    page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
    page.on('console', (m) => { if (m.type() === 'error' && !/404|409|422|Failed to load resource/.test(m.text())) errors.push(`console: ${m.text()}`); });
    const T = `[${theme}]`;
    const setTheme = () => page.evaluate((t) => { document.documentElement.dataset.theme = t; }, theme);

    await page.goto(`${APP}/overview`);
    await setTheme();
    await sleep(800);
    await menu(page, 'Tools', 'Plugins');
    await page.waitForURL(/\/plugins/);
    await page.waitForSelector('.plg-row');
    await setTheme();
    ok(`${T} Tools › Plugins opens the page`, /\/plugins/.test(page.url()));
    ok(`${T} code warning shown`, /cannot be fully/i.test(await page.locator('.plg-warn').innerText()));
    ok(`${T} three example plugins listed`, (await page.locator('.plg-row').count()) === 3);
    await page.locator('.plg-row', { hasText: 'FictChat' }).click();
    await page.waitForSelector('.plg-head__title');
    await sleep(500);
    const head = await page.locator('.plg-head').innerText();
    ok(`${T} parser detail: enabled + SHA-256`, /enabled/i.test(head) && /[0-9a-f]{64}/.test(head));
    ok(`${T} permissions listed`, (await page.locator('.plg-perms li').count()) === 2);
    ok(`${T} run log has a run`, (await page.locator('.plg-table tbody tr').count()) >= 1);
    await page.screenshot({ path: path.join(SHOTS, `01-parser-${theme}.png`) });

    await page.locator('.plg-row', { hasText: 'tag items' }).click();
    await sleep(500);
    ok(`${T} enricher settings editor`, (await page.locator('.plg-settings .plg-field').count()) === 2);
    await page.locator('.plg-runmore, .plg-table button', { hasText: 'Details' }).first().click().catch(() => {});
    await sleep(300);
    await page.screenshot({ path: path.join(SHOTS, `02-enricher-${theme}.png`) });

    await page.locator('.plg-row', { hasText: 'top senders' }).click();
    await sleep(400);
    await page.getByRole('button', { name: 'Preview section' }).click();
    await page.waitForSelector('.plg-section');
    ok(`${T} report preview renders table`, /asha/.test(await page.locator('.plg-section').innerText()));
    await page.screenshot({ path: path.join(SHOTS, `03-report-${theme}.png`) });

    await page.getByRole('button', { name: 'Install plugin…' }).first().click();
    await page.waitForSelector('[role="dialog"]');
    ok(`${T} install dialog`, /plugin package/i.test(await page.locator('[role="dialog"]').innerText()));
    await page.screenshot({ path: path.join(SHOTS, `04-install-${theme}.png`) });
    await page.keyboard.press('Escape');

    await page.goto(`${APP}/reports`);
    await setTheme();
    await page.waitForSelector('text=Plugin report sections');
    ok(`${T} Reports page lists plugin report sections`, (await page.locator('.plg-replist li').count()) === 1);
    await page.locator('.plg-replist').scrollIntoViewIfNeeded();
    await page.screenshot({ path: path.join(SHOTS, `05-reports-${theme}.png`) });
    await ctx.close();
  }
  await browser.close();
  ok('no page / console errors', errors.length === 0, errors.slice(0, 5).join(' | '));
  const fail = results.filter((r) => r[0] === 'FAIL').length;
  console.log(`\n${results.length - fail}/${results.length} passed`);
  process.exit(fail ? 1 : 0);
})();
