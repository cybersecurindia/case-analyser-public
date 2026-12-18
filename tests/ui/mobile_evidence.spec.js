// Playwright checks for adding mobile extractions as evidence in the Case Processor wizard
// (web/src/process/wizard/{SourcesStep,MobileSource}.tsx, analyser/ingest/file_evidence.py). Real backend, built UI:
//   .venv/bin/python tests/ui/mobile_evidence_seed.py /tmp/mob_ws
//   (cd web && npm run build)
//   .venv/bin/python -m analyser serve --workspace /tmp/mob_ws --port 8808
//   SRC=/tmp/mob_ws/_src node tests/ui/mobile_evidence.spec.js
// The desktop file pickers are simulated (window.pywebview.api) so the Browse buttons can be exercised.
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const BASE = process.env.BASE || 'http://localhost:8808';
const CASE_ID = process.env.CASE_ID || 'Mobile-Demo';
const SRC = process.env.SRC || '/tmp/mob_ws/_src';
const SHOTS = process.env.SHOTS || '/tmp/claude-0/s/310654599290/scratchpad/redesign/mobile-evidence';
fs.mkdirSync(SHOTS, { recursive: true });

const results = [];
const ok = (name, cond, extra = '') => { results.push([cond ? 'PASS' : 'FAIL', name]); console.log(cond ? 'PASS' : 'FAIL', name, extra); };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function until(fn, ms = 15000) {
  for (let t = 0; t < ms; t += 150) { try { if (await fn()) return true; } catch (e) { /* retry */ } await sleep(150); }
  return false;
}

const BRIDGE = () => {
  window.__pickFile = null;
  window.__pickFolder = null;
  window.pywebview = {
    api: {
      app_info: async () => ({ app: 'processor', version: 'test', data_dir: '/tmp', default_case_dir: '/tmp' }),
      set_title: async () => undefined,
      recent_cases: async () => [],
      add_recent: async () => undefined,
      pick_case: async () => null,
      pick_folder: async () => window.__pickFolder,
      pick_file: async (_t, _i, f) => { window.__lastFilter = f; return window.__pickFile; },
      save_file: async () => null,
      copy_file: async () => true,
      reveal: async () => undefined,
      open_examiner: async () => undefined,
      open_processor: async () => undefined,
    },
  };
};

(async () => {
  const browser = await chromium.launch();
  const errors = [];
  for (const theme of ['light', 'dark']) {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    await ctx.addInitScript((t) => { try { localStorage.setItem('ca.theme', t); localStorage.setItem('ca.ui2.theme', t); } catch (e) {} }, theme);
    await ctx.addInitScript(BRIDGE);
    const page = await ctx.newPage();
    page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
    page.on('console', (m) => { if (m.type() === 'error' && !/404|400|Failed to load resource/.test(m.text())) errors.push(`console: ${m.text()}`); });
    await page.goto(`${BASE}/process/?case=${CASE_ID}&add=1`);
    await page.evaluate((t) => { document.documentElement.dataset.theme = t; }, theme);

    // empty state: three browse buttons incl. the mobile one
    const mobBtn = page.getByRole('button', { name: 'Browse for a mobile backup…' });
    ok(`[${theme}] empty state offers "Browse for a mobile backup…"`, await until(async () => (await mobBtn.count()) === 1));
    ok(`[${theme}] empty state still offers folder + disk image`, (await page.getByRole('button', { name: 'Browse for a folder…' }).count()) === 1
      && (await page.getByRole('button', { name: 'Browse for a disk image…' }).count()) === 1);
    const desc = await page.locator('.ui-empty, [class*=empty]').first().innerText().catch(() => '');
    ok(`[${theme}] empty-state text mentions mobile extractions`, /UFDR/.test(desc) && /iTunes/.test(desc) && /ADB/.test(desc), desc.slice(0, 120));
    await page.screenshot({ path: path.join(SHOTS, `empty-${theme}.png`) });

    // UFDR via the picker
    await page.evaluate((p) => { window.__pickFile = p; }, path.join(SRC, 'Kestrel_A51.ufdr'));
    await mobBtn.click();
    if (theme === 'dark') {   // the light pass processed the same UFDR: the duplicate check must catch it
      const again = page.getByRole('button', { name: 'Add anyway' });
      ok('[dark] same UFDR again -> duplicate dialog', await until(async () => (await again.count()) === 1));
      await page.screenshot({ path: path.join(SHOTS, `duplicate-${theme}.png`) });
      await again.click();
    }
    const det = page.locator('[data-testid=mobile-detail]');
    ok(`[${theme}] UFDR read: device model shown`, await until(async () => /SM-A515F/.test(await det.innerText())));
    const filt = await page.evaluate(() => window.__lastFilter);
    ok(`[${theme}] picker filter lists the supported mobile formats`, /\*\.ufdr/.test(filt) && /\*\.ofbx/.test(filt) && /\*\.ab/.test(filt) && /\*\.tar\.gz/.test(filt), filt);
    const dtext = await det.innerText();
    ok(`[${theme}] detail shows extraction type and tool`, /Logical, FileSystem/.test(dtext) && /Cellebrite/.test(dtext) && /Acquisition files/.test(dtext));
    ok(`[${theme}] add bar has "Add mobile extraction…"`, (await page.getByRole('button', { name: 'Add mobile extraction…' }).count()) === 1);

    if (theme === 'light') {
      // encrypted ADB backup typed as a path: detected by content, password checked
      const input = page.getByLabel('Evidence folder, disk image or mobile extraction path');
      await input.fill(path.join(SRC, 'pixel-encrypted.ab'));
      await page.getByRole('button', { name: 'Add', exact: true }).click();
      ok('typed .ab path becomes a mobile source with a password field', await until(async () => (await page.locator('#pp-mob-pw').count()) === 1));
      const row = page.locator('.ui-row', { hasText: 'pixel-encrypted.ab' });
      ok('row warns that the backup is encrypted', /Encrypted/.test(await row.innerText()));
      await page.locator('#pp-mob-pw').fill('wrong');
      await page.getByRole('button', { name: 'Check' }).click();
      ok('wrong password reported', await until(async () => /does not open/.test(await det.innerText())));
      await page.locator('#pp-mob-pw').fill('pw1');
      await page.getByRole('button', { name: 'Check' }).click();
      ok('right password accepted', await until(async () => /Password opens this extraction/.test(await det.innerText())));

      // iTunes backup folder via the folder picker
      await page.evaluate((p) => { window.__pickFolder = p; }, path.join(SRC, 'iPhone backup'));
      await page.getByRole('button', { name: 'Backup folder…' }).click();
      ok('iTunes backup folder read (iPhone 13)', await until(async () => /iPhone 13/.test(await det.innerText())));

      // unsupported vendor file: clear message and blocks the next step
      await input.fill(path.join(SRC, 'legacy.xry'));
      await page.getByRole('button', { name: 'Add', exact: true }).click();
      ok('XRY file gets the not-supported message / export guidance', await until(async () => /not supported yet|cannot be read|Export/i.test(await det.innerText())));
      ok('Next is disabled while an unsupported source is listed', await page.getByRole('button', { name: /^Next:/ }).isDisabled());
      await page.screenshot({ path: path.join(SHOTS, `sources-unsupported-${theme}.png`) });
      await page.getByRole('button', { name: 'Remove source' }).click();
      ok('four rows -> three after removing the XRY file', await until(async () => (await page.locator('.pp-srclist .ui-row').count()) === 3));
    }
    await page.locator('.pp-srclist .ui-row').first().click();
    await sleep(300);
    await page.screenshot({ path: path.join(SHOTS, `sources-${theme}.png`) });

    // options step: the mobile app decoders card is shown first
    await page.getByRole('button', { name: /^Next:/ }).click();
    ok(`[${theme}] options: mobile app decoders shown prominently`, await until(async () => (await page.locator('[data-testid=mobile-options]').count()) === 1));
    await page.screenshot({ path: path.join(SHOTS, `options-${theme}.png`) });
    await page.getByRole('button', { name: /^Next:/ }).click();
    const review = page.locator('.pp-rows .ui-row');
    ok(`[${theme}] review lists mobile sources`, await until(async () => /Mobile extraction/i.test(await review.first().innerText())));
    await page.screenshot({ path: path.join(SHOTS, `review-${theme}.png`) });

    if (theme === 'light') {
      await page.getByRole('button', { name: /^Start processing/ }).click();
      const done = await until(async () => {
        const s = await (await page.request.get(`${BASE}/api/cases/${CASE_ID}/process/status`)).json();
        return s.evidence.length === 3 && s.evidence.every((e) => e.status === 'done');
      }, 240000);
      ok('three mobile sources processed', done);
      const s = await (await page.request.get(`${BASE}/api/cases/${CASE_ID}/process/status`)).json();
      ok('kinds: two single-file + one backup folder', s.evidence.filter((e) => e.kind === 'file').length === 2 && s.evidence.filter((e) => e.kind === 'folder').length === 1,
        JSON.stringify(s.evidence.map((e) => e.kind)));
      const ab = s.evidence.find((e) => /pixel-encrypted/.test(e.source_root));
      const src = await (await page.request.get(`${BASE}/api/cases/${CASE_ID}/evidence/${ab.id}/source`)).json();
      ok('acquisition hashes recorded for the ADB backup', /^[0-9a-f]{64}$/.test(src.files[0].sha256 || '') && /^[0-9a-f]{32}$/.test(src.files[0].md5 || ''));
      const items = await (await page.request.get(`${BASE}/api/cases/${CASE_ID}/process/issues?evidence_id=${ab.id}`)).json().catch(() => ({ items: [] }));
      ok('the password typed in the wizard decrypted the ADB backup', !(items.items || []).some((i) => i.status === 'encrypted'));
      await page.goto(`${BASE}/process/?case=${CASE_ID}&tab=evidence`);
      await page.locator('.ui-row', { hasText: 'pixel-encrypted' }).first().click();
      const info = page.locator('[data-testid=mobile-evidence-info]');
      ok('evidence tab shows acquisition hashes', await until(async () => (await info.innerText()).includes(src.files[0].sha256)));
      await info.scrollIntoViewIfNeeded();
      await page.screenshot({ path: path.join(SHOTS, `evidence-hashes-${theme}.png`) });
    }
    await ctx.close();
  }
  await browser.close();
  ok('no page errors', errors.length === 0, errors.slice(0, 3).join(' | '));
  const fail = results.filter((r) => r[0] === 'FAIL').length;
  console.log(`\n${results.length - fail}/${results.length} passed`);
  process.exit(fail ? 1 : 0);
})();
