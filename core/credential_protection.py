"""Credential projections and owner-only writes. No on-disk format change."""
from __future__ import annotations

import os
import re

MASK = "[凭据已隐藏]"
SECRET = re.compile(
    r"(?i)\b(?:bearer\s+|(?:x[-_ ])?api[-_ ]?key\s*[:=]\s*|"
    r"(?:password|client_secret|access_token|refresh_token|cookie|authorization)\s*[:=]\s*)"
    r"(?:bearer\s+)?[^\s,;]+|\b(?:sk|abk|ghp|xoxb)[-_][a-z0-9_-]{12,}"
)


def redact(value, secrets=()):
    if isinstance(value, dict):
        return {key: redact(item, secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item, secrets) for item in value]
    if not isinstance(value, str):
        return value
    for secret in secrets:
        if secret and (secret == value or len(secret) >= 6 and secret in value):
            value = value.replace(secret, MASK)
    return SECRET.sub(MASK, value)


def preserve_hidden(raw, current, secrets=()):
    """Only preserve an unchanged masked field at its original location."""
    if isinstance(raw, dict) and isinstance(current, dict):
        return {k: preserve_hidden(v, current.get(k), secrets) for k, v in raw.items()}
    if isinstance(raw, list) and isinstance(current, list):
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
