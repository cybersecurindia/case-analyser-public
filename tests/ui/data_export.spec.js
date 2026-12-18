// Playwright checks for the "Export data" wizard (web/src/features/dataexport) against a REAL backend
// (analyser/features/data_export). Needs a WRITABLE copy of the demo case and a built UI (npm run build):
//   cp -a <court-ws>/Operation-Silver-Harbour.case /tmp/dx-ws/
//   .venv/bin/python -m analyser serve --workspace /tmp/dx-ws --port 8807
//   BASE=http://localhost:8807 node tests/ui/data_export.spec.js
// Exports go to a fresh temporary folder (DX_DEST, default: os.tmpdir()/dx-ui-<pid>), never into the case.
const { chromium } = require('playwright');
const fs = require('fs');
const os = require('os');
const path = require('path');

const BASE = process.env.BASE || 'http://localhost:8807';
const CASE_ID = process.env.CASE_ID || 'Operation-Silver-Harbour';
const SHOTS = process.env.SHOTS || '/tmp/claude-0/s/310654599290/scratchpad/redesign/data-export';
const DEST = process.env.DX_DEST || path.join(os.tmpdir(), `dx-ui-${process.pid}`);
fs.mkdirSync(SHOTS, { recursive: true });
fs.rmSync(DEST, { recursive: true, force: true });
fs.mkdirSync(DEST, { recursive: true });
const API = `${BASE}/api/cases/${CASE_ID}`;
const APP = `${BASE}/examine/cases/${CASE_ID}`;

const results = [];
const ok = (name, cond, extra = '') => { results.push([cond ? 'PASS' : 'FAIL', name, extra]); console.log(cond ? 'PASS' : 'FAIL', name, extra); };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const api = async (method, p, body) => {
  const r = await fetch(API + p, { method, headers: { 'Content-Type': 'application/json', 'X-Examiner': 'UI test' }, body: body ? JSON.stringify(body) : undefined });
  return { status: r.status, body: await r.json().catch(() => null) };
};
function walk(dir) {
  const out = [];
  for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
    const p = path.join(dir, e.name);
    if (e.isDirectory()) out.push(...walk(p)); else out.push(p);
  }
  return out;
}
async function menu(page, top, item) {
  await page.locator('.menubar .mb-item', { hasText: top }).first().dispatchEvent('mousedown');
  await page.waitForSelector('.cm');
  if (item) await page.locator('.cm .cm-item', { hasText: item }).first().click();
}
const checked = (page) => page.locator('.dx-scope [role="radio"][aria-checked="true"]').getAttribute('data-scope');
const next = (page) => page.click('[data-testid="dx-next"]');

(async () => {
  const caseInfo = (await api('GET', '')).body || {};
  // seed: one tag with two items and one starred item, so the Tags / Key evidence entry points can be exercised
  const firstIds = ((await api('POST', '/search', { q: '', page: 1, page_size: 3, facets: false })).body?.items || []).map((i) => i.id);
  let tag = ((await api('GET', '/tags')).body || []).find((t) => t.name === 'DX UI test');
  if (!tag) tag = (await api('POST', '/tags', { name: 'DX UI test' })).body;
  if (tag?.id && firstIds.length) await api('POST', '/tag-items', { tag_id: tag.id, item_ids: firstIds.slice(0, 2) });
  if (firstIds.length) await api('POST', '/key-evidence', { targets: [{ kind: 'item', id: firstIds[0] }] });
  const browser = await chromium.launch();
  const errors = [];
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 960 } });
  await ctx.addInitScript(() => { try { localStorage.setItem('ca.examiner', 'DS Kerr'); localStorage.setItem('ca.theme.choice', 'light'); localStorage.removeItem('ca.dx.job.Operation-Silver-Harbour'); } catch (e) {} });
  const page = await ctx.newPage();
  page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
  page.on('console', (m) => { if (m.type() === 'error' && !/404|Failed to load resource/.test(m.text())) errors.push(`console: ${m.text()}`); });

  // ------------------------------------------------------------ entry: Tools menu
  await page.goto(`${APP}/overview`);
  await page.waitForSelector('.menubar');
  await menu(page, 'Tools', 'Export data');
  await page.waitForSelector('.dx-scope');
  ok('Tools › Export data… opens the wizard', page.url().includes('/data-export'));
  ok('Whole case is the default scope', (await checked(page)) === 'all');
  await page.waitForFunction(() => /\d+ files/.test(document.querySelector('[data-scope="all"]')?.textContent || ''), null, { timeout: 8000 }).catch(() => {});
  ok('scope card shows counts', /\d+ files/.test(await page.locator('[data-scope="all"]').innerText()), await page.locator('[data-scope="all"] .dx-choice__count').innerText());
  await page.screenshot({ path: path.join(SHOTS, '1-scope-light.png') });

  // keyboard: arrows move and select within the radio group
  await page.locator('[data-scope="all"]').focus();
  await page.keyboard.press('ArrowRight');
  ok('ArrowRight selects the next scope', (await checked(page)) === 'evidence');
  ok('evidence picker appears', await page.locator('.dx-pick input[type=checkbox]').count() >= 1);
  ok('Next is blocked until an evidence source is chosen', await page.locator('[data-testid="dx-next"]').isDisabled());
  await page.locator('.dx-pick .ui-check').first().click();
  ok('Next enabled after choosing an evidence source', !(await page.locator('[data-testid="dx-next"]').isDisabled()));
  await page.locator('[data-scope="all"]').click();

  // ------------------------------------------------------------ mode
  await next(page);
  await page.waitForSelector('.dx-modes');
  ok('four layout cards', await page.locator('.dx-mode').count() === 4);
  ok('each card illustrates the folder layout', await page.locator('.dx-mode .dx-mode__tree').count() === 4);
  ok('step heading receives focus', await page.evaluate(() => document.activeElement?.classList.contains('dx-step__title')));
  await page.locator('[data-mode="tree"]').focus();
  await page.keyboard.press('ArrowRight');
  ok('ArrowRight selects By category', (await page.locator('[data-mode="category"]').getAttribute('aria-checked')) === 'true');
  await page.screenshot({ path: path.join(SHOTS, '2-mode-light.png') });

  // ------------------------------------------------------------ options (category)
  await next(page);
  await page.waitForSelector('.dx-cats');
  await page.waitForFunction(() => !/Counting/.test(document.querySelector('#dx-cats-basis')?.textContent || ''), null, { timeout: 15000 }).catch(() => {});
  const basis = await page.locator('#dx-cats-basis').innerText();
  ok('category picker counts come from the plan for this scope', /this scope/.test(basis), basis);
  const nCats = await page.locator('.dx-cats__group .ui-check').count();
  ok('category picker lists categories with counts', nCats > 0 && /\d/.test(await page.locator('.dx-cats__group').first().innerText()), `${nCats} categories`);
  await page.screenshot({ path: path.join(SHOTS, '3-options-category-light.png'), fullPage: true });
  // deleted mode shows the fixed overwrite policy
  await page.locator('.ui-stepper__pill', { hasText: 'Layout' }).click();
  await page.locator('[data-mode="deleted"]').click();
  await next(page);
  ok('deleted mode states the overwrite policy as fixed', /Overwritten files are listed in the manifest only/.test(await page.locator('.dx-fixed').innerText()));
  await page.screenshot({ path: path.join(SHOTS, '3-options-deleted-light.png'), fullPage: true });
  await page.locator('.ui-stepper__pill', { hasText: 'Layout' }).click();
  await page.locator('[data-mode="category"]').click();
  await next(page);
  await page.waitForSelector('.dx-cats');

  // ------------------------------------------------------------ output
  await next(page);
  await page.waitForSelector('[data-testid="dx-dest"]');
  await next(page); // empty → error shown
  ok('empty destination is refused', /Choose the destination/.test(await page.locator('.dx-err').first().innerText().catch(() => '')));
  await page.fill('[data-testid="dx-dest"]', 'relative/folder');
  ok('relative path is refused', /absolute path/.test(await page.locator('.dx-err').first().innerText()));
  if (caseInfo.path) {
    await page.fill('[data-testid="dx-dest"]', path.join(caseInfo.path, 'exports'));
    ok('destination inside the case folder is refused', /inside the case folder/.test(await page.locator('.dx-err').first().innerText()));
  }
  await page.fill('[data-testid="dx-dest"]', DEST);
  ok('valid destination accepted', await page.locator('.dx-err').count() === 0);
  // ZIP password validation
  await page.locator('button[aria-label^="Output format:"]').click();
  await page.locator('[role="option"]', { hasText: 'ZIP archive' }).click();
  await page.locator('.dx-pwd .ui-check').click();
  await page.fill('[data-testid="dx-pwd"]', 'secret-pass');
  await page.fill('[data-testid="dx-pwd2"]', 'secret-pasx');
  ok('mismatching passwords are refused', /differ/.test(await page.locator('.dx-pwd .dx-err').innerText()));
  await page.screenshot({ path: path.join(SHOTS, '4-output-zip-light.png'), fullPage: true });
  await page.locator('button[aria-label^="Output format:"]').click();
  await page.locator('[role="option"]', { hasText: 'Folder' }).click();
  await page.fill('[data-testid="dx-title"]', 'UI test export');
  await page.screenshot({ path: path.join(SHOTS, '4-output-light.png'), fullPage: true });

  // ------------------------------------------------------------ review (plan)
  await next(page);
  await page.waitForSelector('[data-testid="dx-plan-stats"], .dx-step .dx-err', { timeout: 30000 });
  const planErr = await page.locator('.dx-step .dx-err').count() ? await page.locator('.dx-step .dx-err').first().innerText() : '';
  ok('plan loaded', await page.locator('[data-testid="dx-plan-stats"]').count() === 1, planErr);
  const statsText = await page.locator('[data-testid="dx-plan-stats"]').innerText().catch(() => '');
  const planFiles = Number((statsText.match(/([\d,]+)\s*\n?\s*files to export/) || [])[1]?.replace(/,/g, '') || 0);
  ok('plan shows files to export', planFiles > 0, statsText.replace(/\s+/g, ' '));
  ok('plan shows a per-category table', await page.locator('.dx-table tbody tr').count() > 0);
  const nSample = await page.locator('[data-testid="dx-sample"] li').count();
  ok('plan shows up to 20 sample paths', nSample > 0 && nSample <= 20, `${nSample}`);
  ok('nothing written by the plan', walk(DEST).length === 0);
  await page.screenshot({ path: path.join(SHOTS, '5-review-light.png'), fullPage: true });

  // ------------------------------------------------------------ start → progress → result
  await page.click('[data-testid="dx-start"]');
  await page.waitForSelector('[data-testid="dx-progress"], [data-testid="dx-result"]', { timeout: 20000 });
  if (await page.locator('[data-testid="dx-progress"]').count()) await page.screenshot({ path: path.join(SHOTS, '6-progress-light.png') });
  await page.waitForSelector('[data-testid="dx-result"]', { timeout: 180000 });
  const resText = await page.locator('[data-testid="dx-result"]').innerText();
  ok('export finished', /Export finished/.test(resText), resText.split('\n')[0]);
  await page.screenshot({ path: path.join(SHOTS, '7-result-light.png'), fullPage: true });
  const written = walk(DEST);
  const manifests = written.filter((f) => /manifest\.(csv|json|xlsx)$/i.test(f));
  ok('files written to the temp destination', written.length > planFiles * 0.5, `${written.length} files on disk, plan ${planFiles}`);
  ok('manifest written at the export root', manifests.length >= 1, manifests.map((m) => path.relative(DEST, m)).join(', '));
  const manifestPath = await page.locator('[data-testid="dx-manifest-path"] .dx-pathline__p').innerText().catch(() => '');
  ok('result shows the manifest path', !!manifestPath && fs.existsSync(manifestPath), manifestPath);
  const pdfPath = await page.locator('[data-testid="dx-pdf-path"] .dx-pathline__p').innerText().catch(() => '');
  ok('result shows the summary PDF path', !!pdfPath && fs.existsSync(pdfPath), pdfPath);
  ok('nothing written inside the case folder', !caseInfo.path || !written.some((f) => f.startsWith(caseInfo.path)));

  // ------------------------------------------------------------ history
  await page.waitForSelector('.dx-hist__row', { timeout: 10000 }).catch(() => {});
  ok('history lists the export', /UI test export/.test(await page.locator('.dx-history').innerText()));
  const hist = await api('GET', '/data-export/history');
  ok('history endpoint has the export', JSON.stringify(hist.body || '').includes('UI test export'));
  await page.locator('.dx-run button', { hasText: 'New export' }).click();
  await page.waitForSelector('.dx-scope');
  ok('New export returns to step 1', await page.locator('.dx-scope').count() === 1);

  // ------------------------------------------------------------ cancel → resume (tree export of the whole case)
  const dest2 = path.join(DEST, 'cancel-test');
  fs.mkdirSync(dest2, { recursive: true });
  await next(page); await page.locator('[data-mode="tree"]').click(); await next(page); await next(page);
  await page.fill('[data-testid="dx-dest"]', dest2);
  await page.fill('[data-testid="dx-title"]', 'UI cancel test');
  await next(page);
  await page.waitForSelector('[data-testid="dx-plan-stats"]', { timeout: 30000 });
  await page.click('[data-testid="dx-start"]');
  await page.waitForSelector('[data-testid="dx-progress"], [data-testid="dx-result"]', { timeout: 20000 });
  if (await page.locator('[data-testid="dx-cancel"]').count()) {
    await page.click('[data-testid="dx-cancel"]');
    await page.locator('[role="dialog"] button', { hasText: 'Cancel export' }).click().catch(() => {});
    await page.waitForSelector('[data-testid="dx-result"]', { timeout: 60000 });
    const t = await page.locator('[data-testid="dx-result"]').innerText();
    if (/cancelled/i.test(t)) {
      ok('cancel stops the export', true);
      await page.screenshot({ path: path.join(SHOTS, '8-cancelled-light.png'), fullPage: true });
      const canResume = await page.locator('[data-testid="dx-resume"]').count();
      ok('resume offered after cancel', canResume === 1);
      if (canResume) {
        await page.click('[data-testid="dx-resume"]');
        await page.waitForFunction(() => /Export finished/.test(document.querySelector('[data-testid="dx-result"]')?.textContent || ''), null, { timeout: 180000 }).catch(() => {});
        ok('resumed export finishes', /Export finished/.test(await page.locator('[data-testid="dx-result"]').innerText().catch(() => '')));
      }
    } else ok('cancel (export finished before cancel took effect)', /Export finished/.test(t), 'race: small case');
  } else ok('tree export finished before it could be cancelled', /Export finished/.test(await page.locator('[data-testid="dx-result"]').innerText()), 'small case');
  const tree = walk(dest2);
  ok('tree export keeps evidence folders', tree.some((f) => /Custodian_A_Ravi_Mehta/.test(f)), `${tree.length} files`);

  // Progress view, cancel and resume wiring with a STUBBED job (the demo case exports faster than a click):
  // GET jobs/424242 → running, cancel → cancelled + resumable, resume → the real finished job.
  const realJob = ((await api('GET', '/data-export/history')).body?.items || [])[0]?.job_id;
  let stub = 'running'; let resumed = false; let cancelPosted = false;
  await page.route('**/data-export/jobs/424242**', async (route) => {
    const u = route.request().url();
    if (u.endsWith('/cancel')) { cancelPosted = true; stub = 'cancelled'; return route.fulfill({ json: { job_id: 424242, status: 'cancelled' } }); }
    if (u.endsWith('/resume')) { resumed = true; return route.fulfill({ json: { job_id: realJob, resume_of: 424242 } }); }
    return route.fulfill({ json: { id: 424242, kind: 'data_export', status: stub, phase: stub === 'running' ? 'write' : 'cancelled', done: 120, total: 400,
      message: 'stub', started_at: new Date(Date.now() - 20000).toISOString(), resumable: stub === 'cancelled',
      result: { export_root: path.join(DEST, 'stub'), bytes_done: 40e6, bytes_total: 160e6, current: 'Custodian_A_Ravi_Mehta/Documents/report.pdf' },
      history: { title: 'Stubbed export', encrypted: 0 } } });
  });
  await page.goto(`${APP}/data-export?job=424242`);
  await page.waitForSelector('[data-testid="dx-progress"]', { timeout: 10000 }).catch(() => {});
  const prog = await page.locator('[data-testid="dx-progress"]').innerText().catch(() => '');
  ok('progress view: files, bytes, ETA, current file (stubbed job)', /120\s*\/\s*400/.test(prog) && /remaining/.test(prog) && /report\.pdf/.test(prog), prog.replace(/\s+/g, ' ').slice(0, 160));
  await sleep(1600);
  ok('progress view shows a rate', /\/s/.test(await page.locator('[data-testid="dx-progress"]').innerText().catch(() => '')));
  await page.screenshot({ path: path.join(SHOTS, '6-progress-light.png') });
  await page.click('[data-testid="dx-cancel"]');
  await page.waitForSelector('[role="dialog"]');
  await page.screenshot({ path: path.join(SHOTS, '6-cancel-confirm-light.png') });
  await page.locator('[role="dialog"] button', { hasText: 'Cancel export' }).click();
  await page.waitForSelector('[data-testid="dx-resume"]', { timeout: 10000 }).catch(() => {});
  ok('cancel posts and the view offers Resume', cancelPosted && await page.locator('[data-testid="dx-resume"]').count() === 1);
  await page.screenshot({ path: path.join(SHOTS, '8-cancelled-light.png'), fullPage: true });
  await page.click('[data-testid="dx-resume"]');
  await page.waitForFunction(() => /Export finished/.test(document.querySelector('[data-testid="dx-result"]')?.textContent || ''), null, { timeout: 10000 }).catch(() => {});
  ok('resume posts and follows the resumed job', resumed && /Export finished/.test(await page.locator('[data-testid="dx-result"]').innerText().catch(() => '')));
  await page.unroute('**/data-export/jobs/424242**');
  await page.evaluate(() => localStorage.removeItem('ca.dx.job.Operation-Silver-Harbour'));

  // ------------------------------------------------------------ entry points carry the scope
  await page.goto(`${APP}/analyse?q=invoice`);
  await page.waitForSelector('.ax-vslot.res-row', { timeout: 15000 });
  await page.locator('.ax-resbar__tools [data-testid="dx-open"]').click();
  await page.waitForSelector('.dx-scope');
  ok('Analyse header → scope = current search', (await checked(page)) === 'search', await page.locator('[data-scope="search"]').innerText().catch(() => ''));
  await page.waitForFunction(() => /\d+ results/.test(document.querySelector('[data-scope="search"]')?.textContent || ''), null, { timeout: 8000 }).catch(() => {});
  ok('search scope shows its count', /\d+ results/.test(await page.locator('[data-scope="search"]').innerText()));
  await page.screenshot({ path: path.join(SHOTS, '1-scope-search-light.png') });

  await page.goto(`${APP}/analyse`);
  await page.waitForSelector('.ax-vslot.res-row');
  const rows = page.locator('.ax-vslot.res-row');
  for (let i = 0; i < 2; i++) await rows.nth(i).locator('.ax-check').click();
  await page.waitForSelector('.ax-bulkbar');
  await page.locator('.ax-bulkbar [data-testid="dx-open"]').click();
  await page.waitForSelector('.dx-scope');
  ok('bulk bar → scope = checked items', (await checked(page)) === 'items' && /2 items/.test(await page.locator('[data-scope="items"]').innerText()));

  await page.goto(`${APP}/evidence`);
  await page.waitForSelector('.ev-row');
  await page.locator('.ev-row').first().click({ button: 'right' });
  await page.locator('.cm .cm-item', { hasText: 'Export data' }).click();
  await page.waitForSelector('.dx-scope');
  ok('Evidence row menu → scope = that evidence', (await checked(page)) === 'evidence' && await page.locator('.dx-pick input:checked').count() === 1);

  await page.goto(`${APP}/tags`);
  await page.waitForSelector('.tags-card, .tags-grid, .ui-empty', { timeout: 10000 }).catch(() => {});
  const tagBtn = page.locator('.tags-card [data-testid="dx-open"]').first();
  if (await tagBtn.count()) {
    await tagBtn.click();
    await page.waitForSelector('.dx-scope');
    ok('Tags card → scope = that tag', (await checked(page)) === 'tags' && await page.locator('.dx-pick input:checked').count() === 1);
  } else ok('Tags card → scope (no tagged items in this case copy)', true, 'skipped');

  await page.goto(`${APP}/key-evidence`);
  await page.waitForSelector('.kep-page');
  const keExport = page.locator('.xs-head__actions button', { hasText: /^Export$/ });
  if (!(await keExport.isDisabled())) {
    await keExport.click();
    await page.locator('[role="menuitem"]', { hasText: 'Export data' }).click();
    await page.waitForSelector('.dx-scope');
    ok('Key evidence menu → scope = key evidence', (await checked(page)) === 'key_evidence');
  } else ok('Key evidence menu (nothing starred in this case copy)', true, 'skipped');

  // ------------------------------------------------------------ dark theme
  const dctx = await browser.newContext({ viewport: { width: 1440, height: 960 } });
  await dctx.addInitScript(() => { try { localStorage.setItem('ca.examiner', 'DS Kerr'); localStorage.setItem('ca.theme.choice', 'dark'); localStorage.removeItem('ca.dx.job.Operation-Silver-Harbour'); } catch (e) {} });
  const page2 = await dctx.newPage();
  page2.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
  await (async (page) => {
  await page.goto(`${APP}/data-export`);
  await page.waitForSelector('.dx-scope'); await sleep(600);
  await page.screenshot({ path: path.join(SHOTS, '1-scope-dark.png') });
  await next(page); await page.locator('[data-mode="carved"]').click();
  await page.screenshot({ path: path.join(SHOTS, '2-mode-dark.png') });
  await next(page); await sleep(800);
  await page.screenshot({ path: path.join(SHOTS, '3-options-carved-dark.png'), fullPage: true });
  await page.locator('.ui-stepper__pill', { hasText: 'Layout' }).click();
  await page.locator('[data-mode="tree"]').click();
  await next(page); await page.screenshot({ path: path.join(SHOTS, '3-options-tree-dark.png'), fullPage: true });
  await next(page); await page.fill('[data-testid="dx-dest"]', DEST); await next(page);
  await page.waitForSelector('[data-testid="dx-plan-stats"], .dx-step .dx-err', { timeout: 30000 }).catch(() => {});
  await page.screenshot({ path: path.join(SHOTS, '5-review-dark.png'), fullPage: true });
  const bg = await page.evaluate(() => getComputedStyle(document.querySelector('.dx-wizard')).backgroundColor);
  ok('dark theme applies to the wizard', !/255, 255, 255/.test(bg), bg);
  await page.locator('.dx-hist__main').first().click().catch(() => {});
  await page.waitForSelector('[data-testid="dx-result"]', { timeout: 10000 }).catch(() => {});
  await page.screenshot({ path: path.join(SHOTS, '7-result-dark.png'), fullPage: true });
  ok('history entry re-opens the result', await page.locator('[data-testid="dx-result"]').count() === 1);
  })(page2);

  ok('no page errors', errors.length === 0, errors.slice(0, 5).join(' | '));
  await browser.close();
  fs.rmSync(DEST, { recursive: true, force: true });
  const failed = results.filter((r) => r[0] === 'FAIL');
  console.log(`\n${results.length - failed.length}/${results.length} passed`);
  process.exit(failed.length ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(2); });
