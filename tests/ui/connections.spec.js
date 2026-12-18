// Playwright checks for File provenance + Super timeline (web/src/features/connections) against the REAL backend
// (analyser/features/connections_provenance.py, supertimeline.py).
//   ANALYSER_DATA_DIR=/tmp/con_app .venv/bin/python tests/ui/connections_seed.py /tmp/con_ws   (creates Provenance-synthetic)
//   ANALYSER_DATA_DIR=/tmp/con_app .venv/bin/python -m analyser serve --workspace /tmp/con_ws --port 8812
//   BASE=http://localhost:8812 WS=/tmp/con_ws node tests/ui/connections.spec.js
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const BASE = process.env.BASE || 'http://localhost:8812';
const CASE_ID = process.env.CASE_ID || 'Provenance-synthetic';
const WS = process.env.WS || '/tmp/claude-0/s/310654599290/scratchpad/con_ws';
const SHOTS = process.env.SHOTS || '/tmp/claude-0/s/310654599290/scratchpad/redesign/connections';
fs.mkdirSync(SHOTS, { recursive: true });
const APP = `${BASE}/examine/cases/${CASE_ID}`;
const [FILE_ID, LNK_ID] = fs.readFileSync(path.join(WS, 'connections_ids.txt'), 'utf8').trim().split(/\s+/).map(Number);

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
      ok(`${T} View menu does not list the new pages`, !/File provenance|Super timeline/.test(viewText));
      await page.keyboard.press('Escape');
      await menu(page, 'Tools');
      const toolsText = await page.locator('.cm').first().innerText();
      ok(`${T} Tools menu lists File provenance + Super timeline`, /File provenance/.test(toolsText) && /Super timeline/.test(toolsText));
      await page.locator('.cm .cm-item', { hasText: 'Super timeline' }).first().click();
      await page.waitForURL(/\/super-timeline/);
      ok(`${T} Tools › Super timeline opens the page`, /\/super-timeline/.test(page.url()));
    }

    // ---------------------------------------------------------------- provenance of a file
    await page.goto(`${APP}/provenance?item=${FILE_ID}`);
    await setTheme();
    await page.waitForSelector('.cn-node', { timeout: 15000 });
    await sleep(500);
    const nodes = await page.locator('.cn-node').count();
    const steps = await page.locator('.cn-step').count();
    ok(`${T} graph renders nodes`, nodes >= 10, `${nodes} nodes`);
    ok(`${T} story lists steps`, steps >= 8, `${steps} steps`);
    const story = await page.locator('.cn-steps').innerText();
    ok(`${T} story: download, shortcut, e-mail, WhatsApp`, /Downloaded from https:\/\/files\.example\.test\/plan\.docx/.test(story) && /Opened/.test(story) && /Attached to e-mail/.test(story) && /WhatsApp/.test(story));
    ok(`${T} medium / low links drawn dashed`, (await page.locator('.cn-edge--medium').count()) > 0 && (await page.locator('.cn-edge--low').count()) > 0);
    await page.screenshot({ path: path.join(SHOTS, `provenance-${theme}.png`) });
    // click a story step -> node card with rule + confidence
    await page.locator('.cn-step__btn', { hasText: 'Downloaded from' }).first().click();
    await page.waitForSelector('.cn-nodecard');
    const card = await page.locator('.cn-nodecard').innerText();
    ok(`${T} step selects its node (rule shown)`, /Same full path/.test(card) && /High/i.test(card), card.slice(0, 120).replace(/\n/g, ' '));
    await page.screenshot({ path: path.join(SHOTS, `provenance-node-${theme}.png`) });
    // high only
    await page.locator('[aria-label="Minimum confidence"] >> text=High only').click();
    await sleep(800);
    ok(`${T} "High only" hides medium / low links`, (await page.locator('.cn-edge--medium').count()) === 0 && (await page.locator('.cn-edge--low').count()) === 0);

    // ---------------------------------------------------------------- from a shortcut record: volume -> USB device
    await page.goto(`${APP}/provenance?artifact=${LNK_ID}`);
    await setTheme();
    await page.waitForSelector('.cn-node', { timeout: 15000 });
    await sleep(400);
    ok(`${T} shortcut on E: -> USB device node`, (await page.locator('.cn-node[data-kind="device"]').count()) === 1 && (await page.locator('.cn-node[data-kind="volume"]').count()) === 1);
    await page.screenshot({ path: path.join(SHOTS, `provenance-usb-${theme}.png`) });

    // ---------------------------------------------------------------- super timeline
    await page.goto(`${APP}/super-timeline`);
    await setTheme();
    await page.waitForSelector('.st-tbl tbody tr', { timeout: 15000 });
    await sleep(500);
    ok(`${T} events listed`, (await page.locator('.st-tbl tbody tr').count()) === 100);
    ok(`${T} density chart with bars`, (await page.locator('.st-bar').count()) > 5);
    const head = await page.locator('.fx-head__sub').first().innerText();
    ok(`${T} header shows total events`, /\d[\d,]* events/.test(head), head);
    const notes = await page.locator('.st-notes').innerText();
    ok(`${T} notes: clock skew + time zone statements`, /not measured/.test(notes) && /time zone/i.test(notes));
    await page.screenshot({ path: path.join(SHOTS, `supertimeline-${theme}.png`) });
    // next page
    const first = await page.locator('.st-tbl tbody tr td').first().innerText();
    await page.locator('.st-list__bar button', { hasText: 'Next' }).click();
    await sleep(700);
    ok(`${T} next page`, (await page.locator('.st-tbl tbody tr td').first().innerText()) !== first);
    // filter: file system $FN only
    await page.locator('.st-types label', { hasText: 'fs.fn' }).first().click();
    await sleep(800);
    const types = await page.locator('.st-tbl tbody tr td:nth-child(2)').allInnerTexts();
    ok(`${T} type filter (fs.fn)`, types.length > 0 && types.every((t) => t.includes('fs.fn')), `${types.length} rows`);
    // pivot +-N minutes around the selected event
    await page.goto(`${APP}/super-timeline?types=web.download,web.visit,fs.si,win.lnk`);
    await setTheme();
    await page.waitForSelector('.st-tbl tbody tr');
    await page.locator('.st-tbl tbody tr', { hasText: 'web.download' }).first().click();
    await page.locator('.st-side button', { hasText: 'min around' }).click();
    await page.waitForSelector('.st-pivot');
    await sleep(600);
    ok(`${T} pivot banner + window`, /around/.test(await page.locator('.st-pivot').innerText()) && /around=event/.test(page.url()));
    ok(`${T} pivot row highlighted`, (await page.locator('.st-tbl tr.is-pivot').count()) === 1);
    await page.screenshot({ path: path.join(SHOTS, `supertimeline-pivot-${theme}.png`) });
    await ctx.close();
  }
  await browser.close();
  ok('no page errors', errors.length === 0, errors.slice(0, 5).join(' | '));
  const failed = results.filter((r) => r[0] === 'FAIL');
  console.log(`\n${results.length - failed.length}/${results.length} passed`);
  process.exit(failed.length ? 1 : 0);
})();
