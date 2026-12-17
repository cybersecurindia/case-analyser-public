"""Case Examiner: open a case (.case folder or its case.db) and analyse it.

    python -m analyser.desktop.examiner [CASE] [--debug]
"""
from __future__ import annotations

from analyser import runtime


def main(argv: list[str] | None = None) -> int:
    from analyser.desktop.shell import main as shell_main
    return shell_main("examiner", argv)


if __name__ == "__main__":
    runtime.boot()          # multiprocessing children / --ingest-job exit here
    runtime.exit_process(main(), hard=True)
