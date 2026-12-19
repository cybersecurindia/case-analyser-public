// Playwright checks for saved searches on the Analyse page (web/src/features/savedsearch, analyser/api/routes/search.py).
// Run against a served COPY of the demo workspace:
//   BASE=http://localhost:8880 node tests/ui/saved_search.spec.js
const { chromium } = require('playwright');
const fs = require('fs');

const BASE = process.env.BASE || 'http://localhost:8880';
const CASE_ID = process.env.CASE_ID || 'Operation-Silver-Harbour';
const SHOTS = process.env.SHOTS || '/tmp/claude-0/s/310654599290/scratchpad/redesign/saved-search';
const EXAMINER = 'Spec Saved';
const H = { 'X-Examiner': EXAMINER, 'Content-Type': 'application/json' };
fs.mkdirSync(SHOTS, { recursive: true });

const results = [];
const ok = (name, cond, extra = '') => { results.push([cond ? 'PASS' : 'FAIL', name]); console.log(cond ? 'PASS' : 'FAIL', name, extra); };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const A = (p) => `${BASE}/api/cases/${CASE_ID}${p}`;

(async () => {
  const browser = await chromium.launch();
  const errors = [];
  for (const theme of ['light', 'dark']) {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    await ctx.addInitScript(([ex, th]) => { try { localStorage.setItem('ca.examiner', ex); localStorage.setItem('ca.theme', th); localStorage.setItem('ca.theme.choice', th); localStorage.setItem('ca.fuzzy', 'true'); } catch (e) {} }, [EXAMINER, theme]);
    const page = await ctx.newPage();
    page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
    page.on('console', (m) => { if (m.type() === 'error' && !/404|409|500|Failed to load resource/.test(m.text())) errors.push(`console: ${m.text()}`); });
    const name = `Spec ${theme} transfers`;

    // ---- save: query + filters + sort + fuzzy
    const f = { category: ['PDF'] };
    await page.goto(`${BASE}/examine/cases/${CASE_ID}/analyse?q=transfer&sort=name:asc&f=${encodeURIComponent(JSON.stringify(f))}`);
    await page.waitForSelector('.ax-resbar__meta b');
    await page.getByTestId('saved-search-menu').click();
    await page.getByRole('menuitem', { name: /Save current search/ }).click();
    await page.getByTestId('saved-search-name').fill(name);
    await page.getByTestId('saved-search-desc').fill('Synthetic spec search');
    const sum = await page.getByTestId('saved-search-summary').innerText();
    ok(`${theme}: dialog summarises query, filters, sort, fuzzy`, /transfer/.test(sum) && /category: PDF/.test(sum) && /name ↑/.test(sum) && /Fuzzy\s*on/.test(sum), sum.replace(/\n/g, ' | '));
    await page.getByRole('dialog').screenshot({ path: `${SHOTS}/save-${theme}.png` });
    await page.getByTestId('saved-search-save').click();
    await page.getByRole('dialog').waitFor({ state: 'detached' });
    let list = await (await page.request.get(A('/saved-searches'), { headers: H })).json();
    let s = list.find((x) => x.name === name);
    ok(`${theme}: saved server-side with all settings`, s && s.description === 'Synthetic spec search' && s.query.q === 'transfer'
      && s.query.fuzzy === true && s.query.sort?.field === 'name' && s.query.filters?.category?.[0] === 'PDF' && s.query.page === undefined, JSON.stringify(s));

    // ---- re-open from the menu after clearing
    await page.goto(`${BASE}/examine/cases/${CASE_ID}/analyse`);
    await page.evaluate(() => localStorage.setItem('ca.fuzzy', 'false'));
    await page.reload();
    await page.waitForSelector('.ax-resbar__meta b');
    await page.getByTestId('saved-search-menu').click();
    await page.getByRole('menuitem', { name: new RegExp(name) }).click();
    await sleep(600);
    const url = new URL(page.url());
    const fz = await page.evaluate(() => localStorage.getItem('ca.fuzzy'));
    ok(`${theme}: re-open restores query, filters, sort and fuzzy`, url.searchParams.get('q') === 'transfer' && url.searchParams.get('sort') === 'name:asc'
      && /PDF/.test(url.searchParams.get('f') || '') && fz === 'true', `${url.search} fuzzy=${fz}`);

    // ---- manage: rename + delete
    await page.getByTestId('saved-search-menu').click();
    await page.getByRole('menuitem', { name: /Manage saved searches/ }).click();
    const row = page.getByTestId('saved-search-row').filter({ hasText: name });
    await row.waitFor();
    await page.getByRole('dialog').screenshot({ path: `${SHOTS}/manage-${theme}.png` });
    await row.getByRole('button', { name: `Rename ${name}` }).click();
    await page.getByTestId('saved-search-rename').fill(`${name} (renamed)`);
    await page.getByTestId('saved-search-rename-save').click();
    await page.getByTestId('saved-search-row').filter({ hasText: `${name} (renamed)` }).waitFor();
    list = await (await page.request.get(A('/saved-searches'), { headers: H })).json();
    s = list.find((x) => x.id === s.id);
    ok(`${theme}: renamed`, s && s.name === `${name} (renamed)` && s.description === 'Synthetic spec search', JSON.stringify(s));
    const row2 = page.getByTestId('saved-search-row').filter({ hasText: `${name} (renamed)` });
    await row2.getByRole('button', { name: `Delete ${name} (renamed)` }).click();
    await page.getByTestId('saved-search-delete-confirm').click();
    await row2.waitFor({ state: 'detached' });
    list = await (await page.request.get(A('/saved-searches'), { headers: H })).json();
    ok(`${theme}: deleted`, !list.some((x) => x.id === s.id));
    const audit = await (await page.request.get(A('/audit?limit=50'), { headers: H })).json();
    const acts = (audit.items || audit || []).map((a) => a.action);
    ok(`${theme}: save / rename / delete audited`, ['search.save', 'search.update', 'search.delete'].every((a) => acts.includes(a)), acts.slice(0, 12).join(','));
    await page.keyboard.press('Escape');
    await ctx.close();
  }
  ok('no page errors', errors.length === 0, errors.join('\n'));
  await browser.close();
  const fails = results.filter((r) => r[0] === 'FAIL').length;
  console.log(`${results.length - fails}/${results.length} passed`);
  process.exit(fails ? 1 : 0);
})();
