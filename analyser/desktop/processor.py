"""MIRA Process: create cases, add evidence folders, choose processing options, run/monitor/cancel jobs.

    python -m analyser.desktop.processor [CASE] [--demo-data [DIR]] [--debug]
"""
from __future__ import annotations

from analyser import runtime


def blocked_reason() -> str | None:
    """Why MIRA Process may not start here (reader edition / licence), or None."""
    from analyser import edition
    if edition.is_reader():
        return ("This is the free MIRA Examine (reader edition).\n\nMIRA Process - creating cases and "
                "processing evidence - is not part of it. Use MIRA Examine to open a case.")
    if not edition.licence_ok():          # licensing hook: analyser/edition.py licence_ok()
        return edition.LICENCE_MESSAGE
    return None


def main(argv: list[str] | None = None) -> int:
    from analyser.desktop.winicon import set_app_id
    set_app_id("processor")               # Windows taskbar identity, also for the message box below
    reason = blocked_reason()
    if reason:
        import sys
        args = sys.argv[1:] if argv is None else argv
        if "--demo-data" not in args:     # demo-data generation is not processing
            from analyser.desktop.shell import message_box
            message_box("Arcanix MIRA Process", reason)
            return 2
    from analyser.desktop.shell import main as shell_main
    return shell_main("processor", argv)


if __name__ == "__main__":
    runtime.boot()          # multiprocessing children / --ingest-job exit here
    runtime.exit_process(main(), hard=True)
