"""OS artifacts end to end: a synthetic logical export with Windows, Linux and macOS artifacts is ingested with the
CLI; the Windows feature (ShimCache in execution, EMDMgmt / setupapi in USB, new families, local-time conversion)
and the os-artifacts feature (summary, /etc/timezone conversion of package logs) are checked through the API."""
from __future__ import annotations

import gzip
import pathlib
import subprocess
import sys

import pytest

from tests.test_os_artifacts_linux import JOURNAL_ENTRIES, build_journal
from tests.test_os_artifacts_macos import fsevents_page
from tests.test_os_artifacts_windows import SETUPAPI, TASK_XML, hb, shim_win10, software_hive_tasks

USB_SERIAL = "4C530001231109115142"


def system_hive() -> bytes:
    K = hb.K
    tz = K("TimeZoneInformation", [hb.dword("Bias", -330), hb.dword("ActiveTimeBias", -330),
                                   hb.dword("StandardBias", 0), hb.dword("DaylightBias", 0),
                                   hb.sz("TimeZoneKeyName", "India Standard Time"),
                                   hb.binary("StandardStart", b"\0" * 16), hb.binary("DaylightStart", b"\0" * 16)])
    shim = shim_win10([("C:\\Users\\Public\\upd.exe", "2024-03-04 12:00:00", 1)])
    inst = K(USB_SERIAL + "&0", [hb.sz("FriendlyName", "SanDisk Cruzer Blade USB Device")])
    cs = K("ControlSet001", subkeys=[
        K("Control", subkeys=[K("ComputerName", subkeys=[K("ComputerName", [hb.sz("ComputerName", "HOST1")])]), tz,
                              K("Session Manager", subkeys=[K("AppCompatCache", [hb.binary("AppCompatCache", shim)])])]),
        K("Enum", subkeys=[K("USBSTOR", subkeys=[K("Disk&Ven_SanDisk&Prod_Cruzer_Blade&Rev_1.00", subkeys=[inst])])])])
    return hb.build(K("ROOT", subkeys=[K("Select", [hb.dword("Current", 1)]), cs]), "emRoot\\System32\\Config\\SYSTEM")


def build_folder(dest: pathlib.Path) -> pathlib.Path:
    files = {
        "win/Windows/System32/config/SYSTEM": system_hive(),
        "win/Windows/System32/config/SOFTWARE": software_hive_tasks(),
        "win/Windows/INF/setupapi.dev.log": SETUPAPI.encode(),
        "win/Windows/System32/Tasks/Updater": b"\xff\xfe" + TASK_XML.encode("utf-16-le"),
        "linux/etc/timezone": b"Asia/Kolkata\n",
        "linux/var/log/apt/history.log": b"Start-Date: 2024-03-05  15:30:00\nCommandline: apt install nmap\n"
                                         b"Install: nmap:amd64 (7.94)\nEnd-Date: 2024-03-05  15:30:09\n",
        "linux/var/log/journal/m1/system.journal": build_journal(JOURNAL_ENTRIES),
        "linux/home/ravi/.bash_history": b"ls\nid\n",
        "mac/.fseventsd/0000000000001003": gzip.compress(fsevents_page(2, [("Users/mac/x.txt", 4099, 0x01008000, 7)])),
    }
    for rel, b in files.items():
        p = dest / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b)
    return dest


@pytest.fixture(scope="module")
def os_case(tmp_path_factory):
    root = pathlib.Path(__file__).resolve().parents[1]
    src = build_folder(tmp_path_factory.mktemp("ossrc"))
    ws = tmp_path_factory.mktemp("os_ws")

    def cli(*args):
        r = subprocess.run([sys.executable, "-m", "analyser", *args], cwd=root, capture_output=True, text=True,
                           timeout=900)
        assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-3000:]
        return r.stdout
    cid = cli("create-case", "--workspace", str(ws), "--name", "OS artifacts").strip().splitlines()[-1]
    cli("ingest", "--workspace", str(ws), "--case", cid, "--path", str(src), "--custodian", "Test", "--no-ocr")
    return str(ws), cid


def test_os_artifacts_end_to_end(os_case):
    from fastapi.testclient import TestClient
    from analyser.api.app import create_app
    ws, cid = os_case
    with TestClient(create_app(ws)) as cl:
        ex = cl.get(f"/api/cases/{cid}/windows/execution", params={"source": "ShimCache"}).json()
        g = {x["key"]: x for x in ex["programs"]}["upd.exe"]
        assert g["first"] is None, "ShimCache file-modified times must not become 'seen' times"
        usb = cl.get(f"/api/cases/{cid}/windows/usb").json()["devices"]
        d = [x for x in usb if x["serial"] == USB_SERIAL][0]
        assert d["setupapi_first_install_local"] == "2024-03-01 09:14:59"   # earliest of the USB / USBSTOR sections
        s = cl.get(f"/api/cases/{cid}/windows/summary").json()["evidences"][0]
        assert s["families"]["persistence"] >= 3 and s["families"]["execution"] >= 1
        setup = cl.get(f"/api/cases/{cid}/windows/artifacts", params={"type": "win.setupapi"}).json()["rows"]
        assert {r["ts"] for r in setup} == {"2024-03-01T03:45:00Z", "2024-03-01T03:44:59Z"}   # IST -> UTC
        assert all("DERIVED" in r["data"]["time_conversion"] for r in setup)
        task = [r for r in cl.get(f"/api/cases/{cid}/windows/artifacts", params={"type": "win.task"}).json()["rows"]
                if r["data"].get("kind") == "task_xml"][0]
        assert task["ts"] == "2024-03-02T04:45:00Z"
        o = cl.get(f"/api/cases/{cid}/os-artifacts/summary").json()
        types = {t for e in o["evidences"] for t in e["types"]}
        assert {"os.logon", "os.event", "shell.command", "program.install", "fs.event", "win.shimcache"} <= types
        assert any(e["timezone"] == "Asia/Kolkata" for e in o["evidences"])
        pk = [e["types"]["program.install"] for e in o["evidences"] if "program.install" in e["types"]][0]
        assert pk == {"count": 1, "without_time": 0}, "apt local time converted with /etc/timezone"
