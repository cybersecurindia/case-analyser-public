"""Case Processor: create cases, add evidence folders, choose processing options, run/monitor/cancel jobs.

    python -m analyser.desktop.processor [CASE] [--demo-data [DIR]] [--debug]
"""
from __future__ import annotations

from analyser import runtime


def main(argv: list[str] | None = None) -> int:
    from analyser.desktop.shell import main as shell_main
    return shell_main("processor", argv)


if __name__ == "__main__":
    runtime.boot()          # multiprocessing children / --ingest-job exit here
    runtime.exit_process(main(), hard=True)
