// Playwright checks for the Remote access page (web/src/features/remoteaccess) against the REAL backend
// (analyser/features/remote_access.py).
//   ANALYSER_DATA_DIR=/tmp/ra_app .venv/bin/python tests/ui/remote_access_seed.py /tmp/ra_ws   (creates Remote-access-synthetic)
//   ANALYSER_DATA_DIR=/tmp/ra_app .venv/bin/python -m analyser serve --workspace /tmp/ra_ws --port 8871
//   BASE=http://localhost:8871 WS=/tmp/ra_ws node tests/ui/remote_access.spec.js
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const BASE = process.env.BASE || 'http://localhost:8871';
const CASE_ID = process.env.CASE_ID || 'Remote-access-synthetic';
const WS = process.env.WS || '/tmp/claude-0/s/310654599290/scratchpad/ra_ui/ws';
const SHOTS = process.env.SHOTS || '/tmp/claude-0/s/310654599290/scratchpad/redesign/remote-access';
fs.mkdirSync(SHOTS, { recursive: true });
const APP = `${BASE}/examine/cases/${CASE_ID}`;
const [PC, PHONE] = fs.readFileSync(path.join(WS, 'remote_access_ids.txt'), 'utf8').trim().split(/\s+/).map(Number);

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
    const ctx = await browser.newContext({ viewport: { width: 1500, height: 1000 } });
    await ctx.addInitScript((t) => { try { localStorage.setItem('ca.examiner', 'DC Demo'); localStorage.setItem('ca.theme', t); localStorage.setItem('ca.ui2.theme', t); } catch (e) { /* */ } }, theme);
    const page = await ctx.newPage();
    page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
    page.on('console', (m) => { if (m.type() === 'error' && !/404|409|422|Failed to load resource/.test(m.text())) errors.push(`console: ${m.text()}`); });
    const T = `[${theme}]`;
    const setTheme = () => page.evaluate((t) => { document.documentElement.dataset.theme = t; }, theme);

    // ---------------------------------------------------------------- entry points
    await page.goto(`${APP}/overview`);
    await setTheme();
    await page.waitForSelector('.menubar', { timeout: 15000 });
    if (theme === 'light') {
      await menu(page, 'View');
      const viewText = await page.locator('.cm').first().innerText();
      ok(`${T} View menu does not list Remote access`, !/Remote access/.test(viewText));
      await page.keyboard.press('Escape');
      await menu(page, 'Tools');
      const toolsText = await page.locator('.cm').first().innerText();
      ok(`${T} Tools menu lists Remote access`, /Remote access/.test(toolsText));
      await page.locator('.cm .cm-item', { hasText: 'Remote access' }).first().click();
      await page.waitForURL(/\/remote-access/);
      ok(`${T} Tools › Remote access opens the page`, /\/remote-access/.test(page.url()));
      // overview insight card
      await page.goto(`${APP}/overview`);
      await setTheme();
      await page.waitForSelector('.ov-insight', { timeout: 15000 }).catch(() => {});
      const ins = await page.locator('body').innerText();
      ok(`${T} Overview shows a remote-access insight`, /Remote access: \d+ session/.test(ins));
      // More views
      await page.locator('.ex-rail [aria-label="More views"], .ex-rail button:has-text("More views")').first().click().catch(() => {});
      await sleep(300);
      const more = await page.locator('.cm').first().innerText().catch(() => '');
      ok(`${T} More views lists Remote access`, /Remote access/.test(more));
      await page.keyboard.press('Escape');
    }

    // ---------------------------------------------------------------- summary + swimlane
    await page.goto(`${APP}/remote-access`);
    await setTheme();
    await page.waitForSelector('.ra-card', { timeout: 15000 });
    await sleep(400);
    const cards = await page.locator('.ra-cards').innerText();
    ok(`${T} summary cards`, /Remote tools/i.test(cards) && /Sessions/i.test(cards) && /Files not found/i.test(cards) && /Fraud leads/i.test(cards), cards.replace(/\n/g, ' | ').slice(0, 160));
    await page.waitForSelector('.ra-bar');
    ok(`${T} swimlanes: lanes and session bars`, (await page.locator('.ra-lane').count()) >= 3 && (await page.locator('.ra-bar').count()) >= 4);
    ok(`${T} transfer ticks, missing marked`, (await page.locator('.ra-tick').count()) >= 5 && (await page.locator('.ra-tick.is-missing').count()) >= 2);
    ok(`${T} remote ID shown in the sessions table`, /123456789/.test(await page.locator('.ra-table').first().innerText()));
    await page.screenshot({ path: path.join(SHOTS, `sessions-${theme}.png`) });
    // click a session bar -> detail with raw lines
    await page.locator('.ra-bar[aria-label*="123456789"]').first().click();
    await page.waitForSelector('.ra-side .ra-src');
    const side = await page.locator('.ra-side').innerText();
    ok(`${T} session detail: grouped records + raw log line`, /2 records/.test(side) && /ad_svc\.trace:2/.test(side) && /Incoming session request/.test(side), side.slice(0, 200).replace(/\n/g, ' '));
    ok(`${T} session detail states the time basis`, /registry/i.test(side));
    await page.locator('.ra-side button:has-text("Lines around")').first().click();
    await page.waitForSelector('.ra-lines li.is-hit');
    ok(`${T} raw lines around the record, hit line marked`, /Incoming session request/.test(await page.locator('.ra-lines li.is-hit').innerText()));
    await page.screenshot({ path: path.join(SHOTS, `session-detail-${theme}.png`) });

    // ---------------------------------------------------------------- transfers
    await page.locator('[role="tab"]:has-text("File transfers")').click();
    await page.waitForSelector('table[aria-label="File transfers"] tbody tr');
    const rows = await page.locator('table[aria-label="File transfers"] tbody tr').count();
    ok(`${T} transfers table rows`, rows === 6, `${rows}`);
    const tt = await page.locator('table[aria-label="File transfers"]').innerText();
    ok(`${T} status + confidence + inferred label`, /In the case/i.test(tt) && /Not found/i.test(tt) && /high/i.test(tt) && /Inferred · RDP/i.test(tt));
    ok(`${T} direction arrows`, (await page.locator('table[aria-label="File transfers"] .ra-dir.is-in').count()) >= 4 && (await page.locator('table[aria-label="File transfers"] .ra-dir.is-out').count()) >= 1);
    await page.screenshot({ path: path.join(SHOTS, `transfers-${theme}.png`) });
    // filter: not found
    await page.locator('.ra-card[data-card="notfound"]').click();
    await sleep(600);
    const nf = await page.locator('table[aria-label="File transfers"] tbody tr').count();
    ok(`${T} "Files not found" card filters the table`, nf === 2, `${nf}`);
    // detail of the invoice
    await page.goto(`${APP}/remote-access?tab=transfers&q=invoice`);
    await setTheme();
    await page.waitForSelector('table[aria-label="File transfers"] tbody tr');
    await page.locator('table[aria-label="File transfers"] tbody tr').first().click();
    await page.waitForSelector('.ra-side .ra-m');
    const det = await page.locator('.ra-side').innerText();
    ok(`${T} transfer detail: rules with confidence`, /full_path/.test(det) && /usn_create/.test(det) && /same_sha256/.test(det), det.slice(0, 160).replace(/\n/g, ' '));
    ok(`${T} transfer detail: open item / provenance actions`, (await page.locator('.ra-side button:has-text("Open in provenance")').count()) > 0 && (await page.locator('.ra-side button:has-text("Open item")').count()) > 0);
    ok(`${T} transfer detail: source file + line`, /ad_svc\.trace:5/.test(det) && /connection_trace\.txt:9/.test(det));
    await page.screenshot({ path: path.join(SHOTS, `transfer-detail-${theme}.png`) });
    await page.locator('.ra-side button:has-text("Open in provenance")').first().click();
    await page.waitForURL(/\/provenance\?item=/);
    ok(`${T} "Open in provenance" navigates`, /provenance\?item=\d+/.test(page.url()));

    // ---------------------------------------------------------------- leads, tools, device selector
    await page.goto(`${APP}/remote-access?tab=leads`);
    await setTheme();
    await page.waitForSelector('table[aria-label="Fraud leads"] tbody tr');
    const lt = await page.locator('.ra-main').innerText();
    ok(`${T} leads labelled as investigative leads`, /Investigative leads, not evidence/.test(lt) && /OTP/.test(lt) && /Debit INR 25,000\.00/.test(lt));
    await page.screenshot({ path: path.join(SHOTS, `leads-${theme}.png`) });
    await page.goto(`${APP}/remote-access?tab=tools&ev=${PHONE}`);
    await setTheme();
    await page.waitForSelector('table[aria-label="Remote tools"] tbody tr');
    const tl = await page.locator('table[aria-label="Remote tools"]').innerText();
    ok(`${T} tools: unattended + accessibility flags`, /unattended/i.test(tl) && /accessibility/i.test(tl));
    const sc = await page.locator('.ra-cards').innerText();
    ok(`${T} device selector scopes the summary`, /AnyDesk/.test(sc) && !/Remote Desktop/.test(sc), sc.replace(/\n/g, ' | ').slice(0, 120));
    await page.goto(`${APP}/remote-access?ev=${PC}`);
    await setTheme();
    await page.waitForSelector('.ra-bar');
    ok(`${T} PC only: no phone lanes`, !/Phone-A/.test(await page.locator('.ra-swim').innerText()));
    await ctx.close();
  }
  await browser.close();
  ok('no page errors', errors.length === 0, errors.slice(0, 5).join(' | '));
  const failed = results.filter((r) => r[0] === 'FAIL');
  console.log(`\n${results.length - failed.length}/${results.length} passed`);
  process.exit(failed.length ? 1 : 0);
})();
