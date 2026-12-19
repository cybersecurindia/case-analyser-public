"""Remote-access & file-transfer parsers (Windows / macOS / Linux) -> remote.session, remote.file_transfer,
remote.tool artifacts (docs/validation/remote-access-parsers.md).

Entry points
  * ``candidate(name, path)``    cheap pre-filter (no I/O) used by parsers/os_dispatch.py
  * ``run_text(opener, ...)``    recognise + parse a log / config file of a remote tool (content first, then the
                                 evidence path); returns an analyse-result dict or None
  * ``derived.augment(r, ...)``  adds remote.* artifacts derived from other parsers' results (event logs, \\\\tsclient
                                 paths, execution / install evidence) - called by parsers/windows/__init__.run
  * ``PATH_PATTERNS``            platform-tagged, case-insensitive glob patterns of every file these parsers read
                                 (targeted "remote access" processing reads them; see ingest/targeted_modules)

The pre-existing parsers/windows/remote_access.py (win.remote_access artifacts used by the Windows artifacts
feature) is kept: for AnyDesk / TeamViewer / RDP files its artifacts are still produced, and the remote.* artifacts
are added alongside them.
"""
from __future__ import annotations

import re
from typing import Optional

from . import anydesk, others, rdp, teamviewer

PATH_PATTERNS: list[dict] = (anydesk.PATH_PATTERNS + teamviewer.PATH_PATTERNS + rdp.PATH_PATTERNS
                             + others.PATH_PATTERNS)


def patterns(platform: Optional[str] = None) -> list[dict]:
    """PATH_PATTERNS, optionally for one platform ('windows' | 'macos' | 'linux')."""
    return [p for p in PATH_PATTERNS if platform is None or p["platform"] == platform]


_NAMES = {"ad.trace", "ad_svc.trace", "anydesk.trace", "connection_trace.txt", "connections_incoming.txt",
          "connections.txt", "system.conf", "service.conf", "user.conf"}
_NAME_RX = re.compile(r"\.trace$|^teamviewer.*\.log$|^tv_?quicksupport.*\.log$|\.rdp$|^ad(_svc)?\.trace(\.old|\.\d+)?$|"
                      r"^ultravnc\.ini$|\.vnc$|^rustdesk2?\.toml$|^vnc(server|viewer)[^/]*\.log|^chrome_remote_desktop_|"
                      r"^rustdesk.*\.log$|^(splog|ftclog)\.txt$|^radm_log\.htm$")


def candidate(name: str, path: str) -> bool:
    low = name.lower()
    return low in _NAMES or bool(_NAME_RX.search(low)) or others.path_candidate(path, name)


def _merge(parts: list, text: str, meta: dict) -> Optional[dict]:
    arts, ents = [], []
    for r in parts:
        if r:
            arts += r.get("artifacts") or []
            ents += r.get("entities") or []
    if not arts:
        return None
    meta.setdefault("remote_access_artifacts", sum(1 for a in arts if (a.get("type") or "").startswith("remote.")))
    return {"artifacts": arts, "text": text, "meta": meta, "entities": ents}


def run_text(opener, base: str, low: str, path: str, head: bytes, limit: int, read_text) -> Optional[dict]:
    """``read_text(cap=None)`` decodes the item (UTF-8 / UTF-16 with or without BOM). Returns None when the item is
    not a remote-tool file or holds no records (the generic extractor then runs as before)."""
    from ..windows import remote_access as legacy
    plow = (path or "").replace("\\", "/").lower()
    # ---- AnyDesk
    if anydesk.is_trace(low, head):
        t = read_text()
        return _merge([legacy.anydesk_trace(t, base, limit), anydesk.parse_trace(t, base, path, limit)], t,
                      {"windows_artifact": "anydesk_trace", "remote_app": "AnyDesk"})
    if low == "connection_trace.txt":
        t = read_text()
        return _merge([legacy.anydesk_connections(t, base, limit), anydesk.parse_connection_trace(t, base, path, limit)],
                      t, {"windows_artifact": "anydesk_connection_trace", "remote_app": "AnyDesk"})
    if anydesk.is_conf(low, path):
        t = read_text(4 * 1024 * 1024)
        return _merge([anydesk.parse_conf(t, base, path)], t, {"os_artifact": "anydesk_conf", "remote_app": "AnyDesk"})
    # ---- TeamViewer
    if teamviewer.is_connections(low):
        t = read_text()
        return _merge([legacy.teamviewer_connections(t, base, limit),
                       teamviewer.parse_connections(t, base, path, limit)], t,
                      {"windows_artifact": "teamviewer_connections", "remote_app": "TeamViewer"})
    if teamviewer.is_log(low, head) and (low.startswith("teamviewer") or low.startswith("tv") or "teamviewer" in plow):
        t = read_text()
        lg = legacy.teamviewer_log(t, base, limit) if legacy.is_teamviewer_log(low) else None
        return _merge([lg, teamviewer.parse_log(t, base, path, limit)], t,
                      {"windows_artifact": "teamviewer_log", "remote_app": "TeamViewer"})
    # ---- RDP connection files
    if low.endswith(".rdp"):
        t = read_text(4 * 1024 * 1024)
        if not legacy.is_rdp_file(low, t[:4096]):
            return None
        return _merge([legacy.rdp_file(t, base), {"artifacts": rdp.rdp_file_tool(t, base, path)}], t,
                      {"windows_artifact": "rdp_file", "remote_app": "Remote Desktop"})
    # ---- RustDesk / HopToDesk / VNC configuration
    if others.is_rustdesk_toml(path, base):
        t = read_text(4 * 1024 * 1024)
        return _merge([others.parse_rustdesk_toml(t, base, path)], t, {"os_artifact": "rustdesk_config"})
    if others.is_vnc_config(path, base):
        t = read_text(4 * 1024 * 1024)
        return _merge([others.parse_vnc_config(t, base, path)], t, {"os_artifact": "vnc_config"})
    # ---- every other tool's logs (content check first, then the evidence path)
    head_text = _head_text(head)
    spec = others.spec_for(path, base, head_text)
    if spec is None:
        return None
    t = read_text()
    r = others.parse_log(spec, t, base, path, limit)
    st = r.get("stats") or {}
    return _merge([r], t, {"os_artifact": "remote_access_log", "remote_app": spec.app,
                           "remote_sessions": st.get("sessions"), "remote_transfers": st.get("transfers"),
                           "remote_parser_confidence": spec.profile.confidence})


def _head_text(head: bytes) -> str:
    from ..os_common import text_of
    try:
        return text_of(head)
    except Exception:  # noqa: BLE001
        return ""
