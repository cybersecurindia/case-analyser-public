// Playwright checks for Case Processor › RAID / multi-disk… (web/src/features/volarrays, analyser/features/volume_arrays.py).
// Real backend, built UI, synthetic md RAID-5 member images (tests/volsys_builders.py):
//   .venv/bin/python -c "import sys; sys.path.insert(0,'tests'); import volsys_builders as B, os; os.makedirs('/tmp/va_ws/_img', exist_ok=True); \
//     m,_=B.md_array('5', B.fat16(B.sample_files('ui')), 3, seed='ui'); [open(f'/tmp/va_ws/_img/disk{k+1}.raw','wb').write(x) for k,x in enumerate(m)]; \
//     from analyser.core.case import Case; Case.create('/tmp/va_ws','RAID Demo','','QA').close()"
//   (cd web && npm run build)
//   .venv/bin/python -m analyser serve --workspace /tmp/va_ws --port 8815
//   WS=/tmp/va_ws node tests/ui/volume_arrays.spec.js
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const BASE = process.env.BASE || 'http://localhost:8815';
const WS = process.env.WS || '/tmp/va_ws';
const SHOTS = process.env.SHOTS || '/tmp/claude-0/s/310654599290/scratchpad/redesign/volume-arrays';
fs.mkdirSync(SHOTS, { recursive: true });

const results = [];
const ok = (name, cond, extra = '') => { results.push([cond ? 'PASS' : 'FAIL', name]); console.log(cond ? 'PASS' : 'FAIL', name, extra); };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function until(fn, ms = 20000) {
  for (let t = 0; t < ms; t += 150) { try { if (await fn()) return true; } catch (e) { /* retry */ } await sleep(150); }
  return false;
}

(async () => {
  const cases = await (await fetch(`${BASE}/api/cases`)).json();
  const cid = (cases.cases || cases)[0].id;
  const imgs = [1, 2, 3].map((k) => path.join(WS, '_img', `disk${k}.raw`));
  const browser = await chromium.launch();
  const errors = [];
  for (const theme of ['light', 'dark']) {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    await ctx.addInitScript((t) => { try { localStorage.setItem('cp.theme.v2', t); localStorage.setItem('ca.examiner', 'Examiner One'); } catch (e) {} }, theme);
    const page = await ctx.newPage();
    page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
    page.on('console', (m) => { if (m.type() === 'error' && !/404|400|409|Failed to load resource/.test(m.text())) errors.push(`console: ${m.text()}`); });
    await page.goto(`${BASE}/process/?case=${encodeURIComponent(cid)}`);
    await page.evaluate((t) => { document.documentElement.dataset.theme = t; }, theme);
    const nav = page.getByText('RAID / multi-disk…').first();
    ok(`[${theme}] sidebar offers "RAID / multi-disk…"`, await until(async () => (await nav.count()) >= 1));
    await nav.click();
    ok(`[${theme}] tool opens`, await until(async () => (await page.getByLabel('Member image paths').count()) === 1));
    const members = theme === 'light' ? imgs.slice(0, 2) : imgs;   // light: degraded (2 of 3)
    await page.getByLabel('Member image paths').fill(members.join('\n'));
    await page.getByRole('button', { name: /Find RAID/ }).click();
    ok(`[${theme}] md group suggested`, await until(async () => /Linux md RAID/.test(await page.locator('.va-groups').innerText())));
    const txt = await page.locator('.va-groups').innerText();
    ok(`[${theme}] completeness shown`, theme === 'light' ? /members missing/.test(txt) && /degraded/.test(txt) : /complete/.test(txt), txt.slice(0, 120));
    await page.screenshot({ path: path.join(SHOTS, `scan-${theme}.png`), fullPage: true });
    await page.locator('.va-group').getByRole('button', { name: 'Create array evidence' }).click();
    ok(`[${theme}] descriptor saved and opens as FAT`, await until(async () => /Array evidence saved/.test(await page.locator('body').innerText()) && /FAT/.test(await page.locator('.va-vols').innerText())));
    ok(`[${theme}] saved list updated`, await until(async () => (await page.locator('.va-saved li').count()) >= 1));
    // hardware RAID parameter test on the member data areas (1 MiB md data offset)
    await page.getByLabel('Member image paths').fill(imgs.join('\n'));
    await page.locator('.va-grid input.pp-input.is-mono').fill('1048576');
    await page.getByRole('button', { name: 'Test parameters' }).click();
    ok(`[${theme}] ranking table shown`, await until(async () => (await page.locator('.va-table tbody tr').count()) >= 1, 60000));
    await page.screenshot({ path: path.join(SHOTS, `result-${theme}.png`), fullPage: true });
    await ctx.close();
  }
  await browser.close();
  ok('no page errors', errors.length === 0, errors.join('\n'));
  const fail = results.filter((r) => r[0] === 'FAIL').length;
  console.log(`${results.length - fail}/${results.length} passed`);
  process.exit(fail ? 1 : 0);
})();
