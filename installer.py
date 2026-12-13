"""What PlugDrop-Setup.exe runs: installs or updates PlugDrop with one click, then opens it."""

import argparse
import ctypes
import subprocess
import sys
from pathlib import Path

from plugdrop import installation
from plugdrop.updates import clean_environment

RETRY_CANCEL_WARNING, RETRY = 0x5 | 0x30 | 0x40000, 4


def close_picture() -> None:
    try:
        import pyi_splash  # the "Installing" picture that is shown while the installer unpacks
        pyi_splash.close()
    except (ImportError, RuntimeError):
        pass


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--wait", type=int, default=0, help="process to wait for, when PlugDrop updates itself")
    parser.add_argument("--no-open", action="store_true", help="don't open PlugDrop afterwards")
    args = parser.parse_args()
    if args.wait:
        installation.wait_for_exit(args.wait)
    source = Path(getattr(sys, "_MEIPASS", Path(__file__).parent / "dist")) / installation.NAME
    try:
        while True:
            try:
                program = installation.install(source)
                break
            except installation.InUse:
                close_picture()
                answer = ctypes.windll.user32.MessageBoxW(None, "PlugDrop is open. Close it, then choose Retry.", "PlugDrop Setup", RETRY_CANCEL_WARNING)
                if answer != RETRY:
                    return
    except OSError as e:
        close_picture()
        ctypes.windll.user32.MessageBoxW(None, f"PlugDrop could not be installed.\n\n{e}", "PlugDrop Setup", 0x10 | 0x40000)
        sys.exit(1)
    if not args.no_open:
        subprocess.Popen([program], cwd=program.parent, env=clean_environment())
    close_picture()


if __name__ == "__main__":
    main()
