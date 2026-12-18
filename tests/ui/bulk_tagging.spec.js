// Playwright checks for bulk tagging (web/src/features/bulktag, analyser/features/bulk_tagging.py).
// Run against a served COPY of the demo workspace:
//   BASE=http://localhost:8801 node tests/ui/bulk_tagging.spec.js
const { chromium } = require('playwright');
const fs = require('fs');

const BASE = process.env.BASE || 'http://localhost:8801';
const CASE_ID = process.env.CASE_ID || 'Operation-Silver-Harbour';
const SHOTS = process.env.SHOTS || '/tmp/claude-0/s/310654599290/scratchpad/redesign/bulk-tagging';
const EXAMINER = 'Spec Bulk';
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
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, acceptDownloads: true });
    await ctx.addInitScript(([ex, th]) => { try { localStorage.setItem('ca.examiner', ex); localStorage.setItem('ca.theme', th); localStorage.setItem('ca.theme.choice', th); } catch (e) {} }, [EXAMINER, theme]);
    const page = await ctx.newPage();
    page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
    page.on('console', (m) => { if (m.type() === 'error' && !/404|409|500|Failed to load resource/.test(m.text())) errors.push(`console: ${m.text()}`); });
    const tagName = `Spec Bulk ${theme}`;
    const tag = await (await page.request.post(A('/tags'), { headers: H, data: { name: tagName } })).json();

    // ---- Tag all N results (category = PDF) with preview
    await page.goto(`${BASE}/examine/cases/${CASE_ID}/analyse?f=${encodeURIComponent(JSON.stringify({ category: ['PDF'] }))}`);
    await page.waitForSelector('.res-row[role=option]');
    await page.getByTestId('analyse-bulktag-menu').click();
    await page.getByRole('menuitem', { name: /Tag all .* results/ }).click();
    await page.getByTestId('bulk-tag-select').selectOption(String(tag.id));
    await page.getByTestId('bulk-preview').waitFor();
    const pv = await page.getByTestId('bulk-preview').innerText();
    ok(`${theme}: preview shows counts`, /Will be tagged/.test(pv) && /Targeted/.test(pv), pv.replace(/\n/g, ' | '));
    await page.getByRole('dialog').screenshot({ path: `${SHOTS}/preview-${theme}.png` });
    await page.getByTestId('bulk-apply').click();
    await page.getByRole('dialog').waitFor({ state: 'detached' });
    const t1 = (await (await page.request.get(A('/tags'), { headers: H })).json()).find((t) => t.id === tag.id);
    ok(`${theme}: all PDFs tagged server-side`, t1.count > 10, String(t1.count));

    // ---- history + undo
    await page.getByTestId('analyse-bulktag-menu').click();
    await page.getByRole('menuitem', { name: /Recent tag changes/ }).click();
    await page.getByTestId('tag-history').waitFor();
    await page.getByRole('button', { name: /^Undo batch/ }).first().click();
    await page.getByTestId('tag-undo-confirm').waitFor();
    await page.getByRole('dialog').screenshot({ path: `${SHOTS}/history-${theme}.png` });
    await page.getByTestId('tag-undo-confirm').click();
    let t2;
    for (let i = 0; i < 40; i++) { t2 = (await (await page.request.get(A('/tags'), { headers: H })).json()).find((t) => t.id === tag.id); if (!t2.count) break; await sleep(100); }
    ok(`${theme}: undo removed the batch`, t2.count === 0, String(t2.count));
    await page.keyboard.press('Escape');

    // ---- Tag from list
    const items = (await (await page.request.post(A('/search'), { headers: H, data: { filters: { category: ['PDF'] }, page_size: 3 } })).json()).items;
    const det = await (await page.request.get(A(`/items/${items[0].id}`), { headers: H })).json();
    const text = [det.md5 || det.item?.md5 || String(items[0].id), String(items[1].id), '/no/such/file.pdf', 'ffffffffffffffffffffffffffffffff'].join('\n');
    await page.getByTestId('analyse-bulktag-menu').click();
    await page.getByRole('menuitem', { name: /Tag from a list/ }).click();
    await page.getByTestId('taglist-text').fill(text);
    await page.getByTestId('taglist-resolve').click();
    await page.getByTestId('taglist-unmatched').waitFor();
    const un = await page.getByTestId('taglist-unmatched').innerText();
    ok(`${theme}: list shows unmatched`, /no\/such\/file/.test(un) && /ffff/.test(un), un.replace(/\n/g, ' | '));
    await page.getByRole('dialog').screenshot({ path: `${SHOTS}/list-${theme}.png` });
    const [dl] = await Promise.all([page.waitForEvent('download'), page.getByRole('dialog').getByRole('button', { name: 'CSV' }).click()]);
    const csv = fs.readFileSync(await dl.path(), 'utf8');
    ok(`${theme}: unmatched CSV downloads`, /value,kind,reason/.test(csv) && /no\/such\/file/.test(csv));
    await page.keyboard.press('Escape');

    // ---- groups in tag manager
    await page.goto(`${BASE}/examine/cases/${CASE_ID}/tags`);
    await page.getByTestId('tag-groups').waitFor();
    if (theme === 'light') {
      await page.getByLabel('New tag group name').fill('Spec Relevance');
      await page.getByTestId('tag-groups').getByRole('button', { name: 'Add group' }).click();
      await page.getByLabel('Add a tag to Spec Relevance').waitFor();
      await page.getByLabel('Add a tag to Spec Relevance').selectOption({ label: tagName });
      await sleep(500);
    }
    const groups = await (await page.request.get(A('/tag-groups'), { headers: H })).json();
    const g = groups.find((x) => x.name === 'Spec Relevance');
    ok(`${theme}: exclusive group created with the tag`, g && g.exclusive && g.tag_ids.length >= 1, JSON.stringify(g));
    await page.getByTestId('tag-groups').screenshot({ path: `${SHOTS}/groups-${theme}.png` });
    await ctx.close();
  }
  ok('no page errors', errors.length === 0, errors.join('\n'));
  await browser.close();
  const fails = results.filter((r) => r[0] === 'FAIL').length;
  console.log(`${results.length - fails}/${results.length} passed`);
  process.exit(fails ? 1 : 0);
})();
