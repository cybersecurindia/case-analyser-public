// Playwright checks for the Devices & apps page (web/src/features/devices). Seed the synthetic demo cases, serve
// them and run against a Vite dev server proxying that backend:
//   .venv/bin/python tests/ui/devices_seed.py /tmp/dv_ws          (creates Devices-Demo + Devices-Empty)
//   .venv/bin/python -m analyser serve --workspace /tmp/dv_ws --port 8931
//   (cd web && VITE_API_PORT=8931 npx vite --port 5331)
//   BASE=http://localhost:5331 node tests/ui/devices.spec.js
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const BASE = process.env.BASE || 'http://localhost:5331';
const CASE_ID = process.env.CASE_ID || 'Devices-Demo';
const EMPTY_ID = process.env.EMPTY_CASE_ID || 'Devices-Empty';
const SHOTS = process.env.SHOTS || '/tmp/claude-0/s/310654599290/scratchpad/redesign/devices';
fs.mkdirSync(SHOTS, { recursive: true });

const results = [];
const ok = (name, cond, extra = '') => { results.push([cond ? 'PASS' : 'FAIL', name]); console.log(cond ? 'PASS' : 'FAIL', name, extra); };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const URL_ = `${BASE}/examine/cases/${CASE_ID}/devices`;
const api = async (page, p) => (await page.request.get(`${BASE}/api/cases/${CASE_ID}/devices/${p}`)).json();
async function until(fn, ms = 8000) {
  for (let t = 0; t < ms; t += 100) { try { if (await fn()) return true; } catch (e) { /* retry */ } await sleep(100); }
  return false;
}
const tab = (page, name) => page.getByRole('tab', { name: new RegExp(`^${name}`) }).click();

(async () => {
  const browser = await chromium.launch();
  const errors = [];
  for (const theme of ['light', 'dark']) {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 1000 }, acceptDownloads: true });
    await ctx.addInitScript((t) => { try { localStorage.setItem('ca.theme', t); localStorage.setItem('ca.ui2.theme', t); } catch (e) {} }, theme);
    const page = await ctx.newPage();
    page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
    page.on('console', (m) => { if (m.type() === 'error' && !/404|Failed to load resource/.test(m.text())) errors.push(`console: ${m.text()}`); });
    await page.goto(URL_);
    await page.evaluate((t) => { document.documentElement.dataset.theme = t; }, theme);
    const sum = await api(page, 'summary');
    ok(`[${theme}] one card per device`, await until(async () => (await page.locator('[data-testid=device-card]').count()) === sum.devices.length), `devices=${sum.devices.length}`);
    const apps = await api(page, 'apps?page_size=60');
    ok(`[${theme}] app grid shows every app`, await until(async () => (await page.locator('[data-testid=app-tile]').count()) === Math.min(60, apps.total)), `apps=${apps.total}`);
    if (theme === 'dark') {
      await page.screenshot({ path: path.join(SHOTS, 'devices-apps-dark.png') });
      await tab(page, 'Financial transactions');
      await page.waitForSelector('[data-testid=finance-table]');
      await page.screenshot({ path: path.join(SHOTS, 'devices-finance-dark.png') });
      await ctx.close();
      continue;
    }
    await page.screenshot({ path: path.join(SHOTS, 'devices-apps-light.png') });

    // provenance on the cards
    const first = page.locator('[data-testid=device-card]').first();
    const ctext = await first.innerText();
    ok('device card shows model, IMEI and extraction provenance', /NX-12/.test(ctext) && /IMEI/.test(ctext) && /EXTRACTION PROVENANCE/i.test(ctext) && /Full file system/.test(ctext) && /ADB/.test(ctext), ctext.replace(/\n/g, ' | ').slice(0, 160));
    const derivedOrUfdr = await page.locator('[data-testid=device-card]', { hasText: 'Cellebrite' }).count();
    ok('UFDR device card links to Phone extractions', derivedOrUfdr === 1 && (await page.getByRole('link', { name: /Phone extractions/ }).count()) === 1);

    // select a device -> apps of that evidence only
    const ev1 = sum.devices.find((d) => d.evidence_id === 1);
    await first.locator('.dv-device__head').click();
    ok('selecting a device puts it in the URL', await until(() => page.url().includes(`device=${encodeURIComponent(ev1.key)}`)));
    const apps1 = await api(page, 'apps?evidence_id=1&page_size=60');
    ok('app grid filtered to the device', await until(async () => (await page.locator('[data-testid=app-tile]').count()) === apps1.total), `apps1=${apps1.total}`);
    const wa = apps1.items.find((a) => a.app === 'WhatsApp');
    const waTile = page.locator('[data-testid=app-tile][data-app="WhatsApp"]');
    const wtext = await waTile.innerText();
    ok('app tile: records, recovered, per-type counts', wtext.includes(String(wa.records)) && /recovered/i.test(wtext) && /Messages\s*420/.test(wtext), wtext.replace(/\n/g, ' | '));
    await page.screenshot({ path: path.join(SHOTS, 'devices-selected-light.png') });

    // "Open artifacts" -> Artifacts page filtered by the app's locator prefix
    await waTile.getByTestId('open-app-artifacts').click();
    ok('open artifacts navigates with the locator filter', await until(() => /\/artifacts\?locator=mobile%3Aandroid%3Awhatsapp%3A/.test(page.url())), page.url());
    ok('Artifacts shows the app filter chip', await until(async () => (await page.getByTestId('locator-filter').count()) === 1));
    ok('Artifacts lists exactly the app records', await until(async () => (await page.locator('.ax-resbar__meta b').first().innerText()).replace(/,/g, '') === String(wa.records)), `want ${wa.records}`);
    await page.screenshot({ path: path.join(SHOTS, 'artifacts-app-filter-light.png') });
    await page.getByTestId('locator-filter').getByRole('button', { name: 'Clear' }).click();
    ok('clearing the app filter', await until(async () => (await page.getByTestId('locator-filter').count()) === 0 && !page.url().includes('locator=')));
    await page.goBack(); await page.goBack();
    await page.goto(URL_);

    // installed apps
    const ins = await api(page, 'installed?page_size=100');
    await tab(page, 'Installed apps');
    ok('installed apps table', await until(async () => (await page.locator('.ph-table tbody tr').count()) === Math.min(100, ins.total)), `installed=${ins.total}`);
    ok('uninstalled app flagged', (await page.locator('.ph-table tbody tr', { hasText: 'Calculator Vault' }).innerText()).includes('UNINSTALLED') || /Uninstalled/i.test(await page.locator('.ph-table tbody tr', { hasText: 'Calculator Vault' }).innerText()));
    await page.screenshot({ path: path.join(SHOTS, 'devices-installed-light.png') });

    // usage chart
    await tab(page, 'Usage');
    const us = await api(page, 'usage');
    ok('usage chart bars', await until(async () => (await page.locator('[data-testid=usage-chart] .xs-columns__col').count()) === Math.min(90, us.series.length)), `buckets=${us.series.length}`);
    ok('top apps list', (await page.locator('.xs-barlist__row').count()) === us.top_apps.length && !(await page.locator('.xs-barlist').innerText()).includes('usagestats'));
    await page.screenshot({ path: path.join(SHOTS, 'devices-usage-light.png') });

    // finance
    const fin = await api(page, 'finance?page_size=100');
    await tab(page, 'Financial transactions');
    await page.waitForSelector('[data-testid=finance-table]');
    ok('transactions table rows', (await page.locator('[data-testid=finance-table] tbody tr').count()) === Math.min(100, fin.total), `txn=${fin.total}`);
    const fmt = (v) => new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 2 }).format(v);
    const body = await page.locator('.dv-finstats').innerText();
    ok('debit / credit totals in INR', body.includes(fmt(fin.totals.debit)) && body.includes(fmt(fin.totals.credit)), body.replace(/\n/g, ' | '));
    const row = await page.locator('[data-testid=finance-table] tbody tr').first().innerText();
    ok('row: direction, amount, VPA, UPI ref, source SMS', /DEBIT|CREDIT/i.test(row) && /₹/.test(row) && /@/.test(row) && /\d{11}/.test(row) && /Source SMS/.test(row), row.replace(/\n/g, ' | '));
    await page.screenshot({ path: path.join(SHOTS, 'devices-finance-light.png') });
    // counterparty bar filters
    const top = fin.by_counterparty[0];
    await page.locator(`[data-testid=counterparty-bars] .xs-barlist__row[data-key="${top.counterparty}"]`).click();
    ok('counterparty bar filters the table', await until(async () => (await page.locator('[data-testid=finance-table] tbody tr').count()) === top.count), `${top.counterparty}=${top.count}`);
    await page.locator('.dv-linkbtn', { hasText: 'show all' }).click();
    ok('show all restores', await until(async () => (await page.locator('[data-testid=finance-table] tbody tr').count()) === Math.min(100, fin.total)));
    // direction filter
    const credits = await api(page, 'finance?direction=credit');
    await page.getByRole('button', { name: /All directions/ }).click();
    await page.getByRole('option', { name: /Credits/ }).click();
    ok('direction filter', await until(async () => (await page.locator('[data-testid=finance-table] tbody tr').count()) === Math.min(100, credits.total)), `credits=${credits.total}`);
    // CSV export
    const [dl] = await Promise.all([page.waitForEvent('download', { timeout: 10000 }), page.getByRole('button', { name: 'Export CSV' }).click()]);
    const csv = fs.readFileSync(await dl.path(), 'utf8').replace(/^\ufeff/, '').trim().split(/\r?\n/);
    ok('CSV export: header + filtered rows', csv[0].startsWith('artifact_id,timestamp_utc,direction,amount') && csv.length - 1 === credits.total && csv.slice(1).every((l) => l.includes(',credit,')), `${csv.length - 1} rows`);
    // source SMS opens the item
    await page.locator('[data-testid=finance-table] tbody tr').first().getByRole('button', { name: /Source SMS/ }).click();
    ok('source SMS opens the source item', await until(() => /\/analyse/.test(page.url())), page.url());

    // More views menu has the page; View menu does not (keeps the View menu height)
    await page.goto(`${BASE}/examine/cases/${CASE_ID}/overview`);
    await page.locator('.ex-rail [aria-label="More views"]').click();
    await page.waitForSelector('.cm');
    ok('More views lists Devices & apps', (await page.locator('.cm .cm-item', { hasText: 'Devices & apps' }).count()) === 1);
    await page.locator('.cm .cm-item', { hasText: 'Devices & apps' }).click();
    ok('More views navigates to /devices', await until(() => /\/devices$/.test(new URL(page.url()).pathname)));
    await page.keyboard.press('Escape');
    await page.locator('.menubar .mb-item', { hasText: 'View' }).first().dispatchEvent('mousedown');
    await page.waitForSelector('.cm');
    ok('View menu unchanged (no Devices & apps)', (await page.locator('.cm .cm-item', { hasText: 'Devices & apps' }).count()) === 0);
    await page.keyboard.press('Escape');

    // empty states
    await page.goto(`${BASE}/examine/cases/${EMPTY_ID}/devices`);
    const empty = page.locator('.ui-empty, [class*=empty]', { hasText: 'No mobile extractions' }).first();
    ok('empty case explains what to add', await until(async () => /CLBX, UFDR, iTunes backup, ADB backup, or a full-file-system zip\/tar/.test(await empty.innerText())));
    await page.screenshot({ path: path.join(SHOTS, 'devices-empty-light.png') });
    await page.goto(`${URL_}?tab=usage&device=${encodeURIComponent(sum.devices.find((d) => d.evidence_id === 2).key)}`);
    ok('device without usage records explains the source', await until(async () => /No app-usage records/.test(await page.locator('.dv-page').innerText())));
    await ctx.close();
  }
  ok('no page errors', errors.length === 0, errors.slice(0, 5).join(' || '));
  await browser.close();
  const fails = results.filter((r) => r[0] === 'FAIL');
  console.log(`\n${results.length - fails.length}/${results.length} passed`);
  process.exit(fails.length ? 1 : 0);
})();
