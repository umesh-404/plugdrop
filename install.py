"""Install the program you just built for the current Windows user: uv run python install.py"""

import sys
from pathlib import Path

from plugdrop import installation

source = Path(__file__).parent / "dist" / installation.NAME
if not source.exists():
    sys.exit("Build it first: uv run python build.py")
try:
    print("Installed:", installation.install(source))
except installation.InUse:
    sys.exit("PlugDrop is open. Close it, then run this again.")
