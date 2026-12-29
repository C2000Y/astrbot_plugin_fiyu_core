"""Credential projections and owner-only writes. No on-disk format change."""
from __future__ import annotations

import base64
import binascii
import hashlib
import os
import re
from dataclasses import dataclass

from .util import atomic_json, read_json

MASK = "[凭据已隐藏]"
FIELD = (r"(?:proxy[-_ ])?authorization|(?:x[-_ ])?api[-_ ]?key|"
         r"(?:(?:access|refresh)[-_ ]?)?token|passw(?:ord|d)|(?:client[-_ ]?)?secret")
COOKIE = r"(?:set[-_ ])?cookie"
SENSITIVE = re.compile(rf"(?:{FIELD}|{COOKIE}|密码|密钥|令牌)", re.I)
# Horizontal whitespace only. An unclosed quote or Cookie header ends at EOL.
SEP = r"""["']?[ \t]*[:=：][ \t]*"""
QUOTED = r'''"(?:\\[^\r\n]|[^"\\\r\n])*(?:"|\\?(?=[\r\n]|$))|'(?:\\[^\r\n]|[^'\\\r\n])*(?:'|\\?(?=[\r\n]|$))'''
SECRET = re.compile(
    rf"""(?<![a-z0-9_])(?:["']?{COOKIE}{SEP}[^\r\n]*|"""
    rf"""(?:(?:(?P<label>(?:密码|密钥|令牌){SEP})|["']?(?:{FIELD}){SEP})(?:(?:basic|bearer)[ \t]+)?|bearer[ \t]+)"""
    rf"""(?:{QUOTED}|[^\s,;，；]+)|"""
    r"(?:sk|abk|ghp|xoxb|AKIA)[-_][a-z0-9_-]{12,})", re.I | re.ASCII
)


@dataclass(frozen=True)
class Projection:
    active: tuple
    seed: bytes
    retired: dict

    def mask(self, text):
        if not self.retired:
            for secret in self.active:
                if secret == text or len(secret) >= 6:
                    text = text.replace(secret, MASK)
            return text

        def replace(match):
            # Web keys contain printable ASCII only. Scan inside words, including
            # punctuation, without comparing every historical key at each offset.
            token = match[0].encode("ascii")
            spans = []
            for secret in self.active:
                if secret == text or len(secret) >= 6:
                    spans.extend(m.span() for m in re.finditer(re.escape(secret), match[0]))
            for size, fingerprints in self.retired.items():
                if size < 6 and size != len(text):
                    continue
                for i in range(len(token) - size + 1):
                    if _fingerprint(self.seed, token[i:i+size]) in fingerprints:
                        spans.append((i, i+size))
            if not spans:
                return match[0]
            pieces, end = [], 0
            for start, stop in sorted(spans):
                if start >= end:
                    pieces.extend((match[0][end:start], MASK))
                end = max(end, stop)
            return "".join(pieces) + match[0][end:]

        return re.sub(r"[!-~]+", replace, text)


def _fingerprint(seed, data):
    return hashlib.blake2b(data, key=seed, digest_size=32).hexdigest()


class CredentialHistory:
    """Private matching index, not a key store. Caller holds WebCredentials.lock."""

    def __init__(self, root):
        self.path = root / "credential_history.json"
        self.seed = os.urandom(32)
        self.entries = set()
        self.current = None
        if self.path.exists():
            data = read_json(self.path)
            self.seed = bytes.fromhex(data["seed"])
            if len(self.seed) != 32:
                raise ValueError("凭据索引无效")
            for size, digest in data["entries"]:
                if type(size) is not int or not 1 <= size <= 2048 or not re.fullmatch("[0-9a-f]{64}", digest):
                    raise ValueError("凭据索引无效")
                self.entries.add((size, digest))

    def observe(self, values):
        active = tuple(sorted(set(filter(None, values)), key=lambda v: (-len(v), v)))
        if self.current and self.current.active == active:
            return self.current
        seen = {(len(v), _fingerprint(self.seed, v.encode("ascii"))) for v in active}
        if not seen <= self.entries:
            updated = self.entries | seen
            atomic_json(self.path, {"seed": self.seed.hex(), "entries": sorted(updated)}, private=True)
            self.entries = updated
        retired = {}
        for size, digest in self.entries - seen:
            retired.setdefault(size, set()).add(digest)
        self.current = Projection(active, self.seed, retired)
        return self.current


def _standalone_basic(match):
    # Without a header label, distinguish user:password from ordinary prose.
    token = match[1].rstrip("=")
    try:
        decoded = base64.b64decode(token + "=" * (-len(token) % 4), validate=True)
    except binascii.Error:
        return match[0]
    return MASK if b":" in decoded else match[0]


def redact(value, secrets=()):
    if isinstance(value, dict):
        return {key: MASK if isinstance(key, str) and SENSITIVE.fullmatch(key)
                else redact(item, secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item, secrets) for item in value]
    if not isinstance(value, str):
        return value
    if isinstance(secrets, Projection):
        value = secrets.mask(value)
        secrets = ()
    value = SECRET.sub(lambda m: (m["label"] or "") + MASK, value)
    value = re.sub(r"\bBasic[ \t]+([A-Za-z0-9+/]+={0,2})", _standalone_basic,
                   value, flags=re.ASCII | re.I)
    for secret in secrets:
        if secret and (secret == value or len(secret) >= 6 and secret in value):
            value = value.replace(secret, MASK)
    return value


def preserve_hidden(raw, current, secrets=()):
    """Only preserve an unchanged masked field at its original location."""
    if isinstance(raw, dict):
        current = current if isinstance(current, dict) else {}
        return {k: current[k] if k in current and v == MASK and SENSITIVE.fullmatch(k)
                else preserve_hidden(v, current.get(k), secrets) for k, v in raw.items()}
    if isinstance(raw, list):
        current = current if isinstance(current, list) else []
        return [preserve_hidden(v, current[i] if i < len(current) else None, secrets)
                for i, v in enumerate(raw)]
    if isinstance(raw, str) and MASK in raw:
        if isinstance(current, str) and redact(current, secrets) == raw:
            return current
        raise ValueError("请先移除脱敏占位符，再修改此字段")
    return raw


def restrict_file(path):
    """Apply permissions to the empty staging file before writing any secret."""
    if os.name != "nt":
        os.chmod(path, 0o600)
        return
    import ctypes
    from ctypes import wintypes

    security = ctypes.WinDLL("advapi32", use_last_error=True)
    descriptor = ctypes.c_void_p()
    convert = security.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [wintypes.LPCWSTR, wintypes.DWORD,
                        ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    # Protected DACL: owner rights and LocalSystem.
    if not convert("D:P(A;;FA;;;OW)(A;;FA;;;SY)", 1, ctypes.byref(descriptor), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        apply = security.SetFileSecurityW
        apply.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p]
        if not apply(str(path), 0x80000004, descriptor):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        ctypes.windll.kernel32.LocalFree(descriptor)
