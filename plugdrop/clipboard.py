"""Puts files on the Windows clipboard, ready to paste in File Explorer or an editor."""

from __future__ import annotations

import ctypes
import struct
import time
from ctypes import wintypes

CF_HDROP = 15
MOVE = 2
MOVABLE = 0x2


def set_files(paths: list[str], owner: int = 0) -> None:
    """Offer files for pasting. File Explorer is asked to move them: when it copies, it gives the copy today's
    creation date, and when it moves, the file keeps its own."""
    user, kernel = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    user.OpenClipboard.argtypes = [wintypes.HWND]
    user.SetClipboardData.argtypes, user.SetClipboardData.restype = [wintypes.UINT, wintypes.HANDLE], wintypes.HANDLE
    kernel.GlobalAlloc.argtypes, kernel.GlobalAlloc.restype = [wintypes.UINT, ctypes.c_size_t], wintypes.HGLOBAL
    kernel.GlobalLock.argtypes, kernel.GlobalLock.restype = [wintypes.HGLOBAL], wintypes.LPVOID
    user.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
    kernel.GlobalUnlock.argtypes = kernel.GlobalFree.argtypes = [wintypes.HGLOBAL]

    # DROPFILES header (names start at byte 20, drop point unused, wide characters), then the names
    data = struct.pack("<IiiII", 20, 0, 0, 0, 1) + ("\0".join(paths) + "\0\0").encode("utf-16-le")

    def reserve(content: bytes):
        memory = kernel.GlobalAlloc(MOVABLE, len(content))
        if not memory:
            raise OSError("Windows could not reserve memory for the clipboard.")
        ctypes.memmove(kernel.GlobalLock(memory), content, len(content))
        kernel.GlobalUnlock(memory)
        return memory

    memory = reserve(data)
    for _ in range(20):  # another program may be using the clipboard right now
        if user.OpenClipboard(owner or None):
            break
        time.sleep(0.05)
    else:
        kernel.GlobalFree(memory)
        raise OSError("The clipboard is being used by another program. Try again.")
    try:
        user.EmptyClipboard()
        if not user.SetClipboardData(CF_HDROP, memory):  # on success the clipboard owns the memory
            kernel.GlobalFree(memory)
            raise OSError("Windows refused to put the files on the clipboard.")
        effect = reserve(struct.pack("<I", MOVE))
        if not user.SetClipboardData(user.RegisterClipboardFormatW("Preferred DropEffect"), effect):
            kernel.GlobalFree(effect)
    finally:
        user.CloseClipboard()
