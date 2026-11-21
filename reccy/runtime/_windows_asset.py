"""Handle-relative Windows equivalent of opening beneath a directory fd."""

import ctypes
import errno
import msvcrt
import os
import stat
import sys
from contextlib import ExitStack
from ctypes import wintypes
from pathlib import Path
from typing import BinaryIO

if sys.platform != 'win32':
    raise ImportError('Windows asset handles require Windows')


def open_file_beneath(root: Path, parts: list[str]) -> BinaryIO:
    if any(':' in p or '\0' in p or p.endswith(('.', ' ')) for p in parts):
        raise OSError(errno.EINVAL, 'Invalid Windows asset path component')

    with ExitStack() as directories:
        # The host selects the root, so links in its path are allowed.
        parent = _kernel.CreateFileW(
            str(root.resolve()),
            _DIRECTORY_ACCESS,
            _SHARE_ALL,
            None,
            _OPEN_EXISTING,
            _BACKUP_SEMANTICS,
            None,
        )
        if parent == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        directories.callback(_kernel.CloseHandle, parent)
        if not _attributes(parent) & stat.FILE_ATTRIBUTE_DIRECTORY:
            raise NotADirectoryError(errno.ENOTDIR, 'Asset root is not a directory')
        for part in parts[:-1]:
            parent = _open_child(parent, part, directory=True)
            directories.callback(_kernel.CloseHandle, parent)
        child = _open_child(parent, parts[-1], directory=False)
        try:
            descriptor = msvcrt.open_osfhandle(child, os.O_RDONLY | os.O_BINARY)
        except OSError:
            _kernel.CloseHandle(child)
            raise
        try:
            return os.fdopen(descriptor, 'rb')
        except OSError:
            os.close(descriptor)
            raise


class _UnicodeString(ctypes.Structure):
    _fields_ = [
        ('length', wintypes.USHORT),
        ('maximum_length', wintypes.USHORT),
        ('buffer', ctypes.c_void_p),
    ]


class _ObjectAttributes(ctypes.Structure):
    _fields_ = [
        ('length', wintypes.ULONG),
        ('root', wintypes.HANDLE),
        ('name', ctypes.POINTER(_UnicodeString)),
        ('attributes', wintypes.ULONG),
        ('security_descriptor', ctypes.c_void_p),
        ('security_quality', ctypes.c_void_p),
    ]


class _IoStatusBlock(ctypes.Structure):
    _fields_ = [('status_or_pointer', ctypes.c_void_p), ('info', ctypes.c_size_t)]


def _attributes(handle: int) -> int:
    # FILE_ATTRIBUTE_TAG_INFO holds two DWORDs, attributes followed by tag.
    result = (wintypes.DWORD * 2)()
    if not _kernel.GetFileInformationByHandleEx(
        handle, _FILE_ATTRIBUTE_TAG_INFO, result, ctypes.sizeof(result)
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    return result[0]


def _open_child(parent: int, part: str, *, directory: bool) -> int:
    encoded = part.encode('utf-16-le', errors='surrogatepass')
    if len(encoded) > 65534:
        raise OSError(errno.ENAMETOOLONG, 'Asset path component is too long')
    buffer = ctypes.create_string_buffer(encoded)
    name = _UnicodeString(len(encoded), len(encoded), ctypes.addressof(buffer))
    attributes = _ObjectAttributes(
        ctypes.sizeof(_ObjectAttributes),
        parent,
        ctypes.pointer(name),
        _CASE_INSENSITIVE,
        None,
        None,
    )
    handle = wintypes.HANDLE()
    status = _nt.NtCreateFile(
        ctypes.byref(handle),
        _DIRECTORY_ACCESS if directory else _FILE_GENERIC_READ,
        ctypes.byref(attributes),
        ctypes.byref(_IoStatusBlock()),
        None,
        0,
        _SHARE_ALL,
        _FILE_OPEN,
        _OPEN_REPARSE_POINT
        | _SYNCHRONOUS_IO
        | (_DIRECTORY_FILE if directory else _NON_DIRECTORY_FILE),
        None,
        0,
    )
    if status < 0:
        raise ctypes.WinError(_nt.RtlNtStatusToDosError(status))
    child = handle.value
    assert child is not None
    try:
        if _attributes(child) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise OSError(errno.ELOOP, 'Asset path contains a reparse point')
        if not directory and _kernel.GetFileType(child) != _FILE_TYPE_DISK:
            raise OSError(errno.EINVAL, 'Asset is not a regular file')
    except OSError:
        _kernel.CloseHandle(child)
        raise
    return child


_CASE_INSENSITIVE = 0x40
_SYNCHRONOUS_IO = 0x20
_DIRECTORY_FILE = 0x1
_NON_DIRECTORY_FILE = 0x40
_OPEN_REPARSE_POINT = 0x00200000
_BACKUP_SEMANTICS = 0x02000000
_DIRECTORY_ACCESS = 0x001000A0  # SYNCHRONIZE | FILE_READ_ATTRIBUTES | FILE_TRAVERSE
_FILE_GENERIC_READ = 0x00120089  # Expanded access mask, including SYNCHRONIZE
_SHARE_ALL = 7  # FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE
_OPEN_EXISTING = 3
_FILE_OPEN = 1
_FILE_TYPE_DISK = 1
_FILE_ATTRIBUTE_TAG_INFO = 9

_kernel = ctypes.WinDLL('kernel32', use_last_error=True)
_kernel.CreateFileW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.c_void_p,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.HANDLE,
]
_kernel.CreateFileW.restype = wintypes.HANDLE
_kernel.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel.CloseHandle.restype = wintypes.BOOL
_kernel.GetFileInformationByHandleEx.argtypes = [
    wintypes.HANDLE,
    ctypes.c_int,
    ctypes.c_void_p,
    wintypes.DWORD,
]
_kernel.GetFileInformationByHandleEx.restype = wintypes.BOOL
_kernel.GetFileType.argtypes = [wintypes.HANDLE]
_kernel.GetFileType.restype = wintypes.DWORD

_nt = ctypes.WinDLL('ntdll')
_nt.NtCreateFile.argtypes = [
    ctypes.POINTER(wintypes.HANDLE),
    wintypes.ULONG,
    ctypes.POINTER(_ObjectAttributes),
    ctypes.POINTER(_IoStatusBlock),
    ctypes.c_void_p,
    wintypes.ULONG,
    wintypes.ULONG,
    wintypes.ULONG,
    wintypes.ULONG,
    ctypes.c_void_p,
    wintypes.ULONG,
]
_nt.NtCreateFile.restype = wintypes.LONG
_nt.RtlNtStatusToDosError.argtypes = [wintypes.LONG]
_nt.RtlNtStatusToDosError.restype = wintypes.ULONG
