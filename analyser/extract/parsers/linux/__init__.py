"""Linux / Unix OS artifact parsers (shared with macOS where the format is the same).

Dispatched by analyser/extract/parsers/os_dispatch.py (recognition by content, by fixed file name / path where the
format has no signature). Modules:
  shell     bash / zsh / sh / ksh / fish / interpreter histories (``shell.command``)
  journal   systemd journal files (*.journal, *.journal~) - own reader of the documented binary format
  syslog    auth.log / secure / syslog / messages / kern.log text logs (curated logons, sudo, su, useradd, USB)
  utmp      wtmp / btmp / utmp (struct utmp) and lastlog (struct lastlog)
  cron      crontab / cron.d / spool crontabs, systemd unit files (persistence)
  ssh       known_hosts / authorized_keys / ssh_config / sshd_config
  packages  apt history.log, dpkg.log, yum.log / dnf.rpm.log, dnf history.sqlite, yum history-*.sqlite
Locators start with ``linux:``; every artifact's data carries ``source``. Times are UTC epoch seconds; text logs
without a zone or year (classic syslog) keep the recorded string as ``time_local`` and ts None unless the zone is
known (see docs/validation/os-artifacts.md).
"""
from __future__ import annotations

from .. import art as _art


def art(type_: str, ts, title: str, data: dict, locator: str, source: str) -> dict:
    from ..os_common import ok_ts
    data = {"source": source, **{k: v for k, v in data.items() if v not in (None, "", [], {})}}
    return _art(type_, ok_ts(ts) if ts is not None else None, title, data, "linux:" + locator)
