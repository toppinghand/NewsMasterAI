"""当前 Windows 用户的通用凭据；每个数据目录使用独立目标名称。"""

import ctypes
from ctypes import wintypes
import hashlib
import json
from pathlib import Path

from . import db

CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2  # 当前用户可跨登录使用，不漫游到其他机器。
ERROR_NOT_FOUND = 1168


class Credential(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", wintypes.FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.c_void_p),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


api = ctypes.WinDLL("Advapi32.dll", use_last_error=True)
api.CredReadW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.POINTER(ctypes.POINTER(Credential)),
]
api.CredReadW.restype = wintypes.BOOL
api.CredWriteW.argtypes = [ctypes.POINTER(Credential), wintypes.DWORD]
api.CredWriteW.restype = wintypes.BOOL
api.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
api.CredDeleteW.restype = wintypes.BOOL
api.CredFree.argtypes = [ctypes.c_void_p]
api.CredFree.restype = None


def target(service):
    scope = str(Path(db.DATA_DIR).resolve()).casefold().encode()
    return "NewsMasterAI/" + hashlib.sha256(scope).hexdigest()[:32] + "/" + service


def read(service):
    pointer = ctypes.POINTER(Credential)()
    if not api.CredReadW(target(service), CRED_TYPE_GENERIC, 0, ctypes.byref(pointer)):
        code = ctypes.get_last_error()
        if code == ERROR_NOT_FOUND:
            return None
        raise OSError(code, "无法读取当前 Windows 用户的凭据管理器")
    try:
        entry = pointer.contents
        return json.loads(
            ctypes.string_at(entry.CredentialBlob, entry.CredentialBlobSize)
        )
    finally:
        api.CredFree(pointer)


def write(service, payload):
    blob = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    if len(blob) > 2560:
        raise ValueError("凭据超过 Windows 存储长度限制")
    buf = ctypes.create_string_buffer(blob)
    entry = Credential()
    entry.Type = CRED_TYPE_GENERIC
    entry.TargetName = target(service)
    entry.UserName = "NewsMasterAI"
    entry.CredentialBlobSize = len(blob)
    entry.CredentialBlob = ctypes.cast(buf, ctypes.c_void_p)
    entry.Persist = CRED_PERSIST_LOCAL_MACHINE
    try:
        if not api.CredWriteW(ctypes.byref(entry), 0):
            raise OSError(ctypes.get_last_error(), "无法保存当前 Windows 用户的凭据")
    finally:
        ctypes.memset(buf, 0, len(buf))


def remove(service):
    if not api.CredDeleteW(target(service), CRED_TYPE_GENERIC, 0):
        code = ctypes.get_last_error()
        if code != ERROR_NOT_FOUND:
            raise OSError(code, "无法删除当前 Windows 用户的凭据")
