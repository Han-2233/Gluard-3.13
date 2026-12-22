"""Read one local Windows generic credential for the fixed Gluard LAN camera."""
import ctypes as ct
from ctypes import wintypes as wt
import sys

from rtsp_camera import HOST

TARGET = f"Gluard/RTSP/{HOST}:554/admin"
GENERIC = 1
LOCAL_MACHINE = 2  # Windows persists for this user on this computer only.


class Credential(ct.Structure):
    _fields_ = [
        ("Flags", wt.DWORD), ("Type", wt.DWORD), ("TargetName", wt.LPWSTR),
        ("Comment", wt.LPWSTR), ("LastWritten", wt.FILETIME),
        ("CredentialBlobSize", wt.DWORD), ("CredentialBlob", ct.c_void_p),
        ("Persist", wt.DWORD), ("AttributeCount", wt.DWORD),
        ("Attributes", ct.c_void_p), ("TargetAlias", wt.LPWSTR),
        ("UserName", wt.LPWSTR),
    ]


def load_password():
    if sys.platform != "win32":
        return None
    try:
        api = ct.WinDLL("Advapi32.dll", use_last_error=True)
        ptr = ct.POINTER(Credential)()
        api.CredReadW.argtypes = (wt.LPCWSTR, wt.DWORD, wt.DWORD, ct.POINTER(type(ptr)))
        api.CredReadW.restype = wt.BOOL
        api.CredFree.argtypes = (ct.c_void_p,)
        api.CredFree.restype = None
        if not api.CredReadW(TARGET, GENERIC, 0, ct.byref(ptr)):
            return None
        try:
            data = ptr.contents
            size = data.CredentialBlobSize
            if not data.CredentialBlob or not size or size % 2 or data.UserName != "admin":
                return None
            value = ct.wstring_at(data.CredentialBlob, size // 2)
            return value if "\x00" not in value else None
        finally:
            api.CredFree(ptr)
    except (OSError, UnicodeError, ValueError, AttributeError):
        return None


def save_password(password):
    if not password or "\x00" in password:
        raise ValueError("Invalid camera credential")
    api = ct.WinDLL("Advapi32.dll", use_last_error=True)
    api.CredWriteW.argtypes = (ct.POINTER(Credential), wt.DWORD)
    api.CredWriteW.restype = wt.BOOL
    buf = ct.create_unicode_buffer(password)
    try:
        data = Credential(Type=GENERIC, TargetName=TARGET, UserName="admin",
                          Persist=LOCAL_MACHINE, CredentialBlob=ct.addressof(buf),
                          CredentialBlobSize=ct.sizeof(buf)-ct.sizeof(ct.c_wchar))
        if not api.CredWriteW(ct.byref(data), 0):
            raise ct.WinError(ct.get_last_error())
    finally:
        ct.memset(ct.addressof(buf), 0, ct.sizeof(buf))
