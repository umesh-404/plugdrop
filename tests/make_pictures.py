"""Makes the pictures for the README from the simulated iPhone: `uv run python -m tests.make_pictures`.

Every photo in them is drawn by tests/fakephone.py, so no real library is ever shown.
"""

import asyncio
import base64
import http.server
import json
import re
import subprocess
import sys
import tempfile
import threading
import urllib.request
from pathlib import Path

import websockets

from plugdrop import __version__
from tests.run_interface import EDGE, ROOT, Page

OUT = ROOT / "docs"
NAV = "[...document.querySelectorAll('#nav button')].find(b => b.textContent.startsWith('%s')).click()"
PAUSE = "; await new Promise(r => setTimeout(r, 900))"

FRAME = """<!doctype html><meta charset="utf-8"><style>
@font-face {{ font-family: Inter; src: url(data:font/woff2;base64,{font}); font-weight: 100 900; }}
* {{ box-sizing: border-box; margin: 0; }}
body {{ width: {width}px; height: {height}px; font-family: Inter, sans-serif; background: {background}; overflow: hidden; position: relative; }}
.window {{ position: absolute; left: {x}px; top: {y}px; width: {w}px; border-radius: 12px; overflow: hidden; background: {bar}; box-shadow: 0 0 0 1px rgb(255 255 255 / .12), 0 30px 80px rgb(0 0 0 / .38); }}
.window header {{ height: 30px; display: flex; align-items: center; justify-content: flex-end; gap: 22px; padding: 0 16px; color: {ink}; font: 11px "Segoe UI"; }}
.window header i {{ width: 10px; height: 10px; border: 1px solid currentColor; opacity: .7; }}
.window header i:first-child {{ height: 0; border-width: 1px 0 0; }}
.window header i:last-child {{ border: 0; background: linear-gradient(45deg, transparent 46%, currentColor 46% 54%, transparent 54%), linear-gradient(-45deg, transparent 46%, currentColor 46% 54%, transparent 54%); }}
.window img {{ display: block; width: 100%; }}
{more}
</style>{body}"""

PHONE = """
h1 {{ position: absolute; left: 84px; top: 70px; font-size: 64px; letter-spacing: -.035em; color: #fff; }}
p {{ position: absolute; left: 88px; top: 150px; font-size: 23px; letter-spacing: -.01em; color: rgb(255 255 255 / .82); }}
.icon {{ position: absolute; right: 92px; top: 72px; width: 92px; border-radius: 21px; box-shadow: 0 10px 30px rgb(0 0 0 / .3); }}
.phone {{ position: absolute; right: 74px; bottom: -70px; width: 262px; height: 552px; border-radius: 50px; background: #050506; padding: 10px; box-shadow: 0 0 0 2px #5b5b61, 0 0 0 5px #242428, 0 30px 70px rgb(0 0 0 / .5); }}
.screen {{ position: relative; height: 100%; border-radius: 41px; overflow: hidden; background: #000; color: #fff; }}
.screen b {{ position: absolute; left: 18px; top: 50px; font-size: 24px; letter-spacing: -.03em; z-index: 1; text-shadow: 0 1px 8px rgb(0 0 0 / .5); }}
.island {{ position: absolute; left: 50%; top: 11px; translate: -50% 0; width: 78px; height: 23px; border-radius: 12px; background: #000; z-index: 2; }}
.grid {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 2px; }}
.grid img {{ width: 100%; aspect-ratio: 1; object-fit: cover; display: block; }}
"""


async def settle(page: Page) -> None:
    for _ in range(500):  # the sample photos are drawn the first time
        await asyncio.sleep(0.2)
        if await page.run("document.querySelectorAll('.album').length > 5 && !document.querySelector('#app').hidden"):
            return
    raise SystemExit("the app did not start")


async def main() -> None:
    OUT.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        folder = Path(tmp)
        notes = "## What's new\n- Albums open twice as fast\n- Folders can be sorted by date\n- Fixes a problem with very long file names"

        class Handler(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *args):
                super().__init__(*args, directory=tmp)

            def log_message(self, *args):
                pass

        site = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=site.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{site.server_port}/"
        major, minor, _ = map(int, __version__.split("."))
        newer = f"{major}.{minor + 1}.0"  # so that an update is offered
        name = f"PlugDrop-Setup-{newer}.exe"
        asset = {"name": name, "size": 1, "digest": "sha256:" + "0" * 64, "browser_download_url": base + name}
        (folder / "latest").write_text(json.dumps({"tag_name": f"v{newer}", "body": notes, "draft": False, "prerelease": False, "assets": [asset]}))
        app = subprocess.Popen([sys.executable, "-m", "plugdrop", "--demo", "--no-window", "--port", "0", "--updates", base + "latest"], cwd=ROOT, stdout=subprocess.PIPE, text=True)
        edge = subprocess.Popen([str(EDGE), "--headless=new", "--remote-debugging-port=0", f"--user-data-dir={tmp}/edge", "--no-first-run", "--disable-extensions",
                                 "--disable-sync", "--disable-features=msImplicitSignin,msEdgeWelcomePage", "--allow-file-access-from-files", "about:blank"],
                                stderr=subprocess.PIPE, text=True)
        try:
            url = app.stdout.readline().strip()
            port = next(m[1] for line in edge.stderr if (m := re.search(r"ws://127\.0\.0\.1:(\d+)", line)))
            tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json"))
            async with websockets.connect(next(t for t in tabs if t["type"] == "page")["webSocketDebuggerUrl"], max_size=None) as socket:
                page = Page(socket)
                await page.send("Runtime.enable")

                async def size(width, height, scale=2):
                    await page.send("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=scale, mobile=False)

                async def look(theme):
                    await page.send("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": theme}])

                await size(1240, 780)
                await look("dark")
                await page.send("Page.navigate", url=url)
                await settle(page)
                await page.run("localStorage.setItem('cable-hint-closed', 'true'); localStorage.setItem('zoom', '150'); location.reload()")
                await asyncio.sleep(2)
                await settle(page)
                shots = {}

                async def shot(name, code):
                    await page.run(code + PAUSE)
                    shots[name] = folder / f"{name}.png"
                    await page.shot(shots[name])

                await page.run(NAV % "All photos" + PAUSE)
                await shot("update", "if (!document.querySelector('#update').open) document.querySelector('#new-version').click()")
                await page.run("document.querySelector('#update-later').click(); document.querySelector('#new-version').style.display = 'none'" + PAUSE)
                await shot("photos", NAV % "All photos")
                await shot("albums", NAV % "Albums")
                await shot("select", NAV % "All photos" + PAUSE + "; document.querySelector('#select').click(); for (const n of [1, 2, 3, 7, 8, 9]) document.querySelector(`.tile > button[data-n=\"${n}\"]`).click()")
                await shot("copy", "document.querySelector('#selection .primary').click(); document.querySelector('#dest').value = 'D:\\\\Photos\\\\iPhone'; await new Promise(r => setTimeout(r, 900)); document.querySelector('#space').textContent = 'About 28 MB. D: has 512 GB free.'")
                await page.run("document.querySelector('#cancel').click(); document.querySelector('#select').click()" + PAUSE)
                await shot("viewer", "document.querySelector('.tile > button[data-n=\"12\"]').click()" + PAUSE + "; if (!document.querySelector('.info')) document.querySelector('[name=details]').click()")
                await page.run("document.querySelector('[name=close]').click()" + PAUSE)
                await shot("files", NAV % "On My iPhone")
                await shot("storage", NAV % "Storage")
                await shot("dates", NAV % "All photos" + PAUSE + "; document.querySelector('#dates').click(); for (const [n, d] of [['from', '2025-04-01'], ['to', '2025-05-15']]) { const f = document.querySelector('#' + n); f.value = d; f.dispatchEvent(new Event('change')); }")
                await page.run("document.querySelector('#when').hidePopover();" + NAV % "iPhone Screen" + PAUSE + "; document.querySelector('.setup .primary')?.click()")
                for _ in range(100):
                    await asyncio.sleep(0.2)
                    if await page.run("!!document.querySelector('.device.ready')"):
                        break
                await shot("screen", "document.activeElement.blur(); await new Promise(r => setTimeout(r, 1200))")
                await page.run("document.querySelector('#actions').lastElementChild.click()")
                await look("light")
                await shot("light", NAV % "Albums")
                await look("dark")
                await page.run(NAV % "All photos" + PAUSE)
                thumbs = await page.run("""await (async () => {
                  const ids = [...document.querySelectorAll('.tile')].slice(0, 24).map(t => t.dataset.id), out = [];
                  for (const id of ids) { const b = await (await fetch(`/api/thumb/${id}`)).blob(); out.push(await new Promise(r => { const f = new FileReader(); f.onload = () => r(f.result); f.readAsDataURL(b); })); }
                  return out; })()""")

                # put them in a window, on a background
                font = base64.b64encode((ROOT / "plugdrop/web/inter.woff2").read_bytes()).decode()
                icon = base64.b64encode((ROOT / "plugdrop/web/icon.svg").read_bytes()).decode()
                blue = "radial-gradient(120% 130% at 12% 0%, #2f8bff 0%, #0b5bd3 42%, #0a2f7a 100%)"
                soft = {"dark": "linear-gradient(135deg, #31343d, #15171c)", "light": "linear-gradient(135deg, #dfe9f7, #b9cdea)"}

                async def compose(name, width, height, x, y, w, background, picture, more="", extra="", light=False):
                    data = base64.b64encode(picture.read_bytes()).decode()
                    body = f'{extra}<div class="window"><header><i></i><i></i><i></i></header><img src="data:image/png;base64,{data}"></div>'
                    html = FRAME.format(font=font, width=width, height=height, x=x, y=y, w=w, background=background, more=more,
                                        bar="#fff" if light else "#1c1c1e", ink="#333" if light else "#ddd", body=body)
                    target = folder / "frame.html"
                    target.write_text(html, "utf-8")
                    await size(width, height, 1.5)
                    await page.send("Page.navigate", url=target.as_uri())
                    await asyncio.sleep(0.4)
                    await page.run("await document.fonts.ready; await Promise.all([...document.images].map(i => i.decode()))")
                    data = await page.send("Page.captureScreenshot", format="webp", quality=88)
                    (OUT / f"{name}.webp").write_bytes(base64.b64decode(data["data"]))

                grid = "".join(f'<img src="{t}">' for t in thumbs)
                hero = (f'<h1>PlugDrop</h1><p>Your iPhone’s real albums and files on Windows, over a cable.</p><img class="icon" src="data:image/svg+xml;base64,{icon}">')
                phone = f'<div class="phone"><div class="screen"><div class="island"></div><b>Library</b><div class="grid">{grid}</div></div></div>'
                await compose("hero", 1280, 760, 84, 222, 880, blue, shots["photos"], PHONE.format(), hero + phone)
                for name in ("albums", "select", "dates", "copy", "viewer", "files", "storage", "screen", "update"):
                    await compose(name, 1280, 850, 60, 40, 1160, soft["dark"], shots[name])
                await compose("light", 1280, 850, 60, 40, 1160, soft["light"], shots["light"], light=True)
                print({f.name: f"{f.stat().st_size // 1024} KB" for f in sorted(OUT.glob("*.webp"))}, page.problems)
        finally:
            edge.kill()
            app.kill()
            site.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
