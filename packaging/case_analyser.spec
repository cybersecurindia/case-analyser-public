# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec: Case Processor + Case Examiner, onedir, both executables sharing ONE folder.

    pyinstaller --noconfirm --clean --distpath build\\pyinstaller\\dist --workpath build\\pyinstaller\\work packaging\\case_analyser.spec

Output: <distpath>/CaseAnalyser/{CaseProcessor.exe, CaseExaminer.exe, _internal/}. build.bat then copies the
portable tools into CaseAnalyser/tools/ (Tesseract-OCR, 7-Zip, tessdata - found at run time by analyser/runtime.py).

One Analysis with both entry scripts; each EXE gets the shared run-time hooks plus only its own entry script.
Windows: windowed (no console), icons + version resources. Linux: same layout (used to validate the spec).
"""
import glob
import os
import sys

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules, copy_metadata

IS_WIN = sys.platform == "win32"
ROOT = os.path.abspath(os.path.join(SPECPATH, os.pardir))   # noqa: F821 - SPECPATH is provided by PyInstaller
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
VERSION = "0.0.0"
with open(os.path.join(ROOT, "analyser", "core", "version.py"), encoding="utf-8") as f:   # single source (docs/RELEASE.md)
    for line in f:
        if line.startswith("__version__"):
            VERSION = line.split("=", 1)[1].strip().strip('"').strip("'")
            break
ICONS = os.path.join(SPECPATH, "icons")   # noqa: F821

# ------------------------------------------------------------------ data files
datas = [
    (os.path.join(ICONS, "processor.ico"), "icons"),
    (os.path.join(ICONS, "examiner.ico"), "icons"),
]
static = os.path.join(ROOT, "analyser", "api", "static")
if os.path.isdir(static) and os.listdir(static):
    datas.append((static, os.path.join("analyser", "api", "static")))
else:
    print("WARNING: analyser/api/static is empty - the UI is not built (npm run build in web/)")
for f in glob.glob(os.path.join(ROOT, "analyser", "core", "schema*.sql")):
    datas.append((f, os.path.join("analyser", "core")))
# feature data: offline gazetteer + licences, report fonts
for f in glob.glob(os.path.join(ROOT, "analyser", "data", "*.csv")) + glob.glob(os.path.join(ROOT, "analyser", "data", "*.txt")):
    datas.append((f, os.path.join("analyser", "data")))
_gz = os.path.join(ROOT, "analyser", "data", "gazetteers")
if os.path.isdir(_gz):
    datas.append((_gz, os.path.join("analyser", "data", "gazetteers")))
_hx = os.path.join(ROOT, "analyser", "data", "hex_templates")   # hex-viewer structure templates (JSON)
if os.path.isdir(_hx):
    datas.append((_hx, os.path.join("analyser", "data", "hex_templates")))
_tpl = os.path.join(ROOT, "analyser", "data", "templates")   # case templates by crime type (JSON)
if os.path.isdir(_tpl):
    datas.append((_tpl, os.path.join("analyser", "data", "templates")))
_bm = os.path.join(ROOT, "analyser", "data", "basemap")   # offline map layers (Natural Earth, public domain)
if os.path.isdir(_bm):
    datas.append((_bm, os.path.join("analyser", "data", "basemap")))
_fonts = os.path.join(ROOT, "analyser", "features", "report_render", "fonts")
if os.path.isdir(_fonts):
    datas.append((_fonts, os.path.join("analyser", "features", "report_render", "fonts")))
for f in glob.glob(os.path.join(ROOT, "demo", "*.txt")) + glob.glob(os.path.join(ROOT, "demo", "*.md")):
    datas.append((f, "demo"))
# build identifiers (WRITE_BUILD_INFO=1 installer/build.sh) - read by analyser/core/version.py
_bi = os.path.join(ROOT, "analyser", "core", "_build_info.json")
if os.path.isfile(_bi):
    datas.append((_bi, os.path.join("analyser", "core")))
else:
    print("NOTE: analyser/core/_build_info.json missing - the frozen build will report its commit as unknown")
# court readiness (analyser/features/court.py): validation suite + data, its documents, the format corpus it
# re-runs (tests/corpus, ~16 MB) and the coverage runner it uses. Paths are relative to the bundle root, which is
# where court.py / validation/engine.py look for them.
for src, dst in (("validation", "validation"), (os.path.join("docs", "validation"), os.path.join("docs", "validation")),
                 (os.path.join("tests", "corpus"), os.path.join("tests", "corpus"))):
    if os.path.isdir(os.path.join(ROOT, src)):
        datas.append((os.path.join(ROOT, src), dst))
for f in (os.path.join("tools", "validate.py"), os.path.join("tools", "coverage_report.py"),
          os.path.join("docs", "RELEASE.md"), os.path.join("docs", "formats_coverage.json"), "requirements.txt",
          "requirements-optional.txt", "requirements-dev.txt", os.path.join("windows", "versions.json")):
    if os.path.isfile(os.path.join(ROOT, f)):
        datas.append((os.path.join(ROOT, f), os.path.dirname(f) or "."))

binaries = []
hiddenimports = [
    # engine modules imported lazily / by name
    "analyser.ingest.worker", "analyser.ingest.pst", "analyser.ingest.containers", "analyser.ingest.archivetools",
    "analyser.extract.parsers", "demo.make_demo_data", "demo.builders", "demo.story", "demo.verify_demo_data",
    # validation suite (validation/engine.py, loaded by file path): stdlib/3rd-party modules it imports lazily
    "importlib.metadata", "pypdf", "openpyxl", "docx", "fastapi.testclient", "httpx",
    # web server
    "uvicorn.logging", "uvicorn.loops.auto", "uvicorn.loops.asyncio", "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl", "uvicorn.protocols.websockets.auto", "uvicorn.lifespan.on",
    "uvicorn.lifespan.off", "python_multipart", "multipart",
    # digital signatures (analyser/features/signing_core.py, imported lazily)
    "pyhanko", "pyhanko.sign", "pyhanko.sign.pkcs11", "pyhanko.sign.validation", "pyhanko_certvalidator",
    "pkcs11", "asn1crypto",
    # optional format support
    "pypff", "rarfile", "pyevtx", "pyscca", "xlrd", "ahocorasick", "zstandard", "backports.zstd",
    # document formats (analyser/extract/formats): Access, dBASE, charset detection
    "access_parser", "construct", "tabulate", "dbfread", "charset_normalizer",
    # disk images (analyser/image): libyal extension modules, some imported by name
    "pyewf", "pyvmdk", "pyvhdi", "pyqcow", "pyvshadow", "pybde", "pyluksde", "pyfsntfs", "pyfsext", "pyfshfs",
    "pyfsapfs", "pyvsgpt", "pyfsfat",
]
hiddenimports += collect_submodules("analyser")
hiddenimports += collect_submodules("demo")

# packages with data files / lazily imported submodules
for pkg in ("pypdfium2", "pypdfium2_raw", "fpdf", "py7zr", "msoffcrypto",
            "olefile", "pyesedb", "pypff", "cryptography", "reportlab", "docx", "uharfbuzz", "mammoth", "cobble",
            "access_parser", "charset_normalizer", "dbfread", "tzdata", "pyhanko", "pyhanko_certvalidator", "pkcs11"):
    try:
        d, b, h = collect_all(pkg)
    except Exception as e:  # noqa: BLE001 - optional package missing in this environment
        print(f"NOTE: {pkg}: {e}")
        continue
    datas += d
    binaries += b
    hiddenimports += h
for dist in ("fastapi", "starlette", "pydantic", "uvicorn", "pywebview", "pypdfium2", "py7zr"):
    try:
        datas += copy_metadata(dist)
    except Exception:  # noqa: BLE001
        pass

# window toolkit
hiddenimports += ["webview", "webview.platforms", "proxy_tools", "bottle"]
if IS_WIN:
    hiddenimports += ["webview.platforms.winforms", "webview.platforms.edgechromium", "webview.platforms.win32",
                      "clr", "clr_loader", "pythonnet"]
    excludes_gui = ["PyQt5", "PyQt6", "PySide2", "PySide6", "qtpy", "gi", "cefpython3"]
else:   # development / spec validation on Linux
    hiddenimports += ["webview.platforms.qt", "qtpy", "PyQt6.QtWebEngineWidgets", "PyQt6.QtWebChannel",
                      "PyQt6.QtWebEngineCore", "PyQt6.QtNetwork", "PyQt6.QtPrintSupport"]
    excludes_gui = ["PyQt5", "PySide2", "PySide6", "cefpython3", "clr", "pythonnet"]

excludes = excludes_gui + [
    # optional / development-only - keep the bundle lean (Tesseract is bundled instead of RapidOCR)
    "rapidocr", "onnxruntime", "cv2", "numpy", "shapely", "matplotlib", "scipy", "pandas", "IPython", "jupyter",
    "tkinter", "_tkinter", "pytest", "_pytest", "setuptools", "pip", "PyInstaller",
]

a = Analysis(  # noqa: F821
    [os.path.join(SPECPATH, "entry_processor.py"), os.path.join(SPECPATH, "entry_examiner.py")],  # noqa: F821
    pathex=[ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=sorted(set(hiddenimports)),
    hookspath=[],
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
    # python-pptx/-docx locate their XML templates via "<pkg>/oxml/../templates": the package folders must
    # exist on disk (POSIX resolves ".." physically), so their sources are collected next to the PYZ copy.
    module_collection_mode={"pptx": "pyz+py", "docx": "pyz+py"},
)
pyz = PYZ(a.pure)  # noqa: F821


def scripts_for(entry):
    """Run-time hooks + exactly one entry script."""
    return [s for s in a.scripts if not s[0].startswith("entry_") or s[0] == entry]


def version_info(description, internal):
    if not IS_WIN:
        return None
    from PyInstaller.utils.win32.versioninfo import (FixedFileInfo, StringFileInfo, StringStruct, StringTable,
                                                     VarFileInfo, VarStruct, VSVersionInfo)
    nums = tuple((list(int(x) for x in VERSION.split(".") if x.isdigit()) + [0, 0, 0, 0])[:4])
    return VSVersionInfo(
        ffi=FixedFileInfo(filevers=nums, prodvers=nums, mask=0x3F, flags=0x0, OS=0x40004, fileType=0x1,
                          subtype=0x0, date=(0, 0)),
        kids=[StringFileInfo([StringTable("040904B0", [
            StringStruct("CompanyName", "Case Analyser"),
            StringStruct("FileDescription", description),
            StringStruct("FileVersion", VERSION),
            StringStruct("InternalName", internal),
            StringStruct("OriginalFilename", internal + ".exe"),
            StringStruct("ProductName", "Case Analyser"),
            StringStruct("ProductVersion", VERSION),
            StringStruct("LegalCopyright", "Demonstration build"),
        ])]), VarFileInfo([VarStruct("Translation", [1033, 1200])])])


def make_exe(entry, name, description, icon):
    return EXE(  # noqa: F821
        pyz,
        scripts_for(entry),
        [],
        exclude_binaries=True,
        name=name,
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,                 # UPX-packed executables trigger antivirus false positives
        console=False,             # windowed: no console window (stdout/stderr -> log files, see runtime.py)
        disable_windowed_traceback=False,
        icon=os.path.join(ICONS, icon),
        version=version_info(description, name),
        contents_directory="_internal",
    )


exe_processor = make_exe("entry_processor", "CaseProcessor", "Case Processor", "processor.ico")
exe_examiner = make_exe("entry_examiner", "CaseExaminer", "Case Examiner", "examiner.ico")

coll = COLLECT(  # noqa: F821
    exe_processor,
    exe_examiner,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="CaseAnalyser",
)
