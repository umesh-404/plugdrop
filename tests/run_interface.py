"""Run interface.js in a hidden Edge against the simulated iPhone: `uv run python -m tests.run_interface`.

With --shots <folder> it also saves pictures of the main screens.
"""

import asyncio
import base64
import itertools
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

import websockets

ROOT = Path(__file__).parent.parent
EDGE = Path(os.environ["ProgramFiles(x86)"], "Microsoft/Edge/Application/msedge.exe")


class Page:
    def __init__(self, socket):
        self.socket, self.ids, self.problems = socket, itertools.count(1), []

    async def send(self, method, **params):
        number = next(self.ids)
        await self.socket.send(json.dumps({"id": number, "method": method, "params": params}))
        while True:
            message = json.loads(await self.socket.recv())
            if message.get("method") == "Runtime.exceptionThrown":
                self.problems.append(message["params"]["exceptionDetails"].get("exception", {}).get("description", "error"))
            if message.get("id") == number:
                if "error" in message:
                    raise RuntimeError(message["error"])
                return message["result"]

    async def run(self, code):
        result = await self.send("Runtime.evaluate", expression=code, awaitPromise=True, returnByValue=True, replMode=True)
        if "exceptionDetails" in result:
            raise RuntimeError("\n".join([result["exceptionDetails"]["exception"]["description"], "earlier:", *self.problems]))
        return result["result"].get("value")

    async def shot(self, path):
        data = await self.send("Page.captureScreenshot", format="png")
        Path(path).write_bytes(base64.b64decode(data["data"]))


async def main() -> int:
    shots = Path(sys.argv[sys.argv.index("--shots") + 1]) if "--shots" in sys.argv else None
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
        app = subprocess.Popen([sys.executable, "-m", "plugdrop", "--demo", "--no-window", "--port", "0"], cwd=ROOT, stdout=subprocess.PIPE, text=True)
        edge = subprocess.Popen([str(EDGE), "--headless=new", "--remote-debugging-port=0", f"--user-data-dir={temporary}/edge", "--no-first-run",
                                 "--disable-extensions", "--disable-sync", "--disable-features=msImplicitSignin,msEdgeWelcomePage",  # nothing of the user's
                                 "--window-size=1320,900", "about:blank"], stderr=subprocess.PIPE, text=True)
        try:
            url = app.stdout.readline().strip()
            port = next(m[1] for line in edge.stderr if (m := re.search(r"ws://127\.0\.0\.1:(\d+)", line)))
            tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json"))
            async with websockets.connect(next(t for t in tabs if t["type"] == "page")["webSocketDebuggerUrl"], max_size=None) as socket:
                page = Page(socket)
                await page.send("Runtime.enable")
                await page.send("Emulation.setDeviceMetricsOverride", width=1320, height=860, deviceScaleFactor=1, mobile=False)
                await page.send("Page.navigate", url=url)
                for _ in range(200):
                    await asyncio.sleep(0.3)
                    if await page.run("document.querySelectorAll('.album').length"):
                        break
                await page.run(f"window.DEST = {json.dumps(str(Path(temporary, 'copies')))}")
                if shots:
                    await pictures(page, shots)
                result = await page.run((ROOT / "tests/interface.js").read_text("utf-8"))
                result["failed"] += await with_a_real_mouse(page) + await replug(page)
                result["frames per second while scrolling"] = await page.run(SCROLL)
                result["errors"] = page.problems
                print(json.dumps(result, indent=2, ensure_ascii=False))
                return bool(result["failed"] or page.problems)
        finally:
            edge.kill()
            app.kill()


SCROLL = """await (async () => {
  [...document.querySelectorAll('#nav button')].find(b => b.textContent.startsWith('All photos')).click();
  const s = document.querySelector('#scroll'), t = performance.now(); let n = 0, worst = 0, last = t;
  while (performance.now() - t < 2000) { s.scrollTop = (s.scrollTop + 60) % (s.scrollHeight - s.clientHeight); const now = await new Promise(requestAnimationFrame); worst = Math.max(worst, now - last); last = now; n++; }
  return `${Math.round(n / 2)} (slowest frame ${Math.round(worst)} ms)`;
})()"""


async def with_a_real_mouse(page: Page) -> list[str]:
    """Pointer events made by a script never start the browser's own dragging, so these are sent like a mouse's."""
    failed = []

    async def mouse(kind, x, y, buttons=0, clicks=0):
        await page.send("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left" if buttons or clicks else "none", buttons=buttons, clickCount=clicks)

    async def drag(x, y, x2, y2, steps=12):
        await mouse("mouseMoved", x, y)
        await mouse("mousePressed", x, y, 1, 1)
        for n in range(1, steps + 1):
            await mouse("mouseMoved", x + (x2 - x) * n / steps, y + (y2 - y) * n / steps, 1)
            await asyncio.sleep(0.015)
        await mouse("mouseReleased", x2, y2, 0, 1)
        await asyncio.sleep(0.15)

    async def click(x, y, clicks=1):
        for n in range(1, clicks + 1):
            await mouse("mousePressed", x, y, 1, n)
            await mouse("mouseReleased", x, y, 0, n)

    async def check(name, code, wanted=True):
        seen = await page.run(code)
        if seen != wanted:
            failed.append(f"{name}: {seen}")

    nav = "[...document.querySelectorAll('#nav button')].find(b => b.textContent.startsWith('%s')).click(); await new Promise(r => setTimeout(r, 500))"
    middle = "(() => { const r = document.querySelector('%s').getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; })()"
    tile = '.tile > button[data-n="%s"]'
    chosen = "document.querySelectorAll('.tile.on').length"

    # dragging across photos selects them
    await page.run(nav % "All photos")
    await page.run("document.querySelector('#scroll').scrollTop = 0; document.querySelector('#select').click(); await new Promise(r => setTimeout(r, 200))")
    start, end = await page.run(middle % (tile % 1)), await page.run(middle % (tile % 4))
    await drag(*start, *end)
    await check("dragging selects", chosen, 4)
    await check("nothing offers to send the photo", "document.querySelector('#drop').hidden")
    await mouse("mouseMoved", *start)
    await mouse("mouseMoved", end[0], end[1] + 200)
    await check("the selection ends with the drag", chosen, 4)
    # over the bar at the bottom the photos scroll along and are selected too
    bar, start = await page.run(middle % "#selection"), await page.run(middle % (tile % 0))
    await mouse("mouseMoved", *start)
    await mouse("mousePressed", *start, 1, 1)
    await mouse("mouseMoved", bar[0], 500, 1)
    await mouse("mouseMoved", bar[0], 845, 1)
    await asyncio.sleep(0.6)
    await mouse("mouseReleased", bar[0], 845, 0, 1)
    await asyncio.sleep(0.15)  # the app ignores the click that ends a drag
    await check("dragging over the bar keeps selecting", "(() => { const s = document.querySelector('#scroll'), n = parseInt(document.querySelector('#selection span').textContent); return s.scrollTop > 100 && n > 20 || `${s.scrollTop} scrolled, ${n} selected`; })()")
    await page.run("document.querySelector('#select').click(); document.querySelector('#scroll').scrollTop = 0; await new Promise(r => setTimeout(r, 300))")

    # viewer: zoom, pan, full screen, details
    await click(*await page.run(middle % (tile % 2)))
    await asyncio.sleep(1.3)
    await click(500, 400, 2)
    await asyncio.sleep(0.6)
    where = "new DOMMatrix(getComputedStyle(document.querySelector('.frame')).transform)"
    before = await page.run(f"{where}.e")
    await drag(500, 400, 620, 400)
    moved = await page.run(f"{where}.e") - before
    if abs(moved - 120) > 3:
        failed.append(f"a zoomed photo follows the mouse: {moved} of 120")
    await asyncio.sleep(0.4)
    await check("panning leaves the controls alone", "document.querySelector('.stage').classList.contains('quiet')", False)
    scale = await page.run(f"{where}.a")
    await page.run("document.querySelector('[name=details]').click()")
    await check("Details keeps the zoom", f"{where}.a", scale)
    await page.run("document.querySelector('[name=details]').click()")
    await page.run("document.querySelector('[name=close]').click(); await new Promise(r => setTimeout(r, 800))")
    await check("closed", "!document.querySelector('#viewer').open")

    # nothing is cut off in the narrowest window
    await page.send("Emulation.setDeviceMetricsOverride", width=860, height=700, deviceScaleFactor=1, mobile=False)
    await asyncio.sleep(0.4)
    await page.run("document.querySelector('#select').click(); document.querySelectorAll('.tile .pick')[0].click(); await new Promise(r => setTimeout(r, 200))")
    await check("the title fits", "document.querySelector('#title').scrollWidth <= document.querySelector('#title').clientWidth")
    await check("the bar fits", "(() => { const b = document.querySelector('#selection').getBoundingClientRect(), last = document.querySelector('#selection .primary').getBoundingClientRect(); return last.right <= b.right && b.right <= innerWidth; })()")
    await page.run("document.querySelector('#select').click()")
    await page.send("Emulation.setDeviceMetricsOverride", width=1320, height=860, deviceScaleFactor=1, mobile=False)
    await asyncio.sleep(0.3)
    return failed


async def replug(page: Page) -> list[str]:
    """Unplugs the simulated iPhone while photos are on screen and plugs it in again."""
    cable, failed = Path(tempfile.gettempdir(), "plugdrop-demo/unplugged"), []
    seen = "[...document.querySelectorAll('.tile')].filter(t => t.getBoundingClientRect().bottom > 150 && t.getBoundingClientRect().top < 700).map(t => t.dataset.id.slice(0, 6) + (t.querySelector('img') ? '' : ' no image'))"
    await page.run("[...document.querySelectorAll('#nav button')].find(b => b.textContent.startsWith('All photos')).click()")
    await asyncio.sleep(0.8)
    place = "Math.round(document.querySelector('#scroll').scrollTop)"
    await page.run("document.querySelector('#scroll').scrollTop = 1500")
    await asyncio.sleep(0.6)
    before, where = await page.run(seen), await page.run(place)
    try:
        cable.touch()
        for _ in range(60):
            await asyncio.sleep(0.2)
            if not await page.run("document.querySelector('#welcome').hidden"):
                break
        else:
            failed.append("unplugging is noticed")
    finally:
        cable.unlink(missing_ok=True)
    for _ in range(60):
        await asyncio.sleep(0.2)
        if await page.run("!document.querySelector('#app').hidden"):
            break
    await asyncio.sleep(1.5)
    after = await page.run(seen)
    if not before or after != before:
        failed.append(f"the photos are back after plugging in again: {len(before)} before, {len(after)} after, different: {sorted(set(before) ^ set(after))}")
    if abs(await page.run(place) - where) > 2:
        failed.append(f"the place is kept after plugging in again: {where} before, {await page.run(place)} after")
    return failed


async def pictures(page: Page, folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    nav = "[...document.querySelectorAll('#nav button')].find(b => b.textContent.startsWith('%s')).click()"
    pause = "await new Promise(r => setTimeout(r, 900))"
    for theme in ("light", "dark"):
        await page.send("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": theme}])
        for name, code in (
            ("albums", nav % "Albums"),
            ("photos", nav % "All photos" + "; await new Promise(r => setTimeout(r, 500)); document.querySelectorAll('.tile .pick')[3].click(); document.querySelectorAll('.tile .pick')[7].click()"),
            ("copy", "document.querySelector('#selection .primary').click()"),
            ("viewer", "document.querySelector('#cancel').click(); [...document.querySelectorAll('#selection button')].find(b => b.textContent === 'Clear').click(); await new Promise(r => setTimeout(r, 400)); document.querySelector('.tile > button[data-n=\"9\"]').click(); await new Promise(r => setTimeout(r, 700)); document.querySelector('.info') || document.querySelector('[name=details]').click()"),
            ("files", "document.querySelector('[name=close]').click(); await new Promise(r => setTimeout(r, 900)); " + nav % "On My iPhone"),
            ("folder", "document.querySelectorAll('.place > button')[1].click()"),
            ("video", nav % "Videos" + "; await new Promise(r => setTimeout(r, 600)); document.querySelector('.tile > button').click(); await new Promise(r => setTimeout(r, 600))"),
            ("after", "document.querySelector('[name=close]').click()"),
            ("storage", nav % "Storage"),
        ):
            await page.run(f"{code}; {pause}")
            await page.shot(folder / f"{name}-{theme}.png")


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
