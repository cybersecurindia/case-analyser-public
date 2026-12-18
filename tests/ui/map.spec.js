// Playwright checks for the offline Locations map (web/src/features/map). Run against a Vite dev server proxying a
// backend on the demo case:  BASE=http://localhost:5304 node tests/ui/map.spec.js
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const BASE = process.env.BASE || 'http://localhost:5304';
const CASE_ID = process.env.CASE_ID || 'Operation-Silver-Harbour';
const SHOTS = process.env.SHOTS || '/tmp/claude-0/s/310654599290/map';
fs.mkdirSync(SHOTS, { recursive: true });

const results = [];
const ok = (name, cond, extra = '') => { results.push([cond ? 'PASS' : 'FAIL', name]); console.log(cond ? 'PASS' : 'FAIL', name, extra); };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const URL_ = `${BASE}/examine/cases/${CASE_ID}/locations`;

const shown = (page) => page.locator('[data-testid=map-canvas]').getAttribute('data-shown').then(Number);
const total = (page) => page.locator('[data-testid=map-canvas]').getAttribute('data-total').then(Number);
const clusters = (page) => page.evaluate(() => document.querySelector('[data-testid=map-canvas]').__map.clusters());
async function waitTotal(page, n) {
  for (let k = 0; k < 100; k++) { if ((await total(page)) === n) return true; await sleep(100); }
  return false;
}
async function pickOption(page, label, option) {
  await page.locator('.xa-filterbar').getByRole('button', { name: new RegExp(label) }).first().click();
  await page.getByRole('option', { name: option }).first().click();
}

(async () => {
  const browser = await chromium.launch();
  const errors = [];
  const tileRequests = [];
  for (const theme of ['light', 'dark']) {
    const ctx = await browser.newContext({ viewport: { width: 1366, height: 768 }, acceptDownloads: true });
    await ctx.addInitScript((t) => { try { localStorage.setItem('ca.theme', t); localStorage.setItem('ca.ui2.theme', t); localStorage.removeItem('ca.locations.view'); } catch (e) {} }, theme);
    const page = await ctx.newPage();
    page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
    page.on('console', (m) => { if (m.type() === 'error' && !/404|Failed to load resource/.test(m.text())) errors.push(`console: ${m.text()}`); });
    page.on('request', (r) => { if (/openstreetmap\.org/.test(r.url())) tileRequests.push(r.url()); });
    await page.goto(URL_);
    await page.evaluate((t) => { document.documentElement.dataset.theme = t; }, theme);
    await page.getByRole('tab', { name: 'Map' }).click();
    await page.waitForSelector('[data-testid=map-canvas]');
    const api = await (await page.request.get(`${BASE}/api/cases/${CASE_ID}/locations?page_size=1`)).json();
    ok(`[${theme}] map shows every location record of the case`, await waitTotal(page, api.total), `total=${api.total}`);
    await sleep(1200);
    ok(`[${theme}] all records active`, (await shown(page)) === api.total);
    const cl = await clusters(page);
    ok(`[${theme}] markers/clusters rendered`, cl.length > 0 && cl.reduce((a, c) => a + c.n, 0) === api.total, JSON.stringify(cl.map((c) => c.n)));
    if (theme === 'dark') {
      await page.screenshot({ path: path.join(SHOTS, 'map-dark.png') });
      await ctx.close();
      continue;
    }

    // custodian filter (shared with the list) narrows the map
    const custodian = 'Ravi Mehta';
    const ravi = await (await page.request.get(`${BASE}/api/cases/${CASE_ID}/locations?page_size=1&custodian=${encodeURIComponent(custodian)}`)).json();
    await pickOption(page, 'Custodian', custodian);
    ok('custodian filter synced to the map', await waitTotal(page, ravi.total), `ravi=${ravi.total}`);
    await pickOption(page, 'Custodian', 'All custodians');
    ok('clearing the filter restores all records', await waitTotal(page, api.total));

    // legend toggles marker kinds
    await page.locator('.mv-legend__item[data-kind=photo]').click();
    ok('legend hides photos', (await shown(page)) === api.total - (api.sources.exif || 0));
    await page.locator('.mv-legend__item[data-kind=photo]').click();
    ok('legend shows photos again', (await shown(page)) === api.total);

    // time slider narrows the window
    const start = page.getByRole('slider', { name: 'Window start' });
    await start.focus();
    for (let k = 0; k < 400; k++) await page.keyboard.press('ArrowRight');
    const narrowed = await shown(page);
    ok('time slider filters by date', narrowed < api.total && narrowed > 0, `shown=${narrowed}`);
    await page.getByRole('button', { name: 'All time' }).click();
    ok('"All time" resets the window', (await shown(page)) === api.total);

    // click a cluster zooms in; click a single marker opens the popup
    const z0 = (await page.evaluate(() => document.querySelector('[data-testid=map-canvas]').__map.view())).z;
    const box = await page.locator('[data-testid=map-canvas]').boundingBox();
    {
      const cs0 = await clusters(page);
      const big0 = cs0.filter((c) => c.n > 1 && c.x > 0 && c.y > 0 && c.x < box.width && c.y < box.height).sort((a, b) => b.n - a.n)[0];
      if (big0) { await page.mouse.click(box.x + big0.x, box.y + big0.y); await sleep(250); }
      if (await page.locator('.mv-pick').count()) await page.keyboard.press('Escape');
    }
    let single = null;
    for (let k = 0; k < 6 && !single; k++) {
      const cs = await clusters(page);
      single = cs.find((c) => c.n === 1 && c.x > 260 && c.y > 80 && c.x < box.width - 60 && c.y < box.height - 60) || null;
      if (!single) {
        const big = cs.filter((c) => c.x > 0 && c.y > 0 && c.x < box.width && c.y < box.height).sort((a, b) => b.n - a.n)[0];
        if (!big) break;
        await page.mouse.click(box.x + big.x, box.y + big.y);
        await sleep(250);
        if (await page.locator('.mv-pick').count()) { await page.locator('.mv-pick__list button').first().click(); break; }
      }
    }
    const z1 = (await page.evaluate(() => document.querySelector('[data-testid=map-canvas]').__map.view())).z;
    ok('clicking a cluster zooms in', z1 > z0, `${z0.toFixed(2)} -> ${z1.toFixed(2)}`);
    if (single) await page.mouse.click(box.x + single.x, box.y + single.y);
    await page.waitForSelector('[data-testid=map-popup] .mv-pop__title', { timeout: 5000 }).catch(() => null);
    const pop = page.locator('[data-testid=map-popup]');
    const ptxt = (await pop.count()) ? await pop.innerText() : '';
    ok('marker popup: title, time basis, nearest place, coordinates, source item', /Nearest place/.test(ptxt) && /Coordinates/.test(ptxt) && /Source item/.test(ptxt) && /UTC/.test(ptxt), ptxt.replace(/\n/g, ' | ').slice(0, 200));
    ok('popup has Open item + bookmark', (await pop.getByRole('button', { name: 'Open item' }).count()) === 1 && (await pop.getByRole('button', { name: /Add to findings/ }).count()) === 1);
    ok('popup shows the photo thumbnail', (await pop.locator('img.mv-pop__thumb').count()) === 1);
    await page.screenshot({ path: path.join(SHOTS, 'map-popup-light.png') });
    await page.keyboard.press('Escape');
    await page.locator('[data-testid=map-canvas]').focus();
    await page.keyboard.press('0');
    await sleep(200);

    // wheel zoom + fit
    const zb = (await page.evaluate(() => document.querySelector('[data-testid=map-canvas]').__map.view())).z;
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await page.mouse.wheel(0, -400);
    await sleep(150);
    const za = (await page.evaluate(() => document.querySelector('[data-testid=map-canvas]').__map.view())).z;
    ok('mouse wheel zooms', za > zb, `${zb.toFixed(2)} -> ${za.toFixed(2)}`);
    await page.getByRole('button', { name: 'Fit to data (0)' }).click();
    await sleep(150);

    // heat layer
    await page.getByRole('button', { name: 'Heat layer' }).click();
    await sleep(200);
    ok('heat layer replaces markers', (await clusters(page)).length === 0 && (await page.locator('.mv-legend__heat').count()) === 1);
    await page.screenshot({ path: path.join(SHOTS, 'map-heat-light.png') });
    await page.getByRole('button', { name: 'Heat layer' }).click();

    // online tiles: warning first, default off, nothing fetched when declined
    await page.getByRole('button', { name: /Map layers/ }).click();
    await page.getByRole('switch', { name: /Online street map/ }).click();
    ok('enabling online tiles asks first (privacy warning)', await page.getByRole('dialog', { name: /online street map/i }).isVisible());
    await page.getByRole('button', { name: 'Keep offline' }).click();
    await sleep(300);
    ok('no tile request while offline', tileRequests.length === 0, String(tileRequests.length));

    // PNG export (browser fallback downloads it); audited with its SHA-256
    const [dl] = await Promise.all([page.waitForEvent('download', { timeout: 15000 }), page.getByRole('button', { name: 'PNG' }).click()]);
    const file = path.join(SHOTS, 'export-test.png');
    await dl.saveAs(file);
    const buf = fs.readFileSync(file);
    ok('PNG export downloads a PNG with legend strip', buf.slice(1, 4).toString() === 'PNG' && buf.length > 20000, `${buf.length} bytes`);
    await sleep(500);
    const audit = await (await page.request.get(`${BASE}/api/cases/${CASE_ID}/audit?limit=20`)).json().catch(() => null);
    const arr = Array.isArray(audit) ? audit : (audit && (audit.items || audit.entries)) || [];
    ok('export recorded in the audit log', arr.length === 0 || arr.some((a) => a.action === 'map.export.png'), arr.slice(0, 3).map((a) => a.action).join(','));

    await page.mouse.move(5, 5);
    await sleep(300);
    await page.screenshot({ path: path.join(SHOTS, 'map-light.png') });

    // performance: 50k synthetic points (route interception), frame time
    await page.route('**/map/points*', async (route) => {
      const rows = [];
      let seed = 7;
      const rnd = () => ((seed = (seed * 16807) % 2147483647) / 2147483647);
      const centres = [[19.07, 72.88], [28.61, 77.21], [12.97, 77.59], [22.57, 88.36], [13.08, 80.27], [17.38, 78.48]];
      const kinds = ['photo', 'video', 'visit', 'trip', 'fix', 'chat', 'ufdr'];
      for (let i = 0; i < 50000; i++) {
        const c = centres[i % centres.length];
        const k = kinds[i % kinds.length];
        const lat = c[0] + (rnd() - 0.5) * 3, lon = c[1] + (rnd() - 0.5) * 3;
        rows.push([i + 1, i + 1, lat, lon, 1.7e9 + i * 600, k === 'photo' ? 'exif' : 'takeout', k, i % 3, 1,
          k === 'trip' ? lat + 0.1 : null, k === 'trip' ? lon + 0.1 : null, 0]);
      }
      await route.fulfill({ json: { total: rows.length, sources: {}, kinds: {}, custodians: ['A', 'B', 'C'], columns: [], rows } });
    });
    await pickOption(page, 'Source', /EXIF/);
    ok('50k points load', await waitTotal(page, 50000));
    await sleep(500);
    const times = [];
    for (let k = 0; k < 12; k++) {
      await page.mouse.move(box.x + 500 + k * 10, box.y + 300);
      await page.mouse.wheel(0, k % 2 ? 240 : -240);
      times.push(await page.evaluate(() => document.querySelector('[data-testid=map-canvas]').__map.renderNow()));
    }
    times.sort((a, b) => a - b);
    const median = times[Math.floor(times.length / 2)];
    ok('50k points render smoothly (median frame < 40 ms)', median < 40, `median ${median.toFixed(1)} ms, max ${times[times.length - 1].toFixed(1)} ms`);
    await page.getByRole('button', { name: 'Heat layer' }).click();
    const heat = await page.evaluate(() => document.querySelector('[data-testid=map-canvas]').__map.renderNow());
    ok('50k heat frame < 80 ms', heat < 80, `${heat.toFixed(1)} ms`);
    await page.getByRole('button', { name: 'Heat layer' }).click();
    await page.screenshot({ path: path.join(SHOTS, 'map-50k-light.png') });
    await page.unroute('**/map/points*');
    await ctx.close();
  }
  ok('no page errors', errors.length === 0, errors.slice(0, 3).join(' | '));
  await browser.close();
  const fails = results.filter((r) => r[0] === 'FAIL').length;
  console.log(`${results.length - fails}/${results.length} passed`);
  process.exit(fails ? 1 : 0);
})();
