// Playwright checks for Threat analysis (web/src/features/threat) against the REAL backend (analyser/features/threat.py).
//   ANALYSER_DATA_DIR=/tmp/th_app .venv/bin/python tests/ui/threat_seed.py /tmp/th_ws      (creates Threat-Demo)
//   ANALYSER_DATA_DIR=/tmp/th_app .venv/bin/python -m analyser serve --workspace /tmp/th_ws --port 8816
//   BASE=http://localhost:8816 node tests/ui/threat.spec.js
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const BASE = process.env.BASE || 'http://localhost:8816';
const CASE_ID = process.env.CASE_ID || 'Threat-Demo';
const SHOTS = process.env.SHOTS || '/tmp/claude-0/s/310654599290/scratchpad/redesign/threat';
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
  const status = await (await fetch(`${BASE}/api/threat/status`)).json();
  for (const theme of ['light', 'dark']) {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    await ctx.addInitScript((t) => { try { localStorage.setItem('ca.examiner', 'DC Demo'); localStorage.setItem('ca.theme', t); localStorage.setItem('ca.ui2.theme', t); } catch (e) { /* */ } }, theme);
    const page = await ctx.newPage();
    page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
    page.on('console', (m) => { if (m.type() === 'error' && !/404|409|422|Failed to load resource/.test(m.text())) errors.push(`console: ${m.text()}`); });
    const T = `[${theme}]`;
    const setTheme = () => page.evaluate((t) => { document.documentElement.dataset.theme = t; }, theme);

    // entry points: Overview insight, Tools menu, not the View menu
    await page.goto(`${APP}/overview`);
    await setTheme();
    await page.waitForSelector('.ov-title', { timeout: 15000 }).catch(() => {});
    await sleep(800);
    const ovText = await page.locator('body').innerText();
    ok(`${T} overview shows the threat insight`, /Threat scan: \d+ hits?/.test(ovText));
    if (theme === 'light') {
      await menu(page, 'View');
      const viewText = await page.locator('.cm').first().innerText();
      ok(`${T} View menu does not list Threat analysis`, !/Threat analysis/.test(viewText));
      await page.keyboard.press('Escape');
      await menu(page, 'Tools', 'Threat analysis');
      await page.waitForURL(/\/threat/);
      ok(`${T} Tools › Threat analysis opens the page`, /\/threat$/.test(page.url()), page.url());
    } else {
      await page.goto(`${APP}/threat`);
      await setTheme();
    }
    await page.waitForSelector('[data-testid="threat-hits"]', { timeout: 15000 });
    const sum = await page.locator('[data-testid="threat-summary"]').innerText();
    ok(`${T} summary counts hits by kind`, /hits in/.test(sum) && /sigma/i.test(sum) && /ioc/i.test(sum), sum.replace(/\n/g, ' '));
    const rows = await page.locator('[data-testid="threat-hits"] tbody tr').count();
    ok(`${T} hit table lists hits`, rows >= 10, `rows=${rows}`);
    await page.screenshot({ path: path.join(SHOTS, `threat-hits-${theme}.png`) });

    // detail of a YARA hit (or an IOC hit when YARA is not installed)
    const pick = status.engines.yara.available ? 'YARA' : 'IOC';
    await page.locator('[data-testid="threat-hits"] tbody tr', { hasText: pick }).first().click();
    await page.waitForSelector('[data-testid="threat-hit-detail"]');
    const det = await page.locator('[data-testid="threat-hit-detail"]').innerText();
    ok(`${T} hit detail shows source + items`, /Source/.test(det) && /(Offset|Where)/.test(det), det.slice(0, 120).replace(/\n/g, ' '));
    if (status.engines.yara.available) ok(`${T} YARA detail shows the matched string offset`, /0x6/.test(det) && /CASE-ANALYSER/.test(det));
    await page.screenshot({ path: path.join(SHOTS, `threat-detail-${theme}.png`) });

    // filter by kind
    await page.locator('.th-filters button[aria-label^="Kind"]').first().click().catch(() => {});
    await sleep(200);
    const opt = page.locator('[role="option"]', { hasText: 'Sigma' }).first();
    if (await opt.count()) {
      await opt.click();
      await sleep(600);
      const kinds = await page.locator('[data-testid="threat-hits"] tbody tr td:nth-child(2)').allInnerTexts();
      ok(`${T} kind filter keeps Sigma hits only`, kinds.length > 0 && kinds.every((k) => k === 'Sigma'), `${kinds.length}`);
    } else ok(`${T} kind filter present`, false);

    // tabs: scans + runs, Sigma rules, IOC lists, settings
    await page.locator('[role="tab"]', { hasText: 'Scans' }).first().click();
    await page.waitForSelector('[data-testid="threat-runs"]');
    const runRows = await page.locator('[data-testid="threat-runs"] tbody tr').count();
    ok(`${T} runs table lists the seeded runs`, runRows >= 3, `runs=${runRows}`);
    await page.screenshot({ path: path.join(SHOTS, `threat-scans-${theme}.png`) });
    await page.locator('[role="tab"]', { hasText: 'Sigma rules' }).first().click();
    await page.waitForSelector('[data-testid="threat-rules-sigma"]');
    const sig = await page.locator('[data-testid="threat-rules-sigma"]').innerText();
    ok(`${T} Sigma rule set lists rules with level / ATT&CK`, /Interactive logon/.test(sig) && /T1078/.test(sig));
    await page.screenshot({ path: path.join(SHOTS, `threat-sigma-${theme}.png`) });
    if (status.engines.yara.available) {
      await page.locator('[role="tab"]', { hasText: 'YARA rules' }).first().click();
      await page.waitForSelector('[data-testid="threat-rules-yara"]');
      ok(`${T} YARA rule set lists rules`, /CA_Test_Marker/.test(await page.locator('[data-testid="threat-rules-yara"]').innerText()));
    }
    await page.locator('[role="tab"]', { hasText: 'IOC lists' }).first().click();
    await page.waitForSelector('[data-testid="threat-indicators"]');
    const inds = await page.locator('[data-testid="threat-indicators"] tbody tr').count();
    ok(`${T} IOC list shows indicators`, inds === 4, `${inds}`);
    await page.screenshot({ path: path.join(SHOTS, `threat-ioc-${theme}.png`) });
    if (theme === 'light') {
      // new IOC list dialog: paste text and import
      await page.locator('button', { hasText: 'New IOC list' }).first().click();
      await page.waitForSelector('[role="dialog"]');
      await page.locator('[role="dialog"] input').first().fill('UI test list');
      await page.locator('[role="dialog"] textarea').fill('198.51.100.23\nhxxp://phish[.]example/login\n');
      await page.screenshot({ path: path.join(SHOTS, `threat-ioc-dialog-${theme}.png`) });
      await page.locator('[role="dialog"] button', { hasText: 'Import' }).click();
      await sleep(800);
      const dlg = await page.locator('[role="dialog"]').innerText().catch(() => '');
      ok(`${T} IOC import reports added indicators`, /2<\/b>|2\s+added/.test(dlg) || /added/.test(dlg), dlg.slice(0, 80).replace(/\n/g, ' '));
      await page.keyboard.press('Escape');
    }
    await page.locator('[role="tab"]', { hasText: 'Settings' }).first().click();
    await sleep(400);
    ok(`${T} settings list engines`, /Sigma/.test(await page.locator('.th-settings').innerText()));
    await page.screenshot({ path: path.join(SHOTS, `threat-settings-${theme}.png`) });

    // item detail panel section (YARA / IOC hit item 2; PE facts on item 6)
    await page.goto(`${APP}/analyse?item=6`);
    await setTheme();
    await page.locator('[role="tab"]', { hasText: 'Metadata' }).first().click({ timeout: 15000 }).catch(() => {});
    const sect = await page.waitForSelector('[data-testid="threat-item-section"]', { timeout: 30000 }).then(() => true).catch(() => false);
    ok(`${T} item detail shows the Threat scan section`, sect);
    if (sect) {
      const t = await page.locator('[data-testid="threat-item-section"]').innerText();
      ok(`${T} item section shows PE facts`, /Compile time/i.test(t) && /certificate table present/i.test(t), t.slice(0, 100).replace(/\n/g, ' '));
      await page.locator('[data-testid="threat-item-section"]').scrollIntoViewIfNeeded();
      await page.screenshot({ path: path.join(SHOTS, `threat-item-${theme}.png`) });
    }
    await ctx.close();
  }
  ok('no page errors', errors.length === 0, errors.slice(0, 5).join(' | '));
  await browser.close();
  const failed = results.filter((r) => r[0] === 'FAIL');
  console.log(`\n${results.length - failed.length}/${results.length} passed`);
  process.exit(failed.length ? 1 : 0);
})();
