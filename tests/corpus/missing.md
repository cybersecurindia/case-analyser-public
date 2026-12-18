No permissively licensed real sample was reachable (only github.com / raw.githubusercontent.com / codeload are
allowed from the build environment), and a faithful synthetic file cannot be produced without the vendor software:

| Format | Why missing | How to close the gap |
|---|---|---|
| PST (ANSI, Outlook 97-2002) | Upstream suites only ship Unicode PSTs; no writer library | Add an ANSI PST exported from old Outlook (fictional content) |
| DBX (Outlook Express 5/6) | No licensed sample found; no writer | Export a fictional OE folder on a Windows XP VM |
| NSF (Lotus Notes / HCL Domino) | Proprietary; no open writer or licensed sample | Notes client export of a test mailbox |
| EDB (Exchange mailbox database) | Proprietary ESE + Exchange schema; samples are large and unlicensed | Exchange lab export (multi-GB; keep outside the repo) |
| OXPS (OpenXPS, ECMA-388) | No sample in the suites used | Print-to-OXPS from Windows 8+ |
| ISCII-encoded text | Python has no ISCII codec to generate it; no sample | Generate with a dedicated converter |
| OOXML Strict DOCX / PPTX | Only a Strict XLSX was available | Save as "Strict Open XML" in Word / PowerPoint |
| Real OLM, Eudora TOC, Zimbra, Thunderbird .msf | Synthetic approximations only (see README) | Replace with real exports from the clients |
| Real OST | Derived from a Unicode PST (header magic patched) | Replace with a real offline store |
