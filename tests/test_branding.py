"""Arcanix MIRA branding: generated artwork, launch splash (fail-safe), installer/updater shortcut migration."""
from __future__ import annotations

import os
import re
import threading

from PIL import Image

from analyser.desktop import splash

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BR = os.path.join(ROOT, "packaging", "branding")


def read(*p: str) -> str:
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


# ------------------------------------------------------------------ artwork
def test_branding_assets_present_and_sized():
    for kind in ("process", "examine"):
        ico = Image.open(os.path.join(BR, f"mira-{kind}.ico"))
        assert {16, 24, 32, 48, 64, 128, 256} <= {s[0] for s in ico.info["sizes"]}
        assert Image.open(os.path.join(BR, f"mira-{kind}.png")).size == (512, 512)
        assert Image.open(os.path.join(BR, f"splash-{kind}.png")).size == (600, 440)
        assert Image.open(os.path.join(BR, f"splash-{kind}@2x.png")).size == (1200, 880)
        assert read("packaging", "branding", f"tile-{kind}.svg").startswith("<svg")
    assert os.path.isfile(os.path.join(BR, "mira-setup.ico"))
    assert read("packaging", "branding", "arcanix-mira-mark.svg").startswith("<svg")
    for legacy in ("processor.ico", "examiner.ico", "setup.ico"):     # existing shortcuts point here
        assert os.path.isfile(os.path.join(ROOT, "packaging", "icons", legacy))
    for f in os.listdir(BR):
        assert os.path.getsize(os.path.join(BR, f)) < 200 * 1024, f


def test_splash_png_has_no_magenta():
    """The PyInstaller splash on Windows treats #FF00FF as transparent."""
    for kind in ("process", "examine"):
        im = Image.open(os.path.join(BR, f"splash-{kind}.png")).convert("RGB")
        assert (255, 0, 255) not in {c for _, c in im.getcolors(1 << 20)}


# ------------------------------------------------------------------ splash
def test_splash_html_self_contained():
    page = splash.html_page("examiner", "1.2.3", status="Opening case\u2026")
    assert "data:image/png;base64," in page               # artwork inlined (no file/network access)
    assert "Version 1.2.3" in page and "Opening case\u2026" in page
    assert "window.setStatus" in page and "#F5B83D" in page
    assert "<script>" in page and "http" not in page.split("<script>")[1]


def test_splash_html_fallback_without_artwork(monkeypatch):
    monkeypatch.setattr(splash, "image_path", lambda kind, hidpi=True: None)
    page = splash.html_page("processor")
    assert "data:image" not in page and "MIRA" in page and "Process" in page


class _Events:
    def __init__(self):
        self.shown, self.loaded = _Hook(), _Hook()


class _Hook:
    def __init__(self):
        self.fns = []

    def __iadd__(self, fn):
        self.fns.append(fn)
        return self


class _Win:
    def __init__(self):
        self.events = _Events()
        self.destroyed = 0
        self.js = []

    def destroy(self):
        self.destroyed += 1

    def evaluate_js(self, js):
        self.js.append(js)


class _Webview:
    def __init__(self, fail=False):
        self.fail = fail
        self.kw = None
        self.win = _Win()

    def create_window(self, title, **kw):
        if self.fail:
            raise RuntimeError("no GUI")
        self.kw = dict(kw, title=title)
        return self.win


def test_splash_window_lifecycle(monkeypatch):
    monkeypatch.delenv("CA_NO_SPLASH", raising=False)
    wv = _Webview()
    s = splash.Splash("processor")
    assert s.create(wv, "1.0.0") is True
    assert wv.kw["frameless"] and wv.kw["on_top"] and (wv.kw["width"], wv.kw["height"]) == (600, 440)
    assert wv.kw["title"] == "Arcanix MIRA Process"
    s.status("Starting the local engine\u2026")
    assert "setStatus" in wv.win.js[-1]
    s.close()
    s.close()                                  # idempotent
    assert wv.win.destroyed == 1 and not s.active
    s.status("ignored after close")            # no error, no call
    assert len(wv.win.js) == 1


def test_splash_fail_safe_and_opt_out(monkeypatch):
    monkeypatch.delenv("CA_NO_SPLASH", raising=False)
    s = splash.Splash("examiner")
    assert s.create(_Webview(fail=True)) is False
    s.status("x")
    s.close()                                  # everything is a no-op
    monkeypatch.setenv("CA_NO_SPLASH", "1")
    wv = _Webview()
    assert splash.Splash("examiner").create(wv) is False and wv.kw is None


def test_splash_timeout_never_closes_the_only_window(monkeypatch):
    """Closing the last pywebview window ends the GUI loop: the safety timeout waits for the main window."""
    monkeypatch.delenv("CA_NO_SPLASH", raising=False)
    monkeypatch.setattr(splash, "MAX_SECONDS", 3600)
    wv = _Webview()
    s = splash.Splash("processor")
    s.create(wv)
    s._timer.cancel()
    s._timeout()                               # main window not created yet -> re-armed, splash stays
    assert wv.win.destroyed == 0 and s.active
    s._timer.cancel()
    s.main_created()
    s._timeout()
    assert wv.win.destroyed == 1
    assert not any(t.name.startswith("Timer") and t.is_alive() and t is s._timer for t in threading.enumerate())


def test_pyi_helpers_are_noops_from_source():
    splash.pyi_status("x")
    splash.pyi_close()


def test_shell_uses_splash_and_closes_it_on_load():
    src = read("analyser", "desktop", "shell.py")
    assert "self.splash.create(webview, version())" in src
    assert "self.splash.close()" in src.split("def _on_loaded")[1].split("def ")[0]
    assert "self.splash.main_created()" in src


# ------------------------------------------------------------------ packaging
def test_spec_splash_icons_version_and_no_elevation():
    spec = read("packaging", "case_analyser.spec")
    assert "uac_admin=False" in spec and "uac_admin=True" not in spec
    assert 'make_splash("process")' in spec and 'make_splash("examine")' in spec
    assert '"mira-process.ico"' in spec and '"mira-examine.ico"' in spec
    assert 'COMPANY = "Arcanix"' in spec and 'PRODUCT = "Arcanix MIRA"' in spec
    assert '"CaseProcessor"' in spec and '"CaseExaminer"' in spec          # exe names unchanged (shortcuts, verbs)


def test_inno_setup_keeps_appid_and_folder():
    iss = read("packaging", "installer.iss")
    assert "AppId={{6B0E5C1A-3F5E-4C55-9A57-2C3F7A0D9E41}" in iss
    assert '#define InstallFolder "Case Analyser"' in iss and "DefaultDirName={autopf}\\{#InstallFolder}" in iss
    assert '#define AppName "Arcanix MIRA"' in iss and "AppPublisher={#AppPublisherName}" in iss
    assert 'Name: "{autoprograms}\\Case Analyser"' in iss and "UsePreviousGroup=no" in iss


def test_go_installer_resources():
    t = read("installer", "winres.template.json")
    assert '"CompanyName": "Arcanix"' in t and "packaging/branding/@ICON@" in t and '"as invoker"' in t


# ------------------------------------------------------------------ Windows scripts
def test_scripts_are_ascii():
    """Windows PowerShell 5.1 reads BOM-less scripts as ANSI: keep them ASCII."""
    for f in ("install.ps1", "update.ps1", "uninstall.ps1"):
        read("windows", f).encode("ascii")


def test_update_migrates_shortcuts_every_run():
    s = read("windows", "update.ps1")
    block = s.split("# >>> shortcut-migration")[1].split("# <<< shortcut-migration")[0]
    for old, new in (("Case Processor", "Arcanix MIRA Process"), ("Case Examiner", "Arcanix MIRA Examine"),
                     ("Update Case Analyser now", "Update Arcanix MIRA now")):
        assert f"'{old}'" in block and f"'{new}'" in block
    # the new shortcut is saved before the old one is removed, and only shortcuts of THIS installation move
    assert block.index("$n.Save()") < block.index("Remove-Item -LiteralPath $old")
    assert "IndexOf($dir + '\\'" in block
    # called before any early exit ("Already up to date"), so the run after the update does the work
    main = s.split("# <<< shortcut-migration")[1]
    assert main.index("Update-LegacyShortcuts $Dir") < main.index("Already up to date")
    assert "'Case Analyser Auto-Update'" not in block      # the scheduled task keeps its name


def test_install_and_uninstall_shortcut_names():
    ins = read("windows", "install.ps1")
    assert "'Arcanix MIRA Process.lnk'" in ins and "'Arcanix MIRA Examine.lnk'" in ins
    assert "Start Menu\\Programs\\Arcanix MIRA'" in ins and "packaging\\branding" in ins
    # installer/embedded/ is generated by installer/build.sh and git-ignored: only compare when it exists
    if os.path.exists(os.path.join(ROOT, "installer", "embedded", "install.ps1")):
        assert ins == read("installer", "embedded", "install.ps1")
    un = read("windows", "uninstall.ps1")
    for n in ("'Arcanix MIRA Process.lnk'", "'Case Processor.lnk'", "'Arcanix MIRA', 'Case Analyser'"):
        assert n in un


def test_no_old_product_names_in_ui_sources():
    hits = []
    for base in ("web/src", "analyser/desktop"):
        for dp, _, fs in os.walk(os.path.join(ROOT, base)):
            for f in fs:
                if f.endswith((".ts", ".tsx", ".css", ".py", ".html")):
                    txt = open(os.path.join(dp, f), encoding="utf-8").read()
                    hits += [f"{f}: {m}" for m in re.findall(r"Case (?:Processor|Examiner|Analyser)", txt)]
    assert not hits, hits
