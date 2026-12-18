# Third-party code and reference material

Sources whose logic or format knowledge was ported into the analyser (not runtime dependencies; those are listed in
docs/validation/third-party-components.md). Each section names the component, what was used, and the licence notice.

## iOS decoders (analyser/extract/parsers/mobile/ios) - iLEAPP and ccl_segb (MIT)

* **iLEAPP** (https://github.com/abrignoni/iLEAPP, MIT, Copyright (c) 2020 Alexis Brignoni). Used as a SCHEMA
  REFERENCE: table / column names, value meanings (call types, Biome protobuf field numbers, Notification.Usage usage
  types, Screen Time joins, applicationState keys, Wi-Fi plist keys) of the scripts callHistory.py, addressBook.py,
  whatsApp.py, knowledgeC.py, knowledgeCAppStreams.py, interactionCcontacts.py, biomeInfocus.py,
  biomeNotificationUsage.py, biomeAppWebUsage.py, biomeBacklight.py, routinedVisits.py, appleMapsTrips.py,
  iOSCacheLocations.py, photosMetadata.py, safariHistory.py, notes.py, screenTimeStore.py, applicationStateDB.py,
  DataUsage.py, accountData.py, appleWifiPlist.py. No code was copied; the decoders are independent implementations.
* **ccl_segb** (CCL Forensics, Alex Caithness; MIT; vendored in iLEAPP as scripts/ccl_segb). The SEGB v1 / v2
  container layout (header, record header, trailer, alignment, states) implemented in
  analyser/extract/parsers/mobile/ios/biome.py follows this reader's published format description.

Licence notice (both projects, MIT):

    Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
    documentation files (the "Software"), to deal in the Software without restriction, including without limitation
    the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
    to permit persons to whom the Software is furnished to do so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included in all copies or substantial portions
    of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
    THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
    AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
    CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
    IN THE SOFTWARE.

    iLEAPP: Copyright (c) 2020 Alexis Brignoni.  ccl_segb: Copyright 2023, CCL Forensics.

## Mobile extraction containers (analyser/ingest/logical/{clbx,ufd,itunes_backup,adb_backup,mobile_detect}.py)

Format references only; no code was copied or ported:

* **CLBX specification** (https://github.com/cellebrite-labs/clbx, README, format version 0.3.0, Copyright (C) 2021
  Cellebrite DI LTD): the public description of the container layout (filesystem/metadata/extra/version, the
  metadata.msgpack fields). Our reader is our own implementation, including the MessagePack decoder.
* **crush-forensics** (https://github.com/kalink0/crush-forensics, Apache-2.0, Marco Neumann): its documentation and
  reader of Cellebrite .ufd / .ufdx descriptors were read to learn the descriptor keys (`[Dumps]`, `Type=ZIPfolder`,
  `ZIPLogicalPath`, `[SHA256]`, `EvidenceCollection`).
* **iLEAPP** (MIT, see above): notes on CLBX time fields on real extractions (INT64 extremes, Latin-1 path keys).

## External reference data for validation (validation/reference/datasets, docs/validation/reference-datasets.md)

No third-party data or code is bundled. The definitions name public reference images that the user downloads
separately, and they quote the publishers' answer-key values (file names, sizes, hashes, offsets, keyword
locations) as facts used for testing:

* **DFTT - Digital Forensics Tool Testing images** (Brian Carrier; carving tests #11/#12 by Nick Mikus),
  https://dftt.sourceforge.net. Each page states that the image "is released under the GPL, so anyone can use it".
  The images are test data only. They are never redistributed with, embedded in or linked into Case Analyser, so the
  GPL does not apply to the application. Users download them from SourceForge.
* **NIST CFReDS / CFTT**, **DFRWS forensic challenges**, and **Joshua Hickman's public mobile images** (Digital
  Corpora): referenced only, with the answer key not transcribed yet. Their terms must be checked on the
  publishers' pages before use.
* Dataset definitions are read with **PyYAML** (MIT), which is already installed as a dependency of other packages.

## Android app decoders (analyser/extract/parsers/mobile/android)

* **ALEAPP** (https://github.com/abrignoni/ALEAPP, MIT License, Copyright (c) 2020 Alexis Brignoni): its artifact
  modules (WhatsApp.py, telegramAndroid.py, truecaller.py, phonepe.py, paytm.py, googlePay.py, gmailEmails.py,
  googleMapsGmm.py, googleMapsSearches.py, instagram.py, FacebookMessenger.py, accounts_ce/de.py, packageInfo.py,
  wifiConfigstore2.py, usagestats.py, notificationHistory.py, bluetoothConnections.py) and their bundled .proto
  descriptors were READ as schema references: table / column names, protobuf field numbers (Google Pay cards,
  Gmail zipped_message_proto, usage-stats IntervalStatsProto, NotificationHistoryProto), Telegram TL message
  constructor ids and the "text follows the row's date" anchor, PhonePe paise unit and Paytm type / status labels.
  No ALEAPP code is copied; the decoders are our own implementations. MIT notice: "Permission is hereby granted,
  free of charge, to any person obtaining a copy of this software ... The above copyright notice and this
  permission notice shall be included in all copies or substantial portions of the Software." (full text:
  https://github.com/abrignoni/ALEAPP/blob/main/LICENSE).
* **CCL Forensics ABX reader** (MIT, distributed inside ALEAPP's ilapfuncs.py, Alex Caithness): read to cross-check
  our own Android Binary XML reader (_abx.py), which follows AOSP BinaryXmlSerializer (Apache-2.0, format only).
* WhatsApp crypt12/14/15 backup format (header protobuf, AES-256-GCM, zlib, HKDF "backup encryption") is public
  community knowledge; no GPL code (e.g. wa-crypt-tools) was used or copied. AES-GCM via **cryptography**
  (Apache-2.0/BSD, already a dependency).

## Court workflow: digital signatures (analyser/features/signing*.py)
* **pyHanko** 0.38 (MIT) + **pyhanko-certvalidator** (MIT): PAdES PDF signing, detached CMS/CAdES signatures, RFC 3161
  time stamps, signature and chain validation. Runtime deps: asn1crypto (MIT), oscrypto (MIT), tzlocal (MIT),
  uritools (MIT), requests (Apache-2.0), aiohttp + aiohappyeyeballs/aiosignal/frozenlist/multidict/propcache/yarl
  (Apache-2.0 / PSF-2.0), attrs (MIT).
* **python-pkcs11** 0.10 (MIT): PKCS#11 bridge to DSC USB tokens (ePass2003, PROXKey, mToken ...). The vendor
  PKCS#11 DLLs are installed by the user with the token driver and are NOT shipped. **PyKCS11 (GPL) is not used.**
* No root / CA certificates are shipped: users import the CCA India root and CA certificates themselves.
* Tests only: **SoftHSM 2** (BSD-2-Clause) as a software token, when installed on the build machine.

## Offline AI assistant (analyser/extract/llm.py) - optional runtime components and model weights

Not shipped with the code; installed by the examiner on demand (pinned SHA-256), see docs/validation/assistant.md.

* **llama-cpp-python** 0.3.x (https://github.com/abetlen/llama-cpp-python, MIT, Copyright (c) 2023 Andrei Betlen),
  bundling **llama.cpp / ggml** (https://github.com/ggml-org/llama.cpp, MIT, Copyright (c) 2023-2024 The ggml authors).
  Python dependencies: diskcache (Apache-2.0), jinja2 (BSD-3-Clause), typing-extensions (PSF), numpy (BSD-3-Clause).
* **Qwen2.5 Instruct GGUF** 0.5B / 1.5B / 7B (https://huggingface.co/Qwen, Qwen team, Alibaba Cloud) - Apache-2.0
  (checked on each model card and LICENSE file, 2026-12). Qwen2.5-3B and -72B are under the Qwen RESEARCH licence
  (non-commercial) and are refused by the allow-list; Llama / Gemma community-licence models are refused.

## Face clustering (analyser/extract/face_embed.py) - optional model weights

Not shipped with the code; downloaded on demand (pinned SHA-256), see docs/validation/faces.md. Run with OpenCV
(opencv-python-headless, Apache-2.0).

* **YuNet** face detector 2023mar (https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet) -
  MIT, Copyright (c) 2020 Shiqi Yu.
* **SFace** face recognition 2021dec (https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface) -
  Apache-2.0; Y. Zhong, W. Deng et al., "SFace: Sigmoid-Constrained Hypersphere Loss for Robust Face Recognition",
  IEEE TIP 2021; ONNX conversion by Chengrui Wang. Training-dataset terms were not reviewed (legal review advised).
* InsightFace / ArcFace pretrained weights are NOT used (non-commercial licence) and are refused by name.

## File-system readers / templates (filesystems agent)
* No new runtime dependencies: the F2FS reader, the APFS built-in reader and the hex-template engine are original
  code written from public specifications (Linux `f2fs_fs.h` layout documentation, Apple "Apple File System
  Reference" 2020, Microsoft/FAT/ext4/SQLite/ZIP/PE format documentation).
* Test-time only (not linked, not shipped): **f2fs-tools** (`mkfs.f2fs`, `sload.f2fs`; GPL-2.0) build F2FS test
  images when installed; **dfvfs test data** `apfs_encrypted.dmg` (Apache-2.0, log2timeline/dfvfs) is downloaded by
  one test when the network allows (the existing `apfs.raw` fixture is from the same Apache-2.0 set).

## GPU acceleration (analyser/core/accel.py) - optional, nothing bundled

No new dependency. When the user's machine has an NVIDIA GPU, the already-used CTranslate2 (MIT) runs
speech-to-text / translation on CUDA, and ONNX picture models use the CUDA provider if the user installed
**onnxruntime-gpu** (MIT) instead of onnxruntime. The NVIDIA driver, CUDA runtime and cuDNN are NVIDIA proprietary
(NVIDIA EULA / cuDNN SLA) and are NOT shipped with Case Analyser; they come from the user's own driver /
CUDA installation. Without them everything runs on the CPU.
