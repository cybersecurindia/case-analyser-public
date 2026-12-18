// Playwright checks for Case Processor › Acquire image… (web/src/features/acquire, analyser/features/acquire.py).
// Real backend, built UI, synthetic sources:
//   mkdir -p /tmp/acq_ws/_src /tmp/acq_ws/_out && head -c 3145728 /dev/urandom > /tmp/acq_ws/_src/usb.bin
//   .venv/bin/python -c "from analyser.core.case import Case; Case.create('/tmp/acq_ws','Imaging Demo','','QA').close()"
//   (cd web && npm run build)
//   .venv/bin/python -m analyser serve --workspace /tmp/acq_ws --port 8811
//   WS=/tmp/acq_ws node tests/ui/acquire.spec.js
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const BASE = process.env.BASE || 'http://localhost:8811';
const WS = process.env.WS || '/tmp/acq_ws';
const SHOTS = process.env.SHOTS || '/tmp/claude-0/s/310654599290/scratchpad/redesign/acquire';
fs.mkdirSync(SHOTS, { recursive: true });

const results = [];
const ok = (name, cond, extra = '') => { results.push([cond ? 'PASS' : 'FAIL', name]); console.log(cond ? 'PASS' : 'FAIL', name, extra); };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function until(fn, ms = 20000) {
  for (let t = 0; t < ms; t += 150) { try { if (await fn()) return true; } catch (e) { /* retry */ } await sleep(150); }
  return false;
}

(async () => {
  const browser = await chromium.launch();
  const errors = [];
  for (const theme of ['light', 'dark']) {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    await ctx.addInitScript((t) => { try { localStorage.setItem('cp.theme.v2', t); localStorage.setItem('ca.examiner', 'Examiner One'); } catch (e) {} }, theme);
    const page = await ctx.newPage();
    page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
    page.on('console', (m) => { if (m.type() === 'error' && !/404|400|409|Failed to load resource/.test(m.text())) errors.push(`console: ${m.text()}`); });
    await page.goto(`${BASE}/process/`);
    await page.evaluate((t) => { document.documentElement.dataset.theme = t; }, theme);

    const startBtn = page.getByRole('button', { name: 'Acquire image…' }).first();
    ok(`[${theme}] start screen offers "Acquire image…"`, await until(async () => (await startBtn.count()) >= 1));
    await startBtn.click();
    ok(`[${theme}] wizard opens on the Source step`, await until(async () => /Source/.test(await page.locator('h1').first().innerText())));
    ok(`[${theme}] privilege note shown`, await until(async () => /root|Administrator/.test(await page.locator('.pp-note').first().innerText())));
    ok(`[${theme}] drive list rendered`, await until(async () => (await page.locator('.ui-row').count()) >= 1));
    await page.screenshot({ path: path.join(SHOTS, `source-${theme}.png`), fullPage: true });

    const logical = theme === 'dark';
    if (logical) {
      await page.getByRole('radio', { name: 'Files and folders (logical)' }).click();
      await page.getByLabel('File or folder path').fill(path.join(WS, '_src'));
      await page.getByRole('button', { name: 'Add', exact: true }).click();
    } else {
      await page.getByRole('radio', { name: 'File treated as a device' }).click();
      await page.getByLabel('Path').fill(path.join(WS, '_src', 'usb.bin'));
    }
    await page.getByRole('button', { name: /Next: Destination/ }).click();
    await page.locator('#acq-dest').fill(path.join(WS, '_out'));
    await page.locator('#acq-name').fill(`EV-${theme}`);
    await page.screenshot({ path: path.join(SHOTS, `dest-${theme}.png`), fullPage: true });
    await page.getByRole('button', { name: /Next: Case details/ }).click();
    await page.locator('#acq-cn').fill('CR-117/2026');
    await page.locator('#acq-en').fill(`EV-${theme}`);
    await page.locator('#acq-case').selectOption({ index: 1 });
    if (!logical) await page.getByText('Add the image to this case as evidence when it has been verified').click();
    await page.screenshot({ path: path.join(SHOTS, `details-${theme}.png`), fullPage: true });
    await page.getByRole('button', { name: /Next: Review/ }).click();
    const go = page.getByRole('button', { name: 'Start acquisition' });
    ok(`[${theme}] review shows the source size`, await until(async () => /MB|KB|bytes/.test(await page.locator('.pp-kv').first().innerText())));
    if (!logical) {
      const ack = page.getByText('I have read these warnings and want to continue');
      ok(`[${theme}] warnings must be acknowledged before start`, await until(async () => (await ack.count()) === 1) && await go.isDisabled());
      await ack.click();
    }
    await page.screenshot({ path: path.join(SHOTS, `review-${theme}.png`), fullPage: true });
    ok(`[${theme}] start enabled`, await until(async () => !(await go.isDisabled())));
    await go.click();
    const done = await until(async () => /verified/i.test(await page.locator('.pp-pagehead').first().innerText()), 60000);
    ok(`[${theme}] acquisition finishes verified`, done);
    const hashes = await page.locator('.acq-hashes').innerText().catch(() => '');
    ok(`[${theme}] hash table shows 3 matches`, (hashes.match(/match/gi) || []).length === 3, hashes.slice(0, 80));
    if (!logical) ok(`[${theme}] image added to the case as evidence`, await until(async () => /added as evidence #\d+/.test(await page.locator('.pp-kv').last().innerText()), 10000));
    await page.screenshot({ path: path.join(SHOTS, `result-${theme}.png`), fullPage: true });
    const ext = logical ? '.zip.txt' : '.E01.txt';
    ok(`[${theme}] acquisition log written next to the image`, fs.existsSync(path.join(WS, '_out', `EV-${theme}${ext}`)));
    await ctx.close();
  }
  // reader edition blocks the API (server-side check; the UI is Case Processor only)
  ok('no page errors', errors.length === 0, errors.join(' | '));
  await browser.close();
  const failed = results.filter((r) => r[0] === 'FAIL');
  console.log(`\n${results.length - failed.length}/${results.length} passed`);
  process.exit(failed.length ? 1 : 0);
})();
