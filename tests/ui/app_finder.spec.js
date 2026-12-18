// Playwright checks for "Possible app data" (web/src/features/appfinder) against the REAL App Finder backend
// (analyser/features/app_finder.py). Seed the synthetic unknown-app case, serve it (built UI) and run:
//   .venv/bin/python tests/ui/app_finder_seed.py /tmp/af_ws          (creates App-Finder-Demo)
//   .venv/bin/python -m analyser serve --workspace /tmp/af_ws --port 8807
//   BASE=http://localhost:8807 node tests/ui/app_finder.spec.js
// Each run decides a few NEW candidates (accept one chat, reject one); re-seed for a pristine case.
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const BASE = process.env.BASE || 'http://localhost:8807';
const CASE_ID = process.env.CASE_ID || 'App-Finder-Demo';
const SHOTS = process.env.SHOTS || '/tmp/claude-0/s/310654599290/scratchpad/redesign/app-finder';
fs.mkdirSync(SHOTS, { recursive: true });
const API = `${BASE}/api/cases/${CASE_ID}`;
const APP = `${BASE}/examine/cases/${CASE_ID}`;

const results = [];
const ok = (name, cond, extra = '') => { results.push([cond ? 'PASS' : 'FAIL', name]); console.log(cond ? 'PASS' : 'FAIL', name, extra); };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const get = async (p) => (await fetch(API + p)).json();
async function until(fn, ms = 10000) {
  for (let t = 0; t < ms; t += 150) { try { if (await fn()) return true; } catch (e) { /* retry */ } await sleep(150); }
  return false;
}

(async () => {
  const all = await get('/app-finder/candidates?page_size=500');
  const fresh = all.items.filter((c) => c.status === 'new');
  const chat = fresh.find((c) => c.kind === 'chat' && (c.sample || []).some((r) => r.direction === 'out')) || fresh.find((c) => c.kind === 'chat');
  const call = all.items.find((c) => c.kind === 'call');
  const loc = all.items.find((c) => c.kind === 'location');
  const rejectMe = fresh.find((c) => c.kind === 'other') || fresh.find((c) => c !== chat);
  ok('seeded case has new candidates (chat, call, location)', !!chat && !!call && !!loc && fresh.length >= 3, `new=${fresh.length}`);
  const browser = await chromium.launch();
  const errors = [];
  let page;
  for (const theme of ['light', 'dark']) {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    await ctx.addInitScript((t) => { try { localStorage.setItem('ca.examiner', 'DC Demo'); localStorage.setItem('ca.theme', t); localStorage.setItem('ca.ui2.theme', t); } catch (e) { /* */ } }, theme);
    page = await ctx.newPage();
    page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
    page.on('console', (m) => { if (m.type() === 'error' && !/404|409|422|Failed to load resource/.test(m.text())) errors.push(`console: ${m.text()}`); });
    const T = `[${theme}]`;
    const live = (await get('/app-finder/candidates?status=new&page_size=500')).items;
    const setTheme = () => page.evaluate((t) => { document.documentElement.dataset.theme = t; }, theme);

    // ---------------------------------------------------------- entry points: More views (badge), Tools, not View
    await page.goto(`${APP}/overview`);
    await setTheme();
    if (theme === 'light') {
      ok(`${T} Overview card shown when new candidates exist`, await until(async () => (await page.locator('[data-testid=af-overview-card]').count()) === 1));
      const ovText = await page.locator('[data-testid=af-overview-card]').innerText();
      ok(`${T} Overview card says heuristic`, /heuristic/i.test(ovText), ovText.replace(/\s+/g, ' '));
      await page.locator('[data-testid=af-overview-card]').screenshot({ path: path.join(SHOTS, 'overview-card-light.png') });
      await page.click('.ex-rail [aria-label="More views"]');
      await page.waitForSelector('.cm');
      const more = page.locator('.cm .cm-item', { hasText: 'Possible app data' });
      ok(`${T} More views lists "Possible app data" with a new-count badge`, await until(async () => (await more.count()) === 1 && new RegExp(String(fresh.length)).test(await more.innerText())), await more.innerText().catch(() => ''));
      await page.keyboard.press('Escape');
      await sleep(200);
      await page.locator('.menubar .mb-item', { hasText: 'View' }).first().dispatchEvent('mousedown');
      await page.waitForSelector('.cm');
      const inView = await page.locator('.cm .cm-item', { hasText: 'Possible app data' }).count();
      await page.keyboard.press('Escape');
      await sleep(200);
      ok(`${T} not in the View menu`, inView === 0, `found ${inView}`);
      await page.locator('.menubar .mb-item', { hasText: 'Tools' }).first().dispatchEvent('mousedown');
      await page.waitForSelector('.cm');
      const inTools = page.locator('.cm .cm-item', { hasText: 'Possible app data' });
      ok(`${T} in the Tools menu`, (await inTools.count()) === 1);
      await inTools.first().click().catch(() => {});
      ok(`${T} Tools item opens the page`, await until(async () => page.url().includes('/app-finder')));
    }
    await page.goto(`${APP}/app-finder`);
    await setTheme();

    // ---------------------------------------------------------- list grouped by database
    ok(`${T} heuristic banner`, await until(async () => /Heuristic — verify before relying on it/.test(await page.locator('.af-banner').innerText())));
    ok(`${T} one row per new candidate`, await until(async () => (await page.locator('[data-testid=candidate]').count()) === live.length), `${await page.locator('[data-testid=candidate]').count()} vs ${live.length}`);
    const nDb = new Set(live.map((c) => c.item_id)).size;
    ok(`${T} grouped by database`, (await page.locator('[data-testid=db-group]').count()) === nDb, `groups=${nDb}`);
    ok(`${T} page badge shows new count`, (await page.locator('[data-testid=new-badge]').innerText()).includes(String(live.length)));
    ok(`${T} confidence meters`, (await page.locator('[data-testid=candidate] [role=meter]').count()) === live.length);
    await page.screenshot({ path: path.join(SHOTS, `list-${theme}.png`) });

    if (theme === 'light') {
      // filters
      await page.locator('.af-filters .ui-chip', { hasText: 'Calls' }).click();
      ok(`${T} kind filter`, await until(async () => {
        const n = await page.locator('[data-testid=candidate]').count();
        return n === fresh.filter((c) => c.kind === 'call').length && (await page.locator('[data-testid=candidate] .af-kind--call').count()) === n;
      }));
      await page.locator('.af-filters .ui-chip', { hasText: 'Calls' }).click();
      await page.getByRole('button', { name: /Any confidence|Minimum confidence/ }).first().click();
      await page.getByRole('option', { name: '≥ 90 %' }).click();
      ok(`${T} confidence filter`, await until(async () => (await page.locator('[data-testid=candidate]').count()) === fresh.filter((c) => c.confidence >= 0.9).length));
      ok(`${T} filter kept in the URL`, page.url().includes('min=0.9'));
      await page.goto(`${APP}/app-finder`);
    }

    // ---------------------------------------------------------- chat candidate detail
    const target = theme === 'light' ? chat : all.items.find((c) => c.kind === 'chat');
    let previewPosts = 0;
    page.on('request', (r) => { if (r.method() === 'POST' && /\/app-finder\/candidates\/\d+\/preview$/.test(r.url())) previewPosts++; });
    await page.goto(`${APP}/app-finder?status=all&candidate=${target.id}`);
    await setTheme();
    await page.waitForSelector('[data-testid=candidate-detail]');
    ok(`${T} column profile table`, await until(async () => (await page.locator('[data-testid=column-profile] tbody tr').count()) > 2));
    ok(`${T} chat preview rendered as bubbles`, await until(async () => {
      const n = await page.locator('[data-testid=preview-chat] .xa-msg').count();
      return n > 0 && n <= 50;
    }), `${await page.locator('[data-testid=preview-chat] .xa-msg').count()} bubbles`);
    const tdet = await get(`/app-finder/candidates/${target.id}`);
    const nOut = (tdet.preview || []).filter((r) => r.direction === 'out').length;
    ok(`${T} bubble sides follow the decoded direction`, (await page.locator('[data-testid=preview-chat] .xa-msg--out').count()) === nOut, `out=${nOut}`);
    ok(`${T} heuristic label on detail`, (await page.locator('[data-testid=candidate-detail] .af-heur').count()) >= 2);
    await page.screenshot({ path: path.join(SHOTS, `chat-detail-${theme}.png`) });
    await page.setViewportSize({ width: 1440, height: 2400 });
    await sleep(400);
    await page.screenshot({ path: path.join(SHOTS, `chat-detail-full-${theme}.png`) });
    await page.setViewportSize({ width: 1440, height: 1000 });

    if (theme === 'light') {
      // live time-format example
      const tsField = page.locator('[data-field=ts]');
      const fmt = tsField.locator('select[aria-label="Time format"]');
      const orig = await fmt.inputValue();
      const ex0 = await tsField.locator('[data-testid=ts-example]').innerText();
      ok(`${T} time example decodes with the proposed format`, /\d{4}-\d\d-\d\d \d\d:\d\d(:\d\d)? UTC/.test(ex0) && !/not a plausible/.test(ex0), ex0.replace(/\s+/g, ' '));
      await fmt.selectOption(orig === 'dmy' ? 'unix_s' : 'dmy');
      ok(`${T} wrong format shows an implausible example`, await until(async () => /not a plausible/.test(await tsField.locator('[data-testid=ts-example]').innerText())));
      ok(`${T} edited mapping re-previews on the server`, await until(async () => previewPosts > 0));
      ok(`${T} "Edited" badge`, (await page.locator('.af-h3row', { hasText: 'Proposed mapping' }).innerText()).includes('EDITED') || (await page.locator('.af-h3row', { hasText: 'Proposed mapping' }).innerText()).toLowerCase().includes('edited'));
      await fmt.selectOption(orig);
      // edit a field (direction outgoing values) and see the preview follow
      const before = previewPosts;
      const dirChips = page.locator('[data-field=direction] .ui-chip');
      if (await dirChips.count()) {
        await dirChips.first().click();
        ok(`${T} direction values editable (preview refreshes)`, await until(async () => previewPosts > before));
        await dirChips.first().click();
      }
      await page.getByRole('button', { name: 'Reset to proposal' }).click().catch(() => {});
      await sleep(300);

      // ---------------------------------------------------------- accept
      await page.getByRole('button', { name: 'Accept…' }).click();
      const dlg = page.getByRole('dialog');
      await dlg.getByLabel('App name').fill('HChat (fictional)');
      ok(`${T} accept dialog: save-definition checkbox ticked by default`, await dlg.locator('input[type=checkbox]').isChecked());
      await page.screenshot({ path: path.join(SHOTS, 'accept-dialog-light.png') });
      await dlg.getByRole('button', { name: 'Accept', exact: true }).click();
      ok(`${T} links to the created records after accept`, await until(async () => (await page.locator('[data-testid=accepted-links]').count()) === 1, 20000));
      const after = await get(`/app-finder/candidates/${target.id}`);
      ok(`${T} candidate accepted on the server`, after.status === 'accepted' && after.app_name === 'HChat (fictional)' && !!after.definition_id, `${after.status} ${after.app_name} ${after.definition_id}`);
      const arts = await get(`/artifacts?locator=${encodeURIComponent(`appfinder:${target.id}:`)}&page_size=5`);
      ok(`${T} artifacts created with appfinder locator`, (arts.total || (arts.items || []).length) > 0, `total=${arts.total}`);
      ok(`${T} accept/reject buttons gone once decided`, (await page.locator('[data-testid=decide-actions]').count()) === 0);
      await page.screenshot({ path: path.join(SHOTS, 'accepted-light.png') });
      await page.getByRole('button', { name: 'Open records' }).click();
      ok(`${T} "Open records" opens Artifacts filtered to the candidate`, await until(async () => page.url().includes('/artifacts?locator=appfinder') && (await page.locator('body').innerText()).length > 0));
      await page.goto(`${APP}/app-finder?status=all&candidate=${target.id}`);
      if (await page.locator('[data-testid=accepted-links]').getByRole('button', { name: 'Conversations' }).count()) {
        await page.locator('[data-testid=accepted-links]').getByRole('button', { name: 'Conversations' }).click();
        ok(`${T} Conversations link`, await until(async () => page.url().includes('/conversations')));
      }

      // ---------------------------------------------------------- reject
      await page.goto(`${APP}/app-finder?candidate=${rejectMe.id}`);
      await page.waitForSelector('[data-testid=candidate-detail]');
      await page.getByRole('button', { name: 'Reject…' }).click();
      await page.getByRole('dialog').getByLabel('Reason').fill('settings table, not user content (UI test)');
      await page.getByRole('dialog').getByRole('button', { name: 'Reject', exact: true }).click();
      ok(`${T} reject recorded with reason`, await until(async () => {
        const r = await get(`/app-finder/candidates/${rejectMe.id}`);
        return r.status === 'rejected' && /UI test/.test(r.decision_note || '');
      }));
      const audit = await get('/audit?page=1');
      const acts = (audit.items || []).map((a) => a.action);
      ok(`${T} accept and reject are audited`, acts.includes('app_finder.accept') && acts.includes('app_finder.reject'), acts.slice(0, 6).join(','));

      // ---------------------------------------------------------- DetailPane note on the SQLite item
      await page.goto(`${APP}/analyse?item=${call.item_id}`);
      const note = page.locator('[data-testid=af-item-note]');
      ok(`${T} DetailPane: "N possible app tables detected"`, await until(async () => /possible app tables? detected/.test(await note.innerText()), 15000));
      await page.locator('.ax-dp').screenshot({ path: path.join(SHOTS, 'detailpane-note-light.png') }).catch(() => {});
      await note.click();
      ok(`${T} note opens the page filtered to the database`, await until(async () => page.url().includes(`item=${call.item_id}`) && (await page.locator('[data-testid=candidate]').count()) === all.items.filter((c) => c.item_id === call.item_id).length));
    }

    // ---------------------------------------------------------- call + location previews
    await page.goto(`${APP}/app-finder?status=all&candidate=${call.id}`);
    await setTheme();
    ok(`${T} call preview rows`, await until(async () => (await page.locator('[data-testid=preview-calls] .af-call').count()) > 0));
    await page.screenshot({ path: path.join(SHOTS, `call-detail-${theme}.png`) });
    await page.goto(`${APP}/app-finder?status=all&candidate=${loc.id}`);
    await setTheme();
    ok(`${T} location preview pins`, await until(async () => (await page.locator('[data-testid=preview-locations] .af-loc__pin').count()) > 0));
    await page.locator('[data-testid=preview-locations]').scrollIntoViewIfNeeded();
    await page.screenshot({ path: path.join(SHOTS, `location-detail-${theme}.png`) });

    // ---------------------------------------------------------- read-only case: preview yes, decisions no
    if (theme === 'light') {
      await page.route(`**/api/cases/${CASE_ID}`, async (route) => {
        const r = await route.fetch(); const j = await r.json();
        await route.fulfill({ response: r, json: { ...j, read_only: true } });
      });
      const ro = fresh.find((c) => c.id !== chat.id && c.id !== rejectMe.id) || loc;
      await page.goto(`${APP}/app-finder?status=all&candidate=${ro.id}`);
      await page.waitForSelector('[data-testid=candidate-detail]');
      await until(async () => (await page.locator('.af-ro').count()) === 1);
      ok(`${T} read-only: no accept / reject / re-detect`, (await page.locator('[data-testid=decide-actions]').count()) === 0 && (await page.getByRole('button', { name: /Re-detect/ }).count()) === 0);
      ok(`${T} read-only: preview still shown`, (await page.locator('[data-testid=candidate-detail] .af-heur').count()) > 0 && (await page.locator('[data-testid=column-profile] tbody tr').count()) > 0);
      await page.unroute(`**/api/cases/${CASE_ID}`);
    }
    await ctx.close();
  }
  await browser.close();
  ok('no page errors', errors.length === 0, errors.slice(0, 5).join(' | '));
  const failed = results.filter((r) => r[0] === 'FAIL').length;
  console.log(`\n${results.length - failed}/${results.length} passed`);
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
