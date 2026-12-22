"""Build the program and its installer: `uv run python build.py` makes dist/PlugDrop and dist/PlugDrop-Setup-x.y.z.exe."""

import importlib.metadata
import subprocess
import tempfile
from pathlib import Path

import PyInstaller.__main__
import pytun_pmd3
from PIL import Image, ImageDraw, ImageFont

from plugdrop import __version__

ROOT = Path(__file__).parent
VERSION = ROOT / "build" / "version.txt"


def version_file(what: str) -> str:
    """Windows shows these under Properties, Details."""
    VERSION.parent.mkdir(exist_ok=True)
    numbers = (*map(int, __version__.split(".")), 0)
    texts = {"CompanyName": "umesh-404", "FileDescription": what, "FileVersion": __version__, "ProductName": "PlugDrop",
             "ProductVersion": __version__, "LegalCopyright": "GPL-3.0-or-later"}
    strings = ", ".join(f"StringStruct({k!r}, {v!r})" for k, v in texts.items())
    VERSION.write_text(f"VSVersionInfo(ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}), kids=["
                       f"StringFileInfo([StringTable('040904B0', [{strings}])]), VarFileInfo([VarStruct('Translation', [1033, 1200])])])", "utf-8")
    return str(VERSION)


def picture(folder: str) -> str:
    """Shown while the installer unpacks."""
    im = Image.new("RGB", (420, 150), "#1c1c1e")
    icon = Image.open(ROOT / "plugdrop/web/icon.ico").convert("RGBA").resize((72, 72), Image.LANCZOS)
    im.paste(icon, (34, 39), icon)
    draw = ImageDraw.Draw(im)
    draw.text((130, 44), "Installing PlugDrop", font=ImageFont.truetype("segoeuib.ttf", 24), fill="#fff")
    draw.text((130, 82), "It opens by itself in a moment.", font=ImageFont.truetype("segoeui.ttf", 16), fill="#a1a1a8")
    path = Path(folder, "installing.png")
    im.save(path)
    return str(path)


def notices() -> None:
    """The licences of everything that is inside the program, next to it."""
    out = ["PlugDrop contains the following software. Its own licence is in LICENSE.txt.\n"]
    for d in sorted(importlib.metadata.distributions(), key=lambda d: d.metadata["Name"].lower()):
        kind = d.metadata.get("License-Expression") or next((c.split("::")[-1].strip() for c in d.metadata.get_all("Classifier") or [] if c.startswith("License ::")), "")
        texts = [f for f in d.files or [] if f.name.upper().startswith(("LICEN", "COPYING", "NOTICE"))]
        out.append(f"{'=' * 100}\n{d.metadata['Name']} {d.version}  {kind}\n{d.metadata.get('Home-page') or ''}\n")
        out += [f.locate().read_text("utf-8", "replace") for f in texts if f.locate().is_file()]
    (ROOT / "dist/PlugDrop/THIRD-PARTY-LICENSES.txt").write_text("\n".join(out), "utf-8")
    (ROOT / "dist/PlugDrop/LICENSE.txt").write_bytes((ROOT / "LICENSE").read_bytes())


common = ["--noconfirm", "--clean", "--windowed", f"--specpath={ROOT / 'build'}"]
PyInstaller.__main__.run([
    "launch.py", "--name=PlugDrop", *common, f"--version-file={version_file('PlugDrop')}", f"--icon={ROOT / 'plugdrop/web/icon.ico'}",
    f"--add-data={ROOT / 'plugdrop/web'};plugdrop/web", "--collect-data=pymobiledevice3", "--copy-metadata=pymobiledevice3", "--copy-metadata=pyimg4",
    # loaded with the private network to the iPhone, for its screen
    f"--add-binary={Path(pytun_pmd3.__file__).parent / 'wintun/bin/amd64/wintun.dll'};pytun_pmd3/wintun/bin/amd64",
    "--exclude-module=tkinter", "--exclude-module=pytest", "--exclude-module=tests",
    # only used by pymobiledevice3's command line
    "--exclude-module=jedi", "--exclude-module=parso", "--exclude-module=IPython", "--exclude-module=matplotlib",
])
notices()
with tempfile.TemporaryDirectory() as folder:
    result = Path(folder, "check.txt")
    subprocess.run([ROOT / "dist/PlugDrop/PlugDrop.exe", "--check", result], timeout=60, check=True)
    if problem := result.read_text("utf-8"):
        raise SystemExit(f"something is missing in the program:\n{problem}")
with tempfile.TemporaryDirectory() as folder:
    PyInstaller.__main__.run([
        "installer.py", f"--name=PlugDrop-Setup-{__version__}", "--onefile", *common, f"--version-file={version_file('PlugDrop Setup')}",
        f"--icon={ROOT / 'plugdrop/web/icon.ico'}", f"--add-data={ROOT / 'dist/PlugDrop'};PlugDrop", f"--splash={picture(folder)}", "--exclude-module=tkinter",
    ])
