# Container test fixtures (third-party, redistributable)

Used by `tests/test_containers_full.py`. Nothing here is case data; all files are
public test files of open-source projects.

| Folder / file | Source | Licence |
|---|---|---|
| `rar/*.rar`, `rar/*.r00`, `rar/*.r01` | [markokr/rarfile](https://github.com/markokr/rarfile) `test/files/` (commit d2f7df6) — RAR3 + RAR5: multi-volume (`.partN.rar`, old-style `.rar/.r00/.r01`), solid, file-encrypted (`*-psw.rar`) and header-encrypted (`*-hpsw.rar`). Password for the encrypted ones: `password`. | ISC (`rar/LICENSE-rarfile.txt`) |
| `pst/dist-list.pst`, `pst/passworded.pst` | [rjohnsondev/java-libpst](https://github.com/rjohnsondev/java-libpst) `src/test/resources/` (commit f158a64) — ANSI-era PST with contacts, a distribution list and a recurring appointment; `passworded.pst` carries a PST password (not encryption). | Apache-2.0 / LGPL-3.0 dual (`pst/LICENSE-java-libpst-APACHE-2.0.txt`) |
| `pst/example-2013.ost.xz` | java-libpst `src/test/resources/example-2013.ost` (Outlook 2013 OST, 4 KiB pages), xz-compressed. | Apache-2.0 / LGPL-3.0 dual |
| `pst/pstextractortest.ost.xz` | [epfromer/pst-extractor](https://github.com/epfromer/pst-extractor) `src/__tests__/testdata/pstextractortest@outlook.com.ost` (commit 7d08ef9), xz-compressed. Outlook.com OST: mail with jpg/pdf/txt attachments, calendar, holidays. | MIT (stated in the project's `package.json` and README: "MIT © epfromer") |

The `.xz` files are decompressed by the tests (and are themselves a nesting test:
`.ost.xz` -> `.ost` -> messages -> attachments).

Not included: the 14 MB Enron PST from pst-extractor (derived from the EDRM Enron
data set, CC BY 3.0) — too large for the repository.
