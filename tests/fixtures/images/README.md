# Disk-image test fixtures (analyser.image)

All files are opened **read-only** by the tests (gzip files are expanded into a pytest temp dir; `synth_mbr.E01`
is opened in place and its mtime + sha256 are asserted unchanged). Total size ≈ 3 MB.

## dfVFS test data (`dfvfs/*.gz`)

Source: https://github.com/log2timeline/dfvfs/tree/4699b0cb7b5804e4176530b88b66af2e12b5f07f/test_data
(commit `4699b0cb7b5804e4176530b88b66af2e12b5f07f`), licence **Apache-2.0** (copy: `dfvfs/LICENSE-dfvfs.txt`),
Copyright the dfVFS authors. Stored gzip-compressed (`gzip -9 -n`); sha256 below is of the **uncompressed** file.

| File | sha256 (uncompressed) | Used for |
|---|---|---|
| ext2.E01 | ab9ea9a4951b74c37025ba40a978e85b1e4a0d94438080afb636144170d3f35b | EWF single segment, header values, stored MD5 |
| ext2.split.E01 | d14f130c462b0ab8efb6bb44bbfe5680e00ffaa90538cde84579d1eb0dcac00f | EWF multi-segment |
| ext2.split.E02 | b508375954ec1d1caeed8a6e5fc503f98493816ad6a3af89f5d220244c5f2864 | EWF multi-segment |
| ext2.vmdk | 578b5f75af790030113a92c4227c6e53dad53a17e65cb491781dc75b3cef31f8 | VMDK |
| ext2.vhd | 225f16a8d65ba442fbd9958606b60bb6001b33be024b90661baffd67f3210230 | VHD |
| ext2.vhdx | d729323aafb2a7473e39abe9382076014d99a0c16e8333b9decbd81d355b1087 | VHDX |
| ext2.qcow2 | 130bb8d85ee04deb9cffa1d731ee7348ddb045eaf3762f2141a5ddf9b7f4ecb8 | QCOW2 |
| ext2.splitraw.000 | 2a864677a8f3c56a57ef5f02ca456205e06a274c5ba1b803c8235601d7930ee2 | split raw |
| ext2.splitraw.001 | 5647f05ec18958947d32874eeb788fa396a05d0bab7c1b71f112ceb7e9b31eee | split raw |
| ext4.raw | d88dd5f6774526a94ad74e061c6a4245fef302e03c917277fb4043e30ed8b434 | ext4 |
| ntfs.raw | 28a2f08b20d39c09e5f6b88f568fa863866b45b2e04b66bcbea33177cff88714 | NTFS (whole disk), ADS `$Bad`/`$SDS` |
| fat12.raw | 60aacdf576dad24743d80a66a045bcdfbbd0ef4d368cece060bf087ee114da2f | FAT12, cross-check with libfsfat |
| gpt.raw | d5337855c2662f54bc81a8068081e71a74b6313814f29d4c52d7b16e623d9b8c | GPT, cross-check with libvsgpt |
| mbr.raw | 94e2ddff3cae988c24ccb04f5e8302d161b4195a1e6ff60084225c44fb6076ba | MBR + extended/logical |
| gpt_in_mbr.raw | d9081443b371175a419dda92860909e193c2ac69ae319e91dea47941eca17747 | nested partition table |
| hfsplus.raw | 03cfaa73e1bc61ee19d285252ae6919afc9990506ad1c2919249d1e11d289b08 | HFS+, resource fork |
| apfs.raw | e3e3adcbbf189403d892b013d6cba155f2e58e42ff5eb541ec681c37a91a3f29 | APFS (experimental) |
| luks1.raw | 62d74398519015912e3216766912a2a4d1afc7dc4f7378f676943aaf5e0828f1 | LUKS1, password `luksde-TEST` |
| vss.raw | e633f0be5fb9ee9a07d44ba5223b786012ce89e9f0024f93d743568e6d052f16 | NTFS + 2 VSS stores |
| bdetogo_reduced.raw | c8082f0262ff0b9ff01736fba29c799daa5bd749d7ed2bb2d5e8e2d1470fc482 | BitLocker To Go, password `bde-TEST` |
| lvm.raw | 565f564cd35e6ee304ea810631d52223e1ee3bb61d92ff1cd035c5a25f59e43e | LVM2 PV, VG `test_volume_group`, 2 LVs (ext); fetched from dfVFS `main` test_data on 2026-12-18 (same Apache-2.0 licence); used by tests/test_volume_systems.py, cross-check with libvslvm |

`bdetogo_reduced.raw` is **derived** from dfVFS `bdetogo.raw` (sha256
`ed7982a1f9263e4e54889fea1fa74112d12fea0a0aa7cd8f84fc6f03198ae71b`, 64 MiB, fully encrypted → 61 MB compressed) by
`dfvfs/make_bdetogo_reduced.py`: every byte libbde + libfsfat read while unlocking and reading all files is kept,
all other bytes are zeroed. Unlock, listing and file contents are identical to the original; the zeroed regions
(free space) decrypt to noise.

Passwords are documented in dfVFS `tests/vfs/bde_file_entry.py` (`bde-TEST`) and verified for LUKS
(`luksde-TEST`).

## Synthetic images (this repository; licence: same as the project)

Built by `build_synthetic.py` (Ubuntu 24.04, root, FUSE: mkfs.ntfs/ntfs-3g 2022.10.3, dosfstools 4.2 + mtools
4.0.43, exfatprogs + exfat-fuse 1.4.0, e2fsprogs/debugfs, util-linux sfdisk, ewf-tools 20140814).
Ground truth `synth_truth.json` is written by the build script from the data it put on disk — never from the
parser under test.

| File | sha256 | Content |
|---|---|---|
| synth_mbr.raw.gz | see `synth_truth.json` (`sha256` of uncompressed) | MBR: p1 NTFS (ADS, resident, sparse, deleted file, deleted folder + child, orphan with patched parent sequence), p2 ext4 (symlink, deleted inode), extended → p5 FAT16, p6 exFAT (Unicode name, deleted), p7 FAT12 (LFN, deleted LFN + deleted 8.3) |
| synth_gpt_fat32.raw.gz | see `synth_truth.json` | GPT, one FAT32 partition named "Synth data" with the same FAT content set |
| synth_mbr.E01 | (EWF of synth_mbr.raw) | ewfacquire, EnCase 6, best compression, MD5 + SHA1, case CASE-2023-001 / EV-01 / examiner "Test Examiner" |

All file times are 2023-05-06 07:08:09 UTC (FAT: 2-second resolution, recorded as local = UTC).
