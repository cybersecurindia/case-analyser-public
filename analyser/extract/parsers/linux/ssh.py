"""SSH artifacts (Linux and macOS): known_hosts, authorized_keys, ssh_config / ~/.ssh/config, sshd_config.

  * known_hosts      hosts this account CONNECTED TO (outgoing). Hashed entries ('|1|salt|hash', HashKnownHosts
                     yes - Debian/Ubuntu default) cannot be reversed; they are kept with the key fingerprint and can be
                     tested against candidate host names (``known_hosts_match``).
  * authorized_keys  keys allowed to log IN to this account (incoming persistence); options such as command= /
                     from= are kept.
  * config           Host aliases with HostName / User / Port / IdentityFile / ProxyJump.
  * sshd_config      security-relevant server settings (PermitRootLogin, PasswordAuthentication, Port ...).
Type ``remote.ssh``; SHA-256 key fingerprints are computed as ssh-keygen -lf prints them.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
from typing import Optional

from . import art

KEYTYPES = re.compile(r"^(ssh-(rsa|dss|ed25519|ed448)|ecdsa-sha2-nistp\d+|sk-\S+@openssh\.com)$")
SSHD_KEYS = ("port", "listenaddress", "permitrootlogin", "passwordauthentication", "pubkeyauthentication",
             "permitemptypasswords", "authorizedkeysfile", "allowusers", "allowgroups", "denyusers",
             "x11forwarding", "allowtcpforwarding", "gatewayports", "permittunnel", "challengeresponseauthentication",
             "kbdinteractiveauthentication", "usepam", "subsystem")


def kind_of(name: str, path: Optional[str]) -> Optional[str]:
    low = name.lower()
    p = (path or "").replace("\\", "/").lower()
    if low in ("known_hosts", "known_hosts2", "ssh_known_hosts"):
        return "known_hosts"
    if low in ("authorized_keys", "authorized_keys2"):
        return "authorized_keys"
    if low == "sshd_config":
        return "sshd_config"
    if low == "ssh_config" or (low == "config" and "/.ssh/" in p):
        return "ssh_config"
    return None


def _user(path: Optional[str]) -> Optional[str]:
    m = re.search(r"/(?:home|Users)/([^/]+)/", (path or "").replace("\\", "/"))
    return m.group(1) if m else ("root" if re.search(r"(^|/)root/\.ssh/", path or "") else None)


def fingerprint(b64: str) -> Optional[str]:
    try:
        raw = base64.b64decode(b64 + "=" * (-len(b64) % 4))
    except (ValueError, TypeError):
        return None
    return "SHA256:" + base64.b64encode(hashlib.sha256(raw).digest()).decode().rstrip("=")


def known_hosts_match(entry: str, host: str) -> bool:
    """True when hashed known_hosts entry '|1|salt|hash' is for ``host`` (also tries '[host]:port' forms)."""
    m = re.match(r"^\|1\|([^|]+)\|(\S+)$", entry)
    if not m:
        return entry == host
    salt, want = base64.b64decode(m.group(1)), m.group(2)
    got = base64.b64encode(hmac.new(salt, host.encode(), hashlib.sha1).digest()).decode()
    return hmac.compare_digest(got, want)


def _split_key(parts: list) -> tuple[int, Optional[str]]:
    for i, p in enumerate(parts):
        if KEYTYPES.match(p):
            return i, p
    return -1, None


def parse(text: str, name: str, path: Optional[str], kind: str, limit: int) -> dict:
    user = _user(path)
    arts = []
    loc = path or name
    host_block = None
    hosts: dict = {}
    for i, raw in enumerate(text.splitlines()):
        line = raw.strip()
        if not line or line.startswith("#") or len(arts) >= limit:
            continue
        if kind == "known_hosts":
            parts = line.split()
            marker = parts.pop(0) if parts and parts[0].startswith("@") else None
            if len(parts) < 3:
                continue
            hosts_f, ktype, key = parts[0], parts[1], parts[2]
            hashed = hosts_f.startswith("|1|")
            d = {"kind": "known_host", "direction": "outgoing", "hosts": None if hashed else hosts_f.split(","),
                 "hashed": hashed or None, "hashed_entry": hosts_f if hashed else None, "key_type": ktype,
                 "fingerprint": fingerprint(key), "marker": marker, "user": user, "file": loc, "line": i + 1}
            title = f"SSH known host ({user or '?'}): " + ("hashed entry" if hashed else hosts_f) + f" [{ktype}]"
            arts.append(art("remote.ssh", None, title, d, f"ssh:{loc}:{i + 1}", "ssh"))
        elif kind == "authorized_keys":
            parts = line.split()
            k, ktype = _split_key(parts)
            if k < 0 or len(parts) <= k + 1:
                continue
            opts = " ".join(parts[:k]) or None
            comment = " ".join(parts[k + 2:]) or None
            d = {"kind": "authorized_key", "direction": "incoming", "key_type": ktype,
                 "fingerprint": fingerprint(parts[k + 1]), "comment": comment, "options": opts,
                 "forced_command": (re.search(r'command="([^"]*)"', opts or "") or [None, None])[1],
                 "user": user, "file": loc, "line": i + 1}
            arts.append(art("remote.ssh", None, f"SSH authorized key ({user or '?'}): {comment or ktype}"
                            + (f" [options: {opts[:80]}]" if opts else ""), d, f"ssh:{loc}:{i + 1}", "ssh"))
        elif kind == "ssh_config":
            m = re.match(r"^(\w+)\s*=?\s*(.*)$", line)
            if not m:
                continue
            k, v = m.group(1).lower(), m.group(2).strip()
            if k in ("host", "match"):
                host_block = v
                hosts[host_block] = {"line": i + 1}
            elif host_block is not None and k in ("hostname", "user", "port", "identityfile", "proxyjump",
                                                  "proxycommand", "localforward", "remoteforward", "dynamicforward"):
                hosts[host_block][k] = v
        elif kind == "sshd_config":
            m = re.match(r"^(\w+)\s+(.*)$", line)
            if m and m.group(1).lower() in SSHD_KEYS:
                arts.append(art("remote.ssh", None, f"sshd setting: {m.group(1)} {m.group(2)}",
                                {"kind": "sshd_setting", "setting": m.group(1), "value": m.group(2), "file": loc,
                                 "line": i + 1}, f"ssh:{loc}:{i + 1}", "ssh"))
    for h, d in hosts.items():
        if len(arts) >= limit:
            break
        title = f"SSH config host {h}" + (f" → {d.get('user') + '@' if d.get('user') else ''}{d.get('hostname')}"
                                          if d.get("hostname") else "")
        arts.append(art("remote.ssh", None, title, {"kind": "ssh_config_host", "direction": "outgoing", "alias": h,
                                                    "user": user, "file": loc, **d},
                        f"ssh:{loc}:{d['line']}", "ssh"))
    return {"artifacts": arts, "text": text, "meta": {"os_artifact": kind, "ssh_entries": len(arts)}}
