"""Protect persisted local secrets with the current Windows user's DPAPI key."""

import base64
import ctypes
import os
from ctypes import wintypes


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_byte)),
    ]


def _dpapi_transform(value: bytes, decrypt: bool) -> bytes:
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    source_buffer = ctypes.create_string_buffer(value)
    source = _DataBlob(len(value), ctypes.cast(source_buffer, ctypes.POINTER(ctypes.c_byte)))
    output = _DataBlob()
    if decrypt:
        transform = crypt32.CryptUnprotectData
        transform.argtypes = [
            ctypes.POINTER(_DataBlob), ctypes.POINTER(wintypes.LPWSTR),
            ctypes.POINTER(_DataBlob), wintypes.LPVOID, wintypes.LPVOID,
            wintypes.DWORD, ctypes.POINTER(_DataBlob),
        ]
    else:
        transform = crypt32.CryptProtectData
        transform.argtypes = [
            ctypes.POINTER(_DataBlob), wintypes.LPCWSTR, ctypes.POINTER(_DataBlob),
            wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(_DataBlob),
        ]
    transform.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel32.LocalFree.restype = wintypes.HLOCAL
    if decrypt:
        succeeded = transform(ctypes.byref(source), None, None, None, None, 0, ctypes.byref(output))
    else:
        succeeded = transform(ctypes.byref(source), "VoxGo authentication token", None,
                              None, None, 0, ctypes.byref(output))
    if not succeeded:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(output.pbData, output.cbData)
    finally:
        kernel32.LocalFree(output.pbData)


def protect_secret(value: str) -> str:
    """Return a versioned protected representation suitable for user_settings.json."""
    if not value:
        return ""
    raw = value.encode("utf-8")
    if os.name != "nt":
        return "plain:" + value
    return "dpapi:" + base64.b64encode(_dpapi_transform(raw, decrypt=False)).decode("ascii")


def unprotect_secret(value: str) -> str:
    if not isinstance(value, str) or not value:
        return ""
    if value.startswith("plain:"):
        return value[6:]
    if not value.startswith("dpapi:"):
        return value
    if os.name != "nt":
        raise RuntimeError("This saved authentication token can only be decrypted on Windows")
    encrypted = base64.b64decode(value[6:], validate=True)
    return _dpapi_transform(encrypted, decrypt=True).decode("utf-8")
