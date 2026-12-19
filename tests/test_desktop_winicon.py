"""Windows taskbar identity (analyser/desktop/winicon.py): AppUserModelID + window icon. The Win32 calls are faked;
off Windows everything must be a no-op."""
from __future__ import annotations

import ctypes
import os
import re
from pathlib import Path

import pytest

from analyser.desktop import common, winicon

ROOT = Path(__file__).resolve().parents[1]


class _Fn:
    def __init__(self, ret=0):
        self.calls, self.ret, self.argtypes, self.restype = [], ret, None, None

    def __call__(self, *a):
        self.calls.append(a)
        return self.ret


class _Events:
    def __init__(self):
        self.shown = _Hook()


class _Hook(list):
    def __iadd__(self, f):
        self.append(f)
        return self


class _Handle:
    def ToInt64(self):
        return 0x1234


class _Win:
    def __init__(self):
        self.events = _Events()
        self.native = type("N", (), {"Handle": _Handle()})()


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr(winicon, "_is_windows", lambda: True)
    monkeypatch.setattr(winicon, "_ICONS", {})


def test_app_ids():
    assert winicon.APP_IDS == {"processor": "Arcanix.MIRA.Process", "examiner": "Arcanix.MIRA.Examine"}


def test_noop_off_windows(tmp_path):
    if os.name == "nt":
        pytest.skip("Linux/macOS behaviour")
    ico = tmp_path / "a.ico"
    ico.write_bytes(b"\0")
    assert winicon.set_app_id("processor") is False
    assert winicon.set_window_icon(_Win(), str(ico)) is False
    w = _Win()
    winicon.attach_icon(w, str(ico))
    assert list(w.events.shown) == []


def test_set_app_id_calls_shell32(monkeypatch, windows):
    fn = _Fn(0)
    shell32 = type("S", (), {"SetCurrentProcessExplicitAppUserModelID": fn})()
    monkeypatch.setattr(ctypes, "windll", type("W", (), {"shell32": shell32})(), raising=False)
    assert winicon.set_app_id("examiner") is True
    assert winicon.set_app_id("processor") is True
    assert [c[0] for c in fn.calls] == ["Arcanix.MIRA.Examine", "Arcanix.MIRA.Process"]
    assert winicon.set_app_id("nope") is False


def test_set_app_id_never_raises(monkeypatch, windows):
    monkeypatch.setattr(ctypes, "windll", None, raising=False)
    assert winicon.set_app_id("processor") is False


def test_window_icon_small_and_big(monkeypatch, windows, tmp_path):
    ico = tmp_path / "mira.ico"
    ico.write_bytes(b"\0")
    u = type("U", (), {})()
    u.LoadImageW = _Fn(777)
    u.GetSystemMetrics = _Fn(16)
    u.SendMessageTimeoutW = _Fn(1)
    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **k: u, raising=False)
    w = _Win()
    assert winicon.set_window_icon(w, str(ico)) is True
    sent = [(c[0], c[1], c[2], c[3]) for c in u.SendMessageTimeoutW.calls]
    assert sent == [(0x1234, winicon.WM_SETICON, winicon.ICON_SMALL, 777),
                    (0x1234, winicon.WM_SETICON, winicon.ICON_BIG, 777)]
    assert all(c[1] == str(ico) and c[5] == winicon.LR_LOADFROMFILE for c in u.LoadImageW.calls)
    # attach_icon: deferred to the window's "shown" event (zero-argument handler)
    w2 = _Win()
    winicon.attach_icon(w2, str(ico))
    assert len(w2.events.shown) == 1
    w2.events.shown[0]()
    assert len(u.SendMessageTimeoutW.calls) == 4


def test_window_icon_fail_safe(monkeypatch, windows, tmp_path):
    ico = tmp_path / "mira.ico"
    ico.write_bytes(b"\0")

    def boom(*a, **k):
        raise OSError("no user32")
    monkeypatch.setattr(ctypes, "WinDLL", boom, raising=False)
    assert winicon.set_window_icon(_Win(), str(ico)) is False
    assert winicon.set_window_icon(_Win(), str(tmp_path / "missing.ico")) is False
    assert winicon.set_window_icon(object(), str(ico)) is False       # no native handle


@pytest.mark.parametrize("kind", ["processor", "examiner"])
def test_icon_files_exist(kind):
    p = common.icon_path(kind)
    assert p and p.endswith(f"{common.APPS[kind]['icon']}.ico") and os.path.isfile(p)


def test_shell_main_sets_app_id_first(monkeypatch):
    from analyser.desktop import shell
    seen = []
    monkeypatch.setattr(winicon, "set_app_id", lambda kind: seen.append(kind))

    class Boom(Exception):
        pass

    def fake_shell(kind):
        assert seen == [kind], "AppUserModelID must be set before the shell (and any window) starts"
        raise Boom
    monkeypatch.setattr(shell, "Shell", fake_shell)
    with pytest.raises(Boom):
        shell.main("examiner", [])


def test_shortcut_scripts_use_same_ids():
    inst = (ROOT / "windows" / "install.ps1").read_text(encoding="utf-8")
    upd = (ROOT / "windows" / "update.ps1").read_text(encoding="utf-8")
    pat = re.compile(r"# >>> shortcut-appid.*?# <<< shortcut-appid", re.S)
    a, b = pat.search(inst), pat.search(upd)
    assert a and b and a.group(0) == b.group(0), "copy the shortcut-appid block from install.ps1 into update.ps1"
    assert "9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3" in a.group(0)          # PKEY_AppUserModel_ID
    for app_id in winicon.APP_IDS.values():
        assert f"'{app_id}'" in inst and f"'{app_id}'" in upd
    assert "Set-LinkAppId $lnk" in upd.split("# >>> shortcut-migration", 1)[1]
