"""Windows stored credentials — metadata parsing (no decryption by default).

Recognises, by content and path, the artifacts Magnet AXIOM groups under "Credentials":

* **Credential Manager** files (``AppData\\{Local,Roaming}\\Microsoft\\Credentials\\*``) — each is a DPAPI blob
  wrapping a CREDENTIAL structure.  Without the user's password only the DPAPI metadata (description, the
  master-key GUID that protects it, size) is readable; that is what we store.
* **DPAPI master keys** (``...\\Microsoft\\Protect\\<SID>\\<GUID>``) — recorded as ``crypto.dpapi_masterkey`` so the
  decryption action can find the key that protects a given credential / Wi-Fi key / browser key.
* **Vaults** (``...\\Microsoft\\Vault\\<GUID>\\*.vcrd`` / ``*.vpol``) — the cleartext header metadata
  (friendly name, last-written time, schema GUID).
* **Wi-Fi profiles** (``ProgramData\\Microsoft\\Wlansvc\\Profiles\\Interfaces\\*\\*.xml``) — SSID, authentication,
  and whether a key is present (the key material is a SYSTEM-DPAPI blob; see the feature for decryption rules).
* **Chromium saved logins** (``Login Data`` + ``Local State``) — origin, username, created / last-used; the
  password is an ``os_crypt`` AES-GCM blob (v10/v11 need the DPAPI ``Local State`` key; v20 app-bound is reported
  unsupported).

Every secret obeys ``include_secrets`` (default: masked + SHA-256 + length).  These parsers never decrypt and never
need a password; decryption is an explicit, audited examiner action in analyser/features/crypto_credentials.py.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import struct
from typing import Optional

from ._common import art, filetime, iso
from . import dpapi

SECRET_MASK = "[masked: enable include_secrets to store the value]"


# --------------------------------------------------------------------------- path helpers
def _sid_from_path(path: str) -> Optional[str]:
    m = re.search(r"(S-1-5-21(?:-\d+){3,4})", path or "")
    return m.group(1) if m else None


def _user_from_path(path: str) -> Optional[str]:
    m = re.search(r"/(?:Users|Documents and Settings)/([^/]+)/", (path or "").replace("\\", "/"), re.I)
    return m.group(1) if m else None


def _mask_secret(raw: Optional[bytes], include_secrets: bool, as_text: bool = True) -> dict:
    if raw is None:
        return {}
    out = {"secret_sha256": hashlib.sha256(raw).hexdigest(), "secret_length": len(raw)}
    if include_secrets:
        out["secret"] = raw.decode("utf-16-le", "replace").rstrip("\x00") if as_text else base64.b64encode(raw).decode()
    else:
        out["secret"] = SECRET_MASK
    return out


# --------------------------------------------------------------------------- Credential Manager
def is_credential_file(path: str, head: bytes) -> bool:
    p = (path or "").replace("\\", "/").lower()
    if "/microsoft/credentials/" not in p:
        return False
    # a Credentials file is: flags(4) size(4) then a DPAPI blob
    return len(head) >= 24 and dpapi.is_blob(head[8:]) if len(head) >= 8 else False


def parse_credential_file(data: bytes, name: str, path: str, include_secrets: bool) -> Optional[dict]:
    if len(data) < 8:
        return None
    blob = dpapi.parse_blob(data[8:])
    if blob is None:
        return None
    sid = _sid_from_path(path)
    d = {"kind": "credential_manager", "file_name": name, "path": path or None,
         "description": blob.description or None, "master_key_guid": blob.mk_guid,
         "sid": sid, "user": _user_from_path(path), "size": len(data),
         "encryption": f"DPAPI ({blob.crypt_name})", "decrypted": False,
         "note": "Target, user name and secret are inside the DPAPI blob. Decrypt with the user's Windows "
                 "password (examiner action) to read them."}
    title = f"Credential Manager entry ({blob.description or 'encrypted'})"
    a = art("crypto.credential", None, title, d, f"credential:{name}", "credential_manager")
    return {"artifacts": [a], "text": f"Windows Credential Manager entry\nDescription: {blob.description}\n"
            f"Protected by DPAPI master key {blob.mk_guid}", "meta": {"crypto_artifact": "credential"}}


def decrypt_credential_struct(cleartext: bytes) -> dict:
    """Parse a decrypted CREDENTIAL blob (the structure Windows stores inside the DPAPI blob)."""
    out: dict = {}
    try:
        # CREDENTIAL_ATTRIBUTE-prefixed layout; the robust fields are the four counted UTF-16 strings at the end
        # (TargetName, Comment/TargetAlias, UserName) — we read the well-known fixed header where present.
        if len(cleartext) < 0x50:
            return out
        flags, typ, = struct.unpack_from("<LL", cleartext, 0)
        last_written = struct.unpack_from("<Q", cleartext, 8)[0]
        out["credential_type"] = {1: "generic", 2: "domain password", 3: "domain certificate",
                                  4: "domain visible password"}.get(typ, typ)
        out["last_written"] = iso(filetime(last_written))
        # counted strings follow; parse defensively
        off = 0x14
        persist, attr_count = struct.unpack_from("<LL", cleartext, off); off += 8
        off += 8  # reserved / attribute ptr area in the serialized form
        strings = []
        for _ in range(5):
            if off + 4 > len(cleartext):
                break
            n, = struct.unpack_from("<L", cleartext, off); off += 4
            if n == 0 or off + n > len(cleartext) or n > 4096:
                strings.append(None)
                continue
            strings.append(cleartext[off:off + n].decode("utf-16-le", "replace").rstrip("\x00"))
            off += n
        # Serialized CREDENTIAL counted strings: target name, target alias, comment, user name, credential blob.
        # (Precise offsets vary by Windows build; this is the common layout. The credential blob is the secret.)
        for key, val in zip(("target_name", "target_alias", "comment", "username", "secret"), strings):
            if val:
                out[key] = val
    except struct.error:
        pass
    return out


# --------------------------------------------------------------------------- DPAPI master key (locator for decrypt)
def is_masterkey_item(path: str, head: bytes) -> bool:
    p = (path or "").replace("\\", "/").lower()
    return ("/microsoft/protect/" in p or "/protect/s-1-5" in p) and dpapi.is_masterkey_file(head)


def parse_masterkey_item(data: bytes, name: str, path: str) -> Optional[dict]:
    mkf = dpapi.parse_masterkey_file(data)
    if mkf is None:
        return None
    sid = _sid_from_path(path)
    system = sid is None or "s-1-5-18" in (path or "").lower() or "/systemprofile/" in (path or "").replace("\\", "/").lower()
    d = {"kind": "dpapi_masterkey", "guid": mkf.guid, "sid": sid, "scope": "SYSTEM" if system else "user",
         "hash_algorithm": mkf.hash_name, "cipher": mkf.crypt_name, "rounds": mkf.rounds,
         "file_name": name, "path": path or None,
         "note": "A DPAPI master key. It protects Credential Manager entries, Wi-Fi keys and the browser os_crypt "
                 "key for this user. Decryptable with the account password (user keys) or the DPAPI_SYSTEM LSA "
                 "secret (SYSTEM keys)."}
    a = art("crypto.dpapi_masterkey", None, f"DPAPI master key {mkf.guid} ({d['scope']})", d,
            f"dpapi_masterkey:{mkf.guid}", "dpapi")
    return {"artifacts": [a], "text": f"DPAPI master key {mkf.guid}\nScope: {d['scope']}\n"
            f"Cipher: {mkf.crypt_name}, hash: {mkf.hash_name}, rounds: {mkf.rounds}",
            "meta": {"crypto_artifact": "dpapi_masterkey"}}


# --------------------------------------------------------------------------- Vault
def is_vault_file(path: str, name: str) -> bool:
    p = (path or "").replace("\\", "/").lower()
    low = (name or "").lower()
    return "/microsoft/vault/" in p and (low.endswith(".vcrd") or low.endswith(".vpol"))


def parse_vault(data: bytes, name: str, path: str) -> Optional[dict]:
    low = name.lower()
    d = {"kind": "vault", "file_name": name, "path": path or None, "sid": _sid_from_path(path),
         "user": _user_from_path(path)}
    text = f"Windows Vault file {name}"
    if low.endswith(".vcrd") and len(data) >= 0x50:
        try:
            schema = dpapi._guid_le(data[0:16])
            last_written = filetime(struct.unpack_from("<Q", data, 16)[0])
            # friendly name: a counted UTF-16 string at offset 0x20 in most vcrd files
            fn_len, = struct.unpack_from("<L", data, 0x20)
            friendly = None
            if 0 < fn_len <= 512 and 0x24 + fn_len <= len(data):
                friendly = data[0x24:0x24 + fn_len].decode("utf-16-le", "replace").rstrip("\x00")
            d.update(vault_type="credential (.vcrd)", schema_guid=schema, last_written=iso(last_written),
                     friendly_name=friendly)
            text += f"\nSchema: {schema}\nLast written: {iso(last_written)}" + (f"\nName: {friendly}" if friendly else "")
        except struct.error:
            d["vault_type"] = "credential (.vcrd)"
    else:
        d["vault_type"] = "policy (.vpol): holds the DPAPI-protected vault keys"
    a = art("crypto.credential", None, f"Vault {d.get('friendly_name') or d['vault_type']}", d,
            f"vault:{name}", "vault")
    return {"artifacts": [a], "text": text, "meta": {"crypto_artifact": "credential"}}


# --------------------------------------------------------------------------- Wi-Fi profiles
_WIFI_PATH = re.compile(r"/wlansvc/profiles/interfaces/", re.I)


def is_wifi_profile(path: str, head: bytes) -> bool:
    p = (path or "").replace("\\", "/").lower()
    if not _WIFI_PATH.search(p):
        return False
    return b"<WLANProfile" in head[:4096] or b"WLANProfile" in head[:4096]


def parse_wifi_profile(data: bytes, name: str, path: str, include_secrets: bool) -> Optional[dict]:
    import xml.etree.ElementTree as ET
    try:
        text = data.decode("utf-8", "replace")
        root = ET.fromstring(re.sub(r'\sxmlns="[^"]+"', "", text, count=0))
    except ET.ParseError:
        # strip namespaces crudely then retry
        try:
            root = ET.fromstring(re.sub(r"xmlns=\"[^\"]*\"", "", data.decode("utf-8", "replace")))
        except ET.ParseError:
            return None

    def g(tag):
        e = root.find(f".//{tag}")
        return e.text if e is not None else None
    ssid = g("name") or g("SSID/name") or g("SSIDConfig/SSID/name")
    auth = g("authentication")
    enc = g("encryption")
    key_el = root.find(".//keyMaterial")
    protected = root.find(".//protected")
    key_present = key_el is not None and (key_el.text or "").strip() != ""
    is_protected = protected is not None and (protected.text or "").lower() == "true"
    d = {"kind": "wifi_profile", "ssid": ssid, "authentication": auth, "encryption": enc,
         "file_name": name, "path": path or None, "key_present": bool(key_present),
         "key_protected": bool(is_protected), "decrypted": False}
    if key_present:
        raw = (key_el.text or "").strip()
        if is_protected:
            d["key_material"] = SECRET_MASK if not include_secrets else "[SYSTEM-DPAPI blob — decrypt with SYSTEM key]"
            d["key_sha256"] = hashlib.sha256(raw.encode()).hexdigest()
            d["note"] = ("Key is a SYSTEM-DPAPI blob. Decrypt only with the SYSTEM master key + the DPAPI_SYSTEM "
                         "LSA secret from the SECURITY hive (examiner action); otherwise metadata only.")
        else:
            # rare: plaintext key stored in the XML
            d.update(_wifi_plain_key(raw, include_secrets))
    title = f"Wi-Fi profile: {ssid or name}" + (f" [{auth}]" if auth else "")
    a = art("crypto.wifi", None, title, d, f"wifi:{name}", "wifi")
    return {"artifacts": [a], "text": f"Wi-Fi profile {ssid}\nAuthentication: {auth}\nEncryption: {enc}",
            "meta": {"crypto_artifact": "wifi"}}


def _wifi_plain_key(raw: str, include_secrets: bool) -> dict:
    out = {"key_sha256": hashlib.sha256(raw.encode()).hexdigest(), "key_length": len(raw), "key_protected": False}
    out["key_material"] = raw if include_secrets else SECRET_MASK
    return out


# --------------------------------------------------------------------------- Chromium Login Data / Local State
def is_local_state(name: str, head: bytes) -> bool:
    return (name or "").lower() == "local state" and b"os_crypt" in head[:65536] if head else False


def local_state_key_meta(data: bytes) -> Optional[dict]:
    try:
        js = json.loads(data.decode("utf-8", "replace"))
        enc = (js.get("os_crypt") or {}).get("encrypted_key")
        if not enc:
            return None
        raw = base64.b64decode(enc)
        prefix = raw[:5]
        d = {"kind": "chromium_local_state", "os_crypt_prefix": prefix.decode("latin1", "replace")}
        if prefix == b"DPAPI":
            blob = dpapi.parse_blob(raw[5:])
            d["master_key_guid"] = blob.mk_guid if blob else None
            d["os_crypt_scheme"] = "v10/v11 (AES-GCM; key is DPAPI-protected)"
        elif prefix == b"APPB\x00"[:5] or raw[:4] == b"APPB":
            d["os_crypt_scheme"] = "v20 app-bound (unsupported)"
        return d
    except (ValueError, json.JSONDecodeError):
        return None


def parse_local_state(data: bytes, name: str, path: str) -> Optional[dict]:
    meta = local_state_key_meta(data)
    if not meta:
        return None
    meta.update(file_name=name, path=path or None, user=_user_from_path(path),
                note="Chromium 'Local State' holds the os_crypt key that encrypts saved logins / cookies. The key "
                     "itself is DPAPI-protected (v10/v11); v20 is app-bound and unsupported.")
    a = art("crypto.credential", None, f"Chromium os_crypt key ({meta.get('os_crypt_scheme') or 'unknown'})",
            meta, f"local_state:{name}", "chromium")
    return {"artifacts": [a], "text": f"Chromium Local State (os_crypt): {meta.get('os_crypt_scheme')}",
            "meta": {"crypto_artifact": "credential"}}


def login_data_result(rows: list[dict], name: str) -> Optional[dict]:
    arts = parse_login_data(rows, name)
    if not arts:
        return None
    text = "\n".join(f"{a['data'].get('username') or ''} @ {a['data'].get('origin') or ''}" for a in arts)
    return {"artifacts": arts, "text": "Chromium saved logins\n" + text, "meta": {"crypto_artifact": "browser_login"}}


def parse_login_data(rows: list[dict], name: str) -> list[dict]:
    """``rows`` from the ``logins`` table (origin_url, username_value, date_created, date_last_used,
    password_value prefix). Metadata only; the password is decrypted by the feature action."""
    arts = []
    for i, r in enumerate(rows):
        pw = r.get("password_value") or b""
        scheme = ("v20 app-bound (unsupported)" if pw[:3] == b"v20" else
                  "v10/v11 (AES-GCM, os_crypt key)" if pw[:3] in (b"v10", b"v11") else
                  "DPAPI blob" if dpapi.is_blob(pw) else "unknown/empty")
        d = {"kind": "chromium_login", "origin": r.get("origin_url"), "username": r.get("username_value"),
             "created": iso(_chrome_time(r.get("date_created"))),
             "last_used": iso(_chrome_time(r.get("date_last_used"))),
             "password_scheme": scheme, "password_length": len(pw), "decrypted": False, "file_name": name}
        if pw:
            d["password_sha256"] = hashlib.sha256(pw).hexdigest()
        title = f"Saved login: {r.get('username_value') or '(no user)'} @ {r.get('origin_url') or '?'}"
        arts.append(art("crypto.browser_login", d["last_used"] and _chrome_time(r.get("date_last_used")),
                        title, d, f"login:{name}:{i}", "chromium"))
    return arts


def _chrome_time(v) -> Optional[float]:
    try:
        x = int(v)
    except (TypeError, ValueError):
        return None
    if x <= 0:
        return None
    return x / 1_000_000 - 11644473600  # microseconds since 1601


__all__ = ["is_credential_file", "parse_credential_file", "decrypt_credential_struct", "is_masterkey_item",
           "parse_masterkey_item", "is_vault_file", "parse_vault", "is_wifi_profile", "parse_wifi_profile",
           "is_local_state", "local_state_key_meta", "parse_login_data", "SECRET_MASK"]
