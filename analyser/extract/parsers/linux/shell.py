"""Shell and interpreter command histories (Linux and macOS).

  * bash  ~/.bash_history: one command per line; with HISTTIMEFORMAT set, '#<epoch>' comment lines carry the UTC
          time of the following command.
  * zsh   ~/.zsh_history: plain lines, or EXTENDED_HISTORY ': <epoch>:<duration>;<command>' (UTC epoch); macOS
          ~/.zsh_sessions/*.history(new) are plain.  Multi-line commands end lines with a backslash.
  * fish  ~/.local/share/fish/fish_history: YAML-like '- cmd: ...' + '  when: <epoch>'.
  * sh / ksh / mysql / psql / python: plain lines.
One ``shell.command`` artifact per command, in order (``index``). Without a stored time, ts is None (the file's
modification time is the time of the last command written).
"""
from __future__ import annotations

import re
from typing import Optional

from . import art

SUSPICIOUS = re.compile(r"(?i)(\bcurl\b.*\|\s*(ba)?sh|\bwget\b.*\|\s*(ba)?sh|base64\s+-d|\bnc\b\s+-[el]|"
                        r"/dev/tcp/|\bchmod\s+\+s|\bhistory\s+-c|unset\s+HISTFILE|shred\b|\brm\s+-rf\s+/|"
                        r"\bscp\b|\brsync\b|\bssh\b\s+\S+@|\bsudo\s+su\b|passwd\b|useradd|usermod|crontab\s+-|"
                        r"iptables\s+-F|setenforce\s+0|insmod|xmrig|ngrok|socat)")
SHELL_NAMES = {".bash_history": "bash", ".zsh_history": "zsh", ".sh_history": "sh", ".ksh_history": "ksh",
               ".mysql_history": "mysql", ".psql_history": "psql", ".python_history": "python",
               "fish_history": "fish"}


def shell_of(name: str, path: Optional[str]) -> Optional[str]:
    low = name.lower()
    if low in SHELL_NAMES:
        return SHELL_NAMES[low]
    p = (path or "").replace("\\", "/").lower()
    if "/.zsh_sessions/" in p and low.endswith((".history", ".historynew")):
        return "zsh"
    return None


def _user(path: Optional[str]) -> Optional[str]:
    p = (path or "").replace("\\", "/")
    m = re.search(r"/(?:home|Users)/([^/]+)/", p)
    if m:
        return m.group(1)
    if re.search(r"(^|/)(private/var/)?root/", p):
        return "root"
    return None


def parse(text: str, name: str, path: Optional[str], limit: int, platform: str = "linux") -> dict:
    sh = shell_of(name, path) or "sh"
    user = _user(path)
    cmds: list[tuple[str, Optional[float]]] = []
    pending_ts = None
    if sh == "fish":
        cur = None
        for line in text.splitlines():
            m = re.match(r"^- cmd: (.*)$", line)
            if m:
                if cur:
                    cmds.append(cur)
                cur = (m.group(1).replace("\\n", "\n"), None)
                continue
            m = re.match(r"^\s+when: (\d+)$", line)
            if m and cur:
                cur = (cur[0], float(m.group(1)))
        if cur:
            cmds.append(cur)
    else:
        buf = []
        for raw in text.splitlines():
            line = raw
            if sh == "bash" and re.fullmatch(r"#\d{9,11}", line.strip()):
                pending_ts = float(line.strip()[1:])
                continue
            ts = None
            if sh == "zsh":
                m = re.match(r"^: (\d{9,11}):\d+;(.*)$", line)
                if m:
                    ts, line = float(m.group(1)), m.group(2)
            if buf:
                buf.append(line)
            else:
                buf = [line]
                pending_line_ts = ts if ts is not None else pending_ts
            if line.endswith("\\") and sh == "zsh":
                continue
            cmds.append(("\n".join(buf), pending_line_ts))
            buf, pending_ts = [], None
        if buf:
            cmds.append(("\n".join(buf), pending_line_ts))
    arts = []
    n_ts = n_susp = 0
    for i, (cmd, ts) in enumerate(c for c in cmds if c[0].strip()):
        if len(arts) >= limit:
            break
        flag = bool(SUSPICIOUS.search(cmd))
        n_susp += flag
        n_ts += ts is not None
        arts.append(art("shell.command", ts, f"{sh} command #{i + 1}: {' '.join(cmd.split())[:200]}",
                        {"command": cmd[:8000], "shell": sh, "index": i + 1, "user": user, "platform": platform,
                         "history_file": path or name, "suspicious_pattern": flag or None,
                         "ts_basis": "timestamp stored in the history file (UTC epoch)" if ts is not None else None},
                        f"shell:{name}:{i + 1}", "shell_history"))
    meta = {"os_artifact": "shell_history", "shell": sh, "commands": len(arts), "commands_with_time": n_ts,
            "support_note": f"{sh} history: one artifact per command"
                            + ("" if n_ts else " (no per-command times stored; file modification time = last "
                                               "command)")}
    if n_susp:
        meta["suspicious_patterns"] = n_susp
        meta["suspicious_basis"] = "keyword heuristic - an investigative aid, not a finding"
    return {"artifacts": arts, "text": text, "meta": meta}
