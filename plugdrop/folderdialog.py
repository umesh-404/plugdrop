"""The standard Windows folder chooser (IFileOpenDialog), called directly."""

from __future__ import annotations

import ctypes
import uuid
from ctypes import HRESULT, POINTER, byref, c_int, c_uint, c_void_p, c_wchar_p

FILE_OPEN_DIALOG = "dc1c5a9c-e88a-4dde-a5a1-60f82a20aef7"
I_FILE_OPEN_DIALOG = "d57c7288-d4ad-4768-be02-9d969532d960"
I_SHELL_ITEM = "43826d1e-e718-42ee-bc55-a1e261c37bfe"
CANCELLED = 0x800704C7
PICK_FOLDERS, REAL_FOLDERS_ONLY = 0x20, 0x40
FILE_SYSTEM_PATH = 0x80058000

# positions in the COM method tables
RELEASE, SHOW, SET_OPTIONS, GET_OPTIONS, SET_FOLDER, SET_TITLE, GET_RESULT = 2, 3, 9, 10, 12, 17, 20
GET_DISPLAY_NAME = 5


def _guid(text: str):
    return (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(text).bytes_le)


def _call(obj: c_void_p, position: int, *args, types=()):
    table = ctypes.cast(obj, POINTER(POINTER(c_void_p))).contents
    return ctypes.WINFUNCTYPE(HRESULT, c_void_p, *types)(table[position])(obj, *args)


def _release(obj: c_void_p) -> None:
    if obj:
        table = ctypes.cast(obj, POINTER(POINTER(c_void_p))).contents
        ctypes.WINFUNCTYPE(c_uint, c_void_p)(table[RELEASE])(obj)


def choose_folder(owner: int, start: str, title: str) -> str:
    """Show the dialog and return the chosen folder, or "" if it was cancelled. Call from a worker thread."""
    ole, shell = ctypes.OleDLL("ole32"), ctypes.OleDLL("shell32")
    ole.CoInitializeEx(None, 2)  # dialogs need a single-threaded apartment
    dialog, folder, chosen = c_void_p(), c_void_p(), c_void_p()
    try:
        ole.CoCreateInstance(_guid(FILE_OPEN_DIALOG), None, 1, _guid(I_FILE_OPEN_DIALOG), byref(dialog))
        options = c_uint()
        _call(dialog, GET_OPTIONS, byref(options), types=(c_void_p,))
        _call(dialog, SET_OPTIONS, options.value | PICK_FOLDERS | REAL_FOLDERS_ONLY, types=(c_uint,))
        _call(dialog, SET_TITLE, title, types=(c_wchar_p,))
        try:
            shell.SHCreateItemFromParsingName(c_wchar_p(start), None, _guid(I_SHELL_ITEM), byref(folder))
            _call(dialog, SET_FOLDER, folder, types=(c_void_p,))
        except OSError:
            pass  # the starting folder doesn't exist; Windows picks one
        try:
            _call(dialog, SHOW, owner, types=(c_void_p,))
        except OSError as e:
            if e.winerror & 0xFFFFFFFF == CANCELLED:
                return ""
            raise
        _call(dialog, GET_RESULT, byref(chosen), types=(c_void_p,))
        path = c_wchar_p()
        _call(chosen, GET_DISPLAY_NAME, c_int(FILE_SYSTEM_PATH - (1 << 32)), byref(path), types=(c_int, c_void_p))
        result = path.value or ""
        ctypes.windll.ole32.CoTaskMemFree(path)
        return result
    finally:
        for obj in (chosen, folder, dialog):
            _release(obj)
        ole.CoUninitialize()
