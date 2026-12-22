"""A new folder that other accounts cannot open, whatever the folder above it admits."""

from __future__ import annotations

import ctypes
import secrets
import sys
import tempfile
from pathlib import Path

# Protected, so nothing is inherited from the folder above. Full control, passed on to what is made
# inside, for the system, administrators and the owner.
_SDDL = "D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;OW)"
_SDDL_REVISION_1 = 1
_ERROR_ALREADY_EXISTS = 183
_NAMES_TRIED = 100


class _SecurityAttributes(ctypes.Structure):
    _fields_ = (
        ("length", ctypes.c_uint32),
        ("descriptor", ctypes.c_void_p),
        ("inherit_handle", ctypes.c_int),
    )


def make_private_dir(prefix: str, base: Path) -> Path:
    """Make a folder with a fresh name under `base`.

    On Windows the permissions are given here: CPython ignores the 0o700 of `mkdtemp` there before
    3.11.10, and the folder would admit whoever `base` admits."""
    if sys.platform != "win32":
        return Path(tempfile.mkdtemp(prefix=prefix, dir=base))
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    convert = advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p,
    ]
    kernel32.CreateDirectoryW.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(_SecurityAttributes)]
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    descriptor = ctypes.c_void_p()
    if not convert(_SDDL, _SDDL_REVISION_1, ctypes.byref(descriptor), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        attributes = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), descriptor, False)
        for _ in range(_NAMES_TRIED):
            folder = base / f"{prefix}{secrets.token_hex(4)}"
            if kernel32.CreateDirectoryW(str(folder), ctypes.byref(attributes)):
                return folder
            error = ctypes.get_last_error()
            if error != _ERROR_ALREADY_EXISTS:
                raise OSError(0, ctypes.FormatError(error), str(folder), error)
        raise FileExistsError(f"no unused folder name under {base}")
    finally:
        kernel32.LocalFree(descriptor)
