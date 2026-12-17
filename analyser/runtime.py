"""Runtime environment: source checkout vs. frozen (PyInstaller) desktop build.

Every entry point of the desktop applications calls :func:`boot` FIRST (before importing anything heavy):

* ``multiprocessing.freeze_support()`` - in a frozen build the ingest worker pool (``spawn``) re-launches
  ``sys.executable --multiprocessing-fork ...``; that child must run the worker and exit before any GUI code.
* internal sub-commands of the frozen executables (there is no ``python -m analyser`` in a frozen build):
  ``--ingest-job CASE_PATH JOB_ID`` (detached ingest process started by the API) and ``--self-test [OUT.json]``
  (build verification: tools + a tiny ingest through the worker pool). ``--demo-data [DIR]`` is handled by the
  desktop shell (small progress window).
* ``sys.stdout``/``sys.stderr`` are ``None`` in windowed (no console) builds - replaced by a log file.
* bundled tools: ``<app>/tools/Tesseract-OCR``, ``<app>/tools/7-Zip``, ``<app>/tools/tessdata`` are announced to
  the engine through ``ANALYSER_TESSERACT``, ``ANALYSER_7Z`` and ``TESSDATA_PREFIX`` (inherited by the ingest
  process and its workers). Values the user already set are never overridden.

Layout of an installed build (PyInstaller onedir)::

    <app>/CaseProcessor.exe  <app>/CaseExaminer.exe  <app>/_internal/... (sys._MEIPASS)  <app>/tools/...
"""
from __future__ import annotations

import multiprocessing
import os
import sys

APP_NAME = "CaseAnalyser"
FROZEN = bool(getattr(sys, "frozen", False))
WIN = os.name == "nt"


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def repo_root() -> str:
    """Source checkout root (the folder that contains the ``analyser`` package)."""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def app_dir() -> str:
    """Folder of the executables (frozen) or the source checkout root."""
    if is_frozen():
        return os.path.dirname(os.path.abspath(sys.executable))
    return repo_root()


def resource_dir() -> str:
    """Bundled read-only resources: ``sys._MEIPASS`` (onedir: ``<app>/_internal``) or the checkout root."""
    if is_frozen():
        return getattr(sys, "_MEIPASS", app_dir())
    return repo_root()


def resource(*parts: str) -> str | None:
    """First existing path among <resource_dir>/parts, <app_dir>/parts (None if missing)."""
    for base in (resource_dir(), app_dir()):
        p = os.path.join(base, *parts)
        if os.path.exists(p):
            return p
    return None


def data_dir(create: bool = True) -> str:
    """Per-user workspace: %LOCALAPPDATA%\\CaseAnalyser (Windows), ~/.local/share/CaseAnalyser elsewhere.
    Override with ANALYSER_DATA_DIR (tests, portable use)."""
    d = os.environ.get("ANALYSER_DATA_DIR")
    if not d:
        if WIN:
            base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
        else:
            base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
        d = os.path.join(base, APP_NAME)
    d = os.path.abspath(d)
    if create:
        os.makedirs(d, exist_ok=True)
    return d


def documents_dir() -> str:
    """The user's Documents folder (honours OneDrive / folder redirection on Windows)."""
    if WIN:
        try:
            import ctypes
            from ctypes import wintypes
            buf = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
            # SHGetFolderPathW(CSIDL_PERSONAL=5, SHGFP_TYPE_CURRENT=0)
            if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:
                return buf.value
        except Exception:  # noqa: BLE001
            pass
    home = os.path.expanduser("~")
    docs = os.path.join(home, "Documents")
    return docs if os.path.isdir(docs) or WIN else home


def default_case_dir() -> str:
    """Default parent folder for new cases: %USERPROFILE%\\Documents\\Cases (override ANALYSER_CASE_DIR)."""
    return os.path.abspath(os.environ.get("ANALYSER_CASE_DIR") or os.path.join(documents_dir(), "Cases"))


def default_demo_dir() -> str:
    return os.path.join(documents_dir(), "CaseAnalyser Demo")


# ----------------------------------------------------------------- bundled tools
def tools_dirs() -> list[str]:
    """Candidate folders holding bundled tools (frozen: <app>/tools; source: <repo>/tools)."""
    out = []
    for base in (app_dir(), resource_dir(), repo_root()):
        p = os.path.join(base, "tools")
        if os.path.isdir(p) and p not in out:
            out.append(p)
    return out


def _has_lang(tessdata: str, lang: str = "eng") -> bool:
    f = os.path.join(tessdata, lang + ".traineddata")
    return os.path.isfile(f) and os.path.getsize(f) > 100_000


def find_bundled_tools() -> dict:
    """{'tesseract': exe|None, 'tessdata': dir|None, '7z': exe|None} found in the tools folders."""
    exe = ".exe" if WIN else ""
    res: dict = {"tesseract": None, "tessdata": None, "7z": None}
    for t in tools_dirs():
        if res["tesseract"] is None:
            p = os.path.join(t, "Tesseract-OCR", "tesseract" + exe)
            if os.path.isfile(p):
                res["tesseract"] = p
        if res["7z"] is None:
            for name in ("7z" + exe, "7zz" + exe, "7za" + exe):
                p = os.path.join(t, "7-Zip", name)
                if os.path.isfile(p):
                    res["7z"] = p
                    break
        if res["tessdata"] is None:
            # prefer a tessdata folder that also has Hindi, then any with English
            cands = [os.path.join(t, "tessdata"), os.path.join(t, "Tesseract-OCR", "tessdata")]
            good = [c for c in cands if _has_lang(c)]
            both = [c for c in good if _has_lang(c, "hin")]
            if both or good:
                res["tessdata"] = (both or good)[0]
    return res


def setup_tools_env(environ: dict | None = None) -> dict:
    """Point the engine at bundled Tesseract / tessdata / 7-Zip. Returns what was set."""
    env = os.environ if environ is None else environ
    found = find_bundled_tools()
    done = {}
    if found["tesseract"] and not env.get("ANALYSER_TESSERACT"):
        env["ANALYSER_TESSERACT"] = done["ANALYSER_TESSERACT"] = found["tesseract"]
    if found["tessdata"] and not env.get("TESSDATA_PREFIX"):
        # only for the bundled engine, or for the layout ocr.py already uses for any engine (<root>/tools/tessdata)
        top_level = os.path.basename(os.path.dirname(found["tessdata"])) == "tools"
        if env.get("ANALYSER_TESSERACT") == found["tesseract"] or top_level:
            env["TESSDATA_PREFIX"] = done["TESSDATA_PREFIX"] = found["tessdata"]
    if found["7z"] and not env.get("ANALYSER_7Z"):
        env["ANALYSER_7Z"] = done["ANALYSER_7Z"] = found["7z"]
    return done


# ------------------------------------------------------------- child processes
def ingest_command(case_path: str, job_id: int) -> list[str]:
    """Command line of the detached ingest process for (case_path, job_id)."""
    if is_frozen():
        return [sys.executable, "--ingest-job", case_path, str(job_id)]
    return [sys.executable, "-m", "analyser", "ingest-job", "--case", case_path, "--job", str(job_id)]


def child_env(extra: dict | None = None) -> dict:
    """Environment for a detached child (ingest job, sibling application)."""
    env = os.environ.copy()
    if is_frozen():
        # PyInstaller >= 6: a new, independent instance of a frozen app must not treat itself as a
        # sub-process of this one (would reuse our _MEIPASS / bootloader state).
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    else:
        root = repo_root()
        env["PYTHONPATH"] = root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    if extra:
        env.update(extra)
    return env


CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000
CREATE_BREAKAWAY_FROM_JOB = 0x01000000


def detached_popen_kwargs() -> dict:
    """Popen kwargs for a process that must outlive the GUI (closing a window never kills it)."""
    if WIN:
        return {"creationflags": CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW, "close_fds": True}
    return {"start_new_session": True, "close_fds": True}


def popen_detached(cmd: list[str], **kw):
    """subprocess.Popen(cmd) detached from this process. On Windows it first tries to break away from the
    parent's job object (terminals/IDEs may kill their whole job on exit); not every job allows that."""
    import subprocess
    opts = detached_popen_kwargs()
    opts.update(kw)
    if WIN:
        try:
            return subprocess.Popen(cmd, **{**opts, "creationflags": opts["creationflags"] | CREATE_BREAKAWAY_FROM_JOB})
        except OSError:
            pass
    return subprocess.Popen(cmd, **opts)


def app_executable(kind: str) -> list[str]:
    """Command that launches the desktop app ``kind`` ('processor' | 'examiner')."""
    if is_frozen():
        exe = {"processor": "CaseProcessor", "examiner": "CaseExaminer"}[kind] + (".exe" if WIN else "")
        return [os.path.join(app_dir(), exe)]
    py = sys.executable
    if WIN and os.path.basename(py).lower() == "python.exe":
        w = os.path.join(os.path.dirname(py), "pythonw.exe")   # no console window for the GUI
        if os.path.isfile(w):
            py = w
    return [py, "-m", "analyser", kind]


# ------------------------------------------------------------------ boot
def freeze_support():
    """Must be the first thing an entry point does (no-op in source mode outside multiprocessing children)."""
    multiprocessing.freeze_support()


def ensure_stdio(log_path: str | None = None):
    """Windowed builds have no console: sys.stdout/sys.stderr are None and any print() would fail."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    stream = None
    if log_path:
        try:
            os.makedirs(os.path.dirname(log_path), exist_ok=True)
            stream = open(log_path, "a", encoding="utf-8", buffering=1, errors="replace")
        except OSError:
            stream = None
    if stream is None:
        stream = open(os.devnull, "w", encoding="utf-8")
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream


def run_internal(argv: list[str]) -> int | None:
    """Internal sub-commands understood by the frozen executables. Returns an exit code, or None for a
    normal (GUI) launch."""
    if not argv:
        return None
    if argv[0] == "--ingest-job":
        if len(argv) < 3:
            print("usage: --ingest-job CASE_PATH JOB_ID", file=sys.stderr)
            return 2
        case_path, job_id = argv[1], int(argv[2])
        ensure_stdio(os.path.join(case_path, "logs", f"ingest-{job_id}.log"))
        setup_tools_env()
        tools = {k: os.environ.get(k) for k in ("ANALYSER_TESSERACT", "TESSDATA_PREFIX", "ANALYSER_7Z") if os.environ.get(k)}
        print(f"[runtime] ingest job {job_id} pid {os.getpid()} frozen={is_frozen()} exe={sys.executable} "
              f"tools={tools}", flush=True)
        hold_named_mutex("ingest")      # lets the installer see that processing is running (AppMutex)
        from analyser.ingest import run_job
        run_job(case_path, job_id)
        return 0
    if argv[0] == "--self-test":
        setup_tools_env()
        from analyser.desktop.selftest import run
        return run(argv[1] if len(argv) > 1 else None)
    return None


_MUTEXES: list = []


def hold_named_mutex(name: str):
    """Windows: keep a handle to the named mutex Local\\CaseAnalyser.<name> for the life of the process (several
    processes may hold it; packaging/installer.iss lists these names in AppMutex)."""
    if not WIN:
        return
    try:
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.restype = ctypes.c_void_p
        h = k32.CreateMutexW(None, False, f"Local\\CaseAnalyser.{name}")
        if h:
            _MUTEXES.append(h)
    except Exception:  # noqa: BLE001
        pass


def exit_process(code, hard: bool | None = None) -> None:
    """End a desktop (GUI) process. Exits hard after flushing logs (default in frozen builds): a non-daemon thread
    left behind by the GUI toolkit (pythonnet/WinForms, Qt, a pending pywebview JS call) must not keep the process
    alive after its window has closed."""
    code = int(code or 0)
    if not (is_frozen() if hard is None else hard):
        sys.exit(code)
    import logging
    try:
        logging.shutdown()
        for s in (sys.stdout, sys.stderr):
            if s is not None:
                s.flush()
    except Exception:  # noqa: BLE001
        pass
    os._exit(code)


def boot(argv: list[str] | None = None) -> None:
    """First call of every desktop / frozen entry point. Exits the process for multiprocessing children and
    internal sub-commands; returns for a normal launch."""
    freeze_support()
    argv = sys.argv[1:] if argv is None else list(argv)
    if not (argv and argv[0] == "--ingest-job"):
        ensure_stdio(os.path.join(data_dir(), "logs", "console.log"))
    setup_tools_env()
    code = run_internal(argv)
    if code is not None:
        try:
            sys.stdout.flush()
        except Exception:  # noqa: BLE001
            pass
        sys.exit(code)
