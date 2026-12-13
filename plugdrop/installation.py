"""Installing, updating and removing PlugDrop for the current Windows user. No administrator rights needed."""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import time
import winreg
from ctypes import byref, c_int, c_void_p, c_wchar_p
from pathlib import Path

from . import __version__
from .folderdialog import _call, _guid, _release

NAME = "PlugDrop"
PROGRAMS = Path(os.environ["LOCALAPPDATA"], "Programs")
DATA = Path(os.environ["LOCALAPPDATA"], NAME)
REGISTRY = rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{NAME}"
START_MENU, DESKTOP = "a77f5d77-2e2b-44c3-a6a2-aba601054a51", "b4bfcc3a-db2c-424c-b029-7fe99a87c641"
NO_WINDOW = 0x08000000


class InUse(Exception):
    """PlugDrop is open, so its files can't be replaced."""


def install(source: Path, target: Path | None = None) -> Path:
    """Put the program from `source` in its place, replacing an older version. Returns the program file."""
    target = target or PROGRAMS / NAME
    target.parent.mkdir(parents=True, exist_ok=True)
    new, old = target.with_name(f"{NAME}.new"), target.with_name(f"{NAME}.old")
    for leftover in (new, old):
        shutil.rmtree(leftover, ignore_errors=True)
    updating = target.exists()
    shutil.copytree(source, new)
    # Whole folders are swapped, so whatever goes wrong there is always one complete version.
    if updating:
        try:
            target.rename(old)
        except OSError as e:
            shutil.rmtree(new, ignore_errors=True)
            raise InUse from e
    try:
        new.rename(target)
    except OSError:
        if updating:
            old.rename(target)
        raise
    shutil.rmtree(old, ignore_errors=True)

    program = target / f"{NAME}.exe"
    for folder in (START_MENU, DESKTOP):
        link = shortcut(folder)
        if not updating or link.exists() or folder == START_MENU:  # a deleted desktop shortcut stays deleted
            make_shortcut(link, program)
    register(target, program)
    return program


def wait_for_exit(pid: int, seconds: float = 60) -> None:
    kernel = ctypes.windll.kernel32
    kernel.OpenProcess.restype = c_void_p
    if process := kernel.OpenProcess(0x00100000, False, pid):  # SYNCHRONIZE
        kernel.WaitForSingleObject(c_void_p(process), int(seconds * 1000))
        kernel.CloseHandle(c_void_p(process))
        time.sleep(0.5)  # Windows lets go of the files a moment later


def uninstall(target: Path) -> None:
    """Remove everything but the photos and files that were copied. Called by the installed program itself."""
    for folder in (START_MENU, DESKTOP):
        shortcut(folder).unlink(missing_ok=True)
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, REGISTRY)
    except OSError:
        pass
    shutil.rmtree(DATA, ignore_errors=True)
    if target.name == NAME and (target / f"{NAME}.exe").is_file():  # never anything but the program's own folder
        # A running program can't delete itself, so Windows does it a moment after it has closed.
        subprocess.Popen(f'cmd /c ping -n 4 127.0.0.1 >nul & rmdir /s /q "{target}"', cwd=os.environ["TEMP"], creationflags=NO_WINDOW)


def register(target: Path, program: Path) -> None:
    """List the program under Settings, Apps, where it can also be uninstalled."""
    size = sum(f.stat().st_size for f in target.rglob("*") if f.is_file()) // 1024
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, REGISTRY) as key:
        for name, value in {
            "DisplayName": NAME, "DisplayVersion": __version__, "Publisher": "umesh-404", "DisplayIcon": str(program),
            "InstallLocation": str(target), "UninstallString": f'"{program}" --uninstall',
            "URLInfoAbout": "https://github.com/umesh-404/plugdrop",
        }.items():
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)
        for name, value in {"EstimatedSize": size, "NoModify": 1, "NoRepair": 1}.items():
            winreg.SetValueEx(key, name, 0, winreg.REG_DWORD, value)


def shortcut(folder: str) -> Path:
    path = c_wchar_p()
    ctypes.OleDLL("shell32").SHGetKnownFolderPath(_guid(folder), 0, None, byref(path))
    try:
        return Path(path.value, f"{NAME}.lnk")
    finally:
        ctypes.windll.ole32.CoTaskMemFree(path)


def make_shortcut(link: Path, program: Path) -> None:
    ole = ctypes.OleDLL("ole32")
    ole.CoInitialize(None)
    shell_link, file = c_void_p(), c_void_p()
    try:
        ole.CoCreateInstance(_guid("00021401-0000-0000-c000-000000000046"), None, 1, _guid("000214f9-0000-0000-c000-000000000046"), byref(shell_link))
        _call(shell_link, 20, str(program), types=(c_wchar_p,))  # SetPath
        _call(shell_link, 9, str(program.parent), types=(c_wchar_p,))  # SetWorkingDirectory
        _call(shell_link, 7, "iPhone albums and files over USB", types=(c_wchar_p,))  # SetDescription
        _call(shell_link, 0, _guid("0000010b-0000-0000-c000-000000000046"), byref(file), types=(c_void_p, c_void_p))  # IPersistFile
        _call(file, 6, str(link), 1, types=(c_wchar_p, c_int))  # Save
    finally:
        _release(file)
        _release(shell_link)
        ole.CoUninitialize()
