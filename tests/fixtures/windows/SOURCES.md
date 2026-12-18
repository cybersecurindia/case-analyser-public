# Windows artifact test fixtures — sources and licences

| File | Source | Licence |
|---|---|---|
| SAM.xz (regf/SAM), NTUSER.DAT.xz (regf/NTUSER.DAT), Amcache.hve.xz (winreg/win10-Amcache.hve), System.evtx.xz (evtx/System.evtx), SRUDB.dat.xz (SRUDB.dat), NOTEPAD.EXE-D8414F97.pf, CMD.EXE-087B4001.pf (winprefetch/), example.lnk, NeroInfoTool.lnk, 1b4dd67f29cb1962.automaticDestinations-ms, 5afe4de1b92fc382.customDestinations-ms, $I103S5F.jpg, $II3DF3L.zip, INFO2 (recycler/), $J (UsnJrnl.raw) | plaso `test_data/` — https://github.com/log2timeline/plaso commit 34d63daad1beee52006f93de75ff17934700e3af | Apache-2.0 |
| Security.evtx.xz (tests/data/security.evtx) | python-evtx — https://github.com/williballenthin/python-evtx commit 27b747aa298e78edfa94f16bfa3045b371242cc6 (sample contributed by Carlos Dias, per tests/data/readme.md) | Apache-2.0 |
| SYSTEM, SOFTWARE, UsrClass.dat, Ravi's NTUSER.DAT | synthetic, built at test time by `hivebuild.py` (this repo) | project licence |

`.xz` files are decompressed in memory by tests/test_windows_artifacts.py. Files are unmodified copies.
