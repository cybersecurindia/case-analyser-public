"""PyInstaller entry point of Case Processor (see case_analyser.spec). Keep it minimal: runtime.boot() must run
before anything else so that multiprocessing workers (--multiprocessing-fork) and the detached ingest process
(--ingest-job CASE JOB) are dispatched without starting a GUI."""
from analyser import runtime

runtime.boot()

from analyser.desktop.processor import main  # noqa: E402

runtime.exit_process(main(), hard=True)
