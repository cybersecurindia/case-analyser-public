// Playwright checks for MIRA Examine (browser fallback + simulated pywebview bridge).
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const BASE = process.env.BASE || 'http://localhost:8791';
const S = '/tmp/claude-0/s/310654599290/scratchpad';
const SHOTS = path.join(S, 'examine-shots');
const OUT = path.join(S, 'pw-out');
const CASE_ID = 'Operation-Silver-Harbour';
const CASE_PATH = path.join(S, 'ews', 'Operation-Silver-Harbour.case');
fs.mkdirSync(SHOTS, { recursive: true });
fs.rmSync(OUT, { recursive: true, force: true });
fs.mkdirSync(OUT, { recursive: true });

const results = [];
const ok = (name, cond, extra = '') => { results.push([cond ? 'PASS' : 'FAIL', name, extra]); console.log(cond ? 'PASS' : 'FAIL', name, extra); };
const shot = (page, n) => page.screenshot({ path: path.join(SHOTS, `${n}.png`) });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function menu(page, top, item) {
  await page.locator('.menubar .mb-item', { hasText: top }).first().dispatchEvent('mousedown');
  await page.waitForSelector('.cm');
  if (item) await page.locator('.cm .cm-item', { hasText: item }).first().click();
}

(async () => {
  const browser = await chromium.launch();
  const errors = [];

  // ======================================================== browser fallback
  {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, acceptDownloads: true });
    await ctx.addInitScript(() => { try { localStorage.setItem('ca.examiner', 'DS Kerr'); } catch (e) {} });
    const page = await ctx.newPage();
    page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
    page.on('console', (m) => { if (m.type() === 'error' && !/404|Failed to load resource/.test(m.text())) errors.push(`console: ${m.text()}`); });

    await page.goto(`${BASE}/examine/`);
    await page.waitForSelector('.recent-row');
    ok('home lists cases (browser fallback via /api/cases)', await page.locator('.recent-row').count() >= 1);
    ok('home has Open case… and Process new evidence…', (await page.locator('.start-action').count()) === 2);
    await shot(page, '01-home');

    // Open case… in browser → dialog with path input
    await page.keyboard.press('Control+o');
    await page.waitForSelector('.modal');
    ok('Ctrl+O opens Open-case dialog (browser)', await page.locator('.modal input.mono').isVisible());
    await page.fill('.modal input.mono', CASE_PATH);
    await shot(page, '02-open-dialog');
    await page.locator('.modal .btn.primary', { hasText: 'Open' }).click();
    await page.waitForURL(/\/examine\/cases\/.+\/overview/);
    await page.waitForSelector('.ov-title');
    await page.waitForSelector('.statusbar .sb-case');
    ok('open by path → Overview', /\/cases\/Operation-Silver-Harbour(-\d+)?\/overview/.test(page.url()), page.url());
    ok('window title', (await page.title()) === 'Arcanix MIRA Examine — Operation Silver Harbour', await page.title());
    const sb = await page.locator('.statusbar').innerText();
    ok('status bar: case name, items, read-only badge', /Operation Silver Harbour/.test(sb) && /392 items/.test(sb) && /read-only/i.test(sb), sb.replace(/\n/g, ' | '));
    await shot(page, '03-overview');

    // menus
    await menu(page, 'File');
    await page.locator('.cm .cm-item', { hasText: 'Recent cases' }).hover();
    await sleep(300);
    ok('File menu with Recent cases submenu', (await page.locator('.cm').count()) === 2);
    await shot(page, '04-menu-file');
    await page.keyboard.press('Escape'); await page.keyboard.press('Escape');
    await menu(page, 'View');
    ok('View menu shows Ctrl+2 accelerator', (await page.locator('.cm .cm-item', { hasText: 'Analyse' }).innerText()).includes('Ctrl+2'));
    await page.locator('.menubar .mb-item', { hasText: 'Tools' }).hover();
    await sleep(150);
    ok('hover switches to Tools menu', (await page.locator('.cm .cm-item', { hasText: 'Verify case integrity' }).count()) === 1);
    await shot(page, '05-menu-tools');
    await page.locator('.menubar .mb-item', { hasText: 'View' }).hover();
    await page.locator('.cm .cm-item', { hasText: 'Analyse' }).first().click();
    await page.waitForURL(/\/analyse/);
    await page.waitForSelector('.res-row[role=option]');

    // shortcuts
    await page.keyboard.press('Control+3'); await page.waitForURL(/\/tree/);
    ok('Ctrl+3 → File Tree', page.url().includes('/tree'));
    await page.keyboard.press('Control+1'); await page.waitForURL(/\/overview/);
    ok('Ctrl+1 → Overview', page.url().includes('/overview'));
    await page.keyboard.press('Alt+ArrowLeft'); await page.waitForURL(/\/tree/);
    ok('Alt+← goes back', page.url().includes('/tree'));
    await page.keyboard.press('Control+2'); await page.waitForURL(/\/analyse/);
    await page.waitForSelector('.res-row[role=option]');
    await page.keyboard.press('F5');
    await page.waitForSelector('.toast', { hasText: 'Refreshed' });
    ok('F5 refreshes in-app (no reload)', page.url().includes('/analyse'));
    await page.keyboard.press('Control+f');
    ok('Ctrl+F focuses search', await page.evaluate(() => document.activeElement?.hasAttribute('data-search-focus')));
    await page.keyboard.type('invoice');
    await page.keyboard.press('Enter');
    await page.waitForFunction(() => /invoice/.test(location.search));
    await page.waitForSelector('.res-row[role=option]');
    await sleep(400);
    const sb2 = await page.locator('.statusbar').innerText();
    ok('status bar shows results + filter count', /shown/.test(sb2) && /1 filter/.test(sb2), sb2.replace(/\n/g, ' | '));

    // select + check rows, context menu
    const rows = page.locator('.res-row[role=option]');
    await rows.nth(0).click();
    await page.keyboard.press('Space');
    await page.keyboard.press('ArrowDown');
    await page.keyboard.press('Space');
    await sleep(150);
    ok('status bar selected count', /2 selected/.test(await page.locator('.statusbar').innerText()));
    await rows.nth(1).click({ button: 'right' });
    await page.waitForSelector('.cm');
    const cmText = await page.locator('.cm').innerText();
    ok('row context menu items', ['Open', 'Open in new window', 'Show family', 'Tag 2 checked items', 'Copy', 'Save native as', 'Filter to this'].every((t) => cmText.includes(t)) || ['Open', 'Open in new window', 'Copy', 'Save native as', 'Filter to this'].every((t) => cmText.includes(t)), cmText.replace(/\n/g, ' | '));
    await page.locator('.cm .cm-item', { hasText: /^Tag/ }).first().hover();
    await sleep(300);
    await shot(page, '06-context-tag');
    await page.locator('.cm .cm-item', { hasText: 'Copy' }).first().hover();
    await sleep(300);
    ok('Copy submenu has MD5 / SHA-256', (await page.locator('.cm').nth(1).innerText()).includes('SHA-256'));
    await shot(page, '07-context-copy');
    await page.keyboard.press('Escape');
    await sleep(100);
    if (await page.locator('.cm').count()) { await page.mouse.click(700, 500); }

    // Ctrl+T tag dialog
    await page.keyboard.press('Control+t');
    await page.waitForSelector('[role=dialog][aria-modal=true]');
    ok('Ctrl+T opens Tag dialog for 2 items', /Tag 2 items/.test(await page.locator('[role=dialog][aria-modal=true] h2').innerText()));
    await page.keyboard.type('Relevant');
    await shot(page, '08-tag-dialog');
    await page.keyboard.press('Enter');
    await page.waitForSelector('.toast.success');
    ok('tag applied', /Tagged/.test(await page.locator('.toast.success').innerText()));

    // Ctrl+E export dialog → download
    await page.keyboard.press('Control+e');
    await page.waitForSelector('.modal');
    ok('Ctrl+E opens Export dialog (checked items preselected)', await page.locator('.modal input[type=radio]').first().isChecked());
    await shot(page, '09-export-dialog');
    await page.locator('.modal .btn.primary').click();
    await page.waitForSelector('.modal .btn.primary:has-text("Download")', { timeout: 30000 });
    const [dl] = await Promise.all([page.waitForEvent('download'), page.locator('.modal .btn.primary:has-text("Download")').click()]);
    ok('export downloaded (browser fallback)', /\.zip$/.test(dl.suggestedFilename()), dl.suggestedFilename());

    // facets/category context menu
    await page.locator('.cat-tree [aria-level="2"] > .ui-navtree__row').first().click({ button: 'right' });
    ok('category context menu', (await page.locator('.cm').innerText()).includes('Add to filter'));
    await page.keyboard.press('Escape');

    // Tree context menu
    await page.keyboard.press('Control+3');
    await page.waitForSelector('.ftree .ui-navtree__row');
    await page.locator('.ftree .ui-navtree__row').first().click({ button: 'right' });
    await page.waitForSelector('.cm');
    ok('tree node context menu', /Open in Analyse/.test(await page.locator('.cm').innerText()));
    await shot(page, '10-tree-context');
    await page.keyboard.press('Escape');

    // Entities context
    await page.keyboard.press('Control+5');
    await page.waitForSelector('.ent-row');
    await page.locator('.ent-row').first().click({ button: 'right' });
    await page.waitForSelector('.cm');
    ok('entity context menu', /Show items containing this/.test(await page.locator('.cm').innerText()));
    await page.keyboard.press('Escape');
    await page.locator('.ax-drawer [aria-label=Close]').click().catch(() => {});

    // Communications graph node context
    await page.keyboard.press('Control+6');
    await page.waitForSelector('.graph-canvas svg g g[transform]');
    await sleep(500);
    const node = page.locator('.graph-canvas svg g g[transform] circle').nth(1);
    await node.click({ button: 'right', force: true });
    await page.waitForSelector('.cm');
    ok('graph node context menu', /Focus ego network/.test(await page.locator('.cm').innerText()));
    await shot(page, '11-graph-context');
    await page.keyboard.press('Escape');

    // Evidence page (read-only)
    await menu(page, 'View', 'Evidence');
    await page.waitForSelector('.ev-row');
    ok('Evidence page lists 4 sources, no add form', (await page.locator('.ev-row').count()) === 4 && (await page.locator('input[placeholder*="Exports"]').count()) === 0);
    ok('Add evidence in MIRA Process button', (await page.locator('button', { hasText: 'Add evidence in MIRA Process' }).count()) >= 1);
    await shot(page, '12-evidence');

    // Zoom: Ctrl+Plus, context menu stays under the cursor
    await page.keyboard.press('Control+2');
    await page.waitForSelector('.res-row[role=option]');
    await page.keyboard.press('Control+Equal');
    await sleep(200);
    ok('zoom shown in status bar', /110%/.test(await page.locator('.statusbar').innerText()));
    const r = await page.locator('.res-row[role=option]').nth(0).boundingBox();
    await page.mouse.click(r.x + 200, r.y + 10, { button: 'right' });
    await page.waitForSelector('.cm');
    const cb = await page.locator('.cm').boundingBox();
    ok('context menu positioned at cursor under zoom', Math.abs(cb.x - (r.x + 200)) < 4 && Math.abs(cb.y - (r.y + 10)) < 4, JSON.stringify({ cb, at: [r.x + 200, r.y + 10] }));
    await shot(page, '13-zoom-context');
    await page.keyboard.press('Escape');
    await page.keyboard.press('Control+0');
    ok('layout fits window at zoom reset', await page.evaluate(() => document.querySelector('.statusbar').getBoundingClientRect().bottom <= window.innerHeight + 1));

    // pop-out item window (deep link)
    const id = await page.evaluate(() => new URLSearchParams(location.search).get('item'));
    const pop = await ctx.newPage();
    pop.on('pageerror', (e) => errors.push(`popout pageerror: ${e.message}`));
    await pop.setViewportSize({ width: 1100, height: 820 });
    await pop.goto(`${BASE}/examine/?case=${CASE_ID}&item=${id || 1}&popout=1`);
    await pop.waitForSelector('.dp-h h2');
    ok('pop-out deep link renders item viewer', pop.url().includes(`/cases/${CASE_ID}/item/`));
    await shot(pop, '14-popout');
    await pop.close();

    // deep link ?case= → overview
    await page.goto(`${BASE}/examine/?case=${CASE_ID}`);
    await page.waitForURL(/\/overview/);
    ok('deep link ?case=<id> → Overview', page.url().endsWith(`/cases/${CASE_ID}/overview`));

    // light theme
    await page.keyboard.press('Control+Shift+L');
    await page.waitForSelector('.ov-title');
    await sleep(300);
    await shot(page, '15-light-overview');
    await page.keyboard.press('Control+Shift+L');

    // no browser context menu on chrome; Copy menu on selected text
    await page.locator('.ov-title').click({ button: 'right' });
    ok('no menu on plain chrome right-click', (await page.locator('.cm').count()) === 0);
    await ctx.close();
  }

  // ======================================================== simulated desktop bridge
  {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    await ctx.addInitScript(({ CASE_PATH, OUT }) => {
      window.__calls = [];
      const rec = (name, ret) => (...args) => { window.__calls.push([name, ...args]); return Promise.resolve(typeof ret === 'function' ? ret(...args) : ret); };
      const api = {
        pick_folder: rec('pick_folder', null),
        pick_case: rec('pick_case', CASE_PATH),
        save_file: rec('save_file', (name) => `${OUT}/${name}`),
        copy_file: rec('copy_file', true),
        reveal: rec('reveal', undefined),
        open_examiner: rec('open_examiner', undefined),
        open_processor: rec('open_processor', undefined),
        recent_cases: rec('recent_cases', [{ path: CASE_PATH, name: 'Operation Silver Harbour', opened_at: '2026-12-17T20:00:00Z' }]),
        add_recent: rec('add_recent', undefined),
        app_info: rec('app_info', { app: 'examiner', version: '9.9.9-test', data_dir: '/data', default_case_dir: '/cases', initial_case: null }),
        set_title: rec('set_title', undefined),
        open_window: rec('open_window', undefined),
      };
      window.pywebview = {};
      setTimeout(() => { window.pywebview.api = api; window.dispatchEvent(new Event('pywebviewready')); }, 150);
      try { localStorage.setItem('ca.examiner', 'DS Kerr'); localStorage.removeItem('ca.zoom'); } catch (e) {}
    }, { CASE_PATH, OUT });
    const page = await ctx.newPage();
    page.on('pageerror', (e) => errors.push(`desktop pageerror: ${e.message}`));
    const calls = () => page.evaluate(() => window.__calls);
    const called = async (n) => (await calls()).filter((c) => c[0] === n);

    await page.goto(`${BASE}/examine/`);
    await page.waitForSelector('.recent-row');
    ok('desktop: recent list from bridge', (await page.locator('.section-title', { hasText: 'Recent cases' }).count()) === 1 && (await called('recent_cases')).length > 0);
    await shot(page, '16-desktop-home');
    await page.locator('.start-action.primary').click();
    await page.waitForURL(/\/overview/);
    await page.waitForSelector('.ov-title');
    ok('desktop: Open case… → pick_case → overview', (await called('pick_case')).length === 1);
    ok('desktop: add_recent called', (await called('add_recent')).some((c) => c[1] === CASE_PATH));
    await sleep(200);
    ok('desktop: set_title', (await called('set_title')).some((c) => c[1] === 'Arcanix MIRA Examine — Operation Silver Harbour'));

    // Help › About uses app_info
    await menu(page, 'Help', 'About Arcanix MIRA Examine');
    await page.waitForSelector('.modal');
    ok('About shows version from app_info', /9\.9\.9-test/.test(await page.locator('.modal').innerText()));
    await shot(page, '17-about');
    await page.keyboard.press('Escape');

    // Evidence → open_processor(case path)
    await menu(page, 'View', 'Evidence');
    await page.locator('button', { hasText: 'Add evidence in MIRA Process' }).first().click();
    ok('desktop: open_processor(case.path)', (await called('open_processor')).some((c) => c[1] === CASE_PATH));

    // Save native via context menu
    await page.keyboard.press('Control+2');
    await page.waitForSelector('.res-row[role=option]');
    const first = page.locator('.res-row[role=option]').first();
    await first.click({ button: 'right' });
    await page.locator('.cm .cm-item', { hasText: 'Save native as' }).click();
    await page.waitForSelector('.toast.success');
    const saved = (await called('save_file'))[0];
    const dst = saved && `${OUT}/${saved[1]}`;
    ok('desktop: save native → save_file + server write', !!saved && fs.existsSync(dst), dst);
    await page.locator('.toast.success .btn', { hasText: 'Show in folder' }).click();
    ok('desktop: Show in folder → reveal(dst)', (await called('reveal')).some((c) => c[1] === dst));

    // Detail pane: Save native… button and Ctrl+S
    await first.click();
    await page.waitForSelector('.dp-actions');
    ok('desktop: detail pane shows Save native…', (await page.locator('.dp-actions button', { hasText: 'Save native' }).count()) === 1);
    ok('desktop: no target=_blank links', (await page.locator('a[target=_blank]').count()) === 0);
    await page.locator('.dp-h [aria-label="Open in new window"]').click();
    ok('desktop: open in new window → open_window(url)', (await called('open_window')).some((c) => /popout=1/.test(c[1])));
    await shot(page, '18-desktop-analyse');

    // Export → save_file + copy_file(<case>/exports/<name>)
    await page.keyboard.press('Space');
    await page.keyboard.press('Control+e');
    await page.waitForSelector('.modal');
    await page.locator('.modal .btn.primary').click();
    await page.waitForSelector('.modal .btn.primary:has-text("Save as")', { timeout: 30000 });
    await shot(page, '19-desktop-export-done');
    await page.locator('.modal .btn.primary:has-text("Save as")').click();
    await page.waitForSelector('.toast.success:has-text("Export saved")');
    const cp = (await called('copy_file'))[0];
    ok('desktop: export → copy_file(case/exports/name, dst)', !!cp && cp[1].startsWith(path.join(CASE_PATH, 'exports')) && fs.existsSync(cp[1]) && cp[2].startsWith(OUT), JSON.stringify(cp));

    // Report → save_file + server write
    await menu(page, 'File', 'Generate report');
    await page.waitForSelector('.modal');
    await page.fill('.modal input.input', 'Interim findings');
    await page.locator('.modal .btn.primary').click();
    await page.waitForSelector('.toast.success:has-text("Report saved")');
    const rp = (await called('save_file')).find((c) => /\.html$/.test(c[1]));
    ok('desktop: report saved to chosen path', !!rp && fs.existsSync(`${OUT}/${rp[1]}`) && fs.readFileSync(`${OUT}/${rp[1]}`, 'utf8').includes('Interim findings'), rp && rp[1]);

    // Close case → start screen, title reset
    await page.keyboard.press('Control+F4');
    await page.waitForSelector('.start-action');
    ok('desktop: Close case → start screen + set_title("Arcanix MIRA Examine")', (await called('set_title')).some((c) => c[1] === 'Arcanix MIRA Examine'));
    await ctx.close();
  }

  // ======================================================== initial_case from command line, once per window
  {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    await ctx.addInitScript(({ CASE_PATH }) => {
      const r = (v) => () => Promise.resolve(v);
      window.pywebview = { api: { pick_folder: r(null), pick_case: r(null), save_file: r(null), copy_file: r(true), reveal: r(), open_examiner: r(), open_processor: r(), recent_cases: r([]), add_recent: r(), set_title: r(), app_info: r({ app: 'examiner', version: 't', data_dir: '/d', default_case_dir: '/c', initial_case: CASE_PATH }) } };
    }, { CASE_PATH });
    const page = await ctx.newPage();
    await page.goto(`${BASE}/examine/`);
    await page.waitForURL(/\/overview/, { timeout: 10000 });
    ok('desktop: initial_case opened at start', true);
    await page.waitForSelector('.statusbar .sb-case');
    await page.keyboard.press('Control+F4');
    try { await page.waitForSelector('.start-action', { timeout: 8000 }); } catch (e) { console.log('URL after close', page.url()); await shot(page, 'zz-debug'); }
    await sleep(800);
    ok('desktop: closing does not re-open initial_case', !page.url().includes('/cases/'));
    await ctx.close();
  }

  await browser.close();
  ok('no page errors', errors.length === 0, errors.join(' || '));
  const failed = results.filter((r) => r[0] === 'FAIL');
  console.log(`\n${results.length - failed.length}/${results.length} passed`);
  process.exit(failed.length ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(2); });
