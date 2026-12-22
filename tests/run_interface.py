"""Run interface.js in a hidden Edge against the simulated iPhone: `uv run python -m tests.run_interface`.

With --shots <folder> it also saves pictures of the main screens. --only page|mouse|screen|replug runs one part.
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
                only = sys.argv[sys.argv.index("--only") + 1].split(",") if "--only" in sys.argv else ["page", "mouse", "screen", "replug"]
                result = await page.run((ROOT / "tests/interface.js").read_text("utf-8")) if "page" in only else {"failed": []}
                for name, part in (("mouse", with_a_real_mouse), ("screen", the_iphone_screen), ("replug", replug)):
                    if name in only:
                        result["failed"] += await part(page)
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


async def the_iphone_screen(page: Page) -> list[str]:
    """Shows the simulated iPhone's screen, taps, types, scrolls and turns it."""
    failed = []

    async def until(name, code, seconds=12):
        for _ in range(int(seconds * 10)):
            if await page.run(f"!!({code})"):
                return
            await asyncio.sleep(0.1)
        failed.append(f"{name}: {await page.run('document.querySelector(`#content`).innerText.slice(0, 200)')}")

    async def phone():
        return await page.run("await (await fetch('/api/screen/clipboard')).json()")

    async def check(name, test):
        for _ in range(50):
            seen = await phone()
            if test(seen):
                return
            await asyncio.sleep(0.1)
        failed.append(f"{name}: {seen}"[:600])

    async def key(code, text="", modifiers=0):
        for kind in ("rawKeyDown", "keyUp"):
            await page.send("Input.dispatchKeyEvent", type=kind, code=code, key=text, modifiers=modifiers, windowsVirtualKeyCode=ord(text.upper()) if text else 0)

    nav = "[...document.querySelectorAll('#nav button')].find(b => b.textContent.startsWith('%s')).click()"
    colours = """(() => { const c = document.querySelector('.device canvas'), d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data, s = new Set();
        for (let i = 0; i < d.length; i += 4004) s.add(d[i] >> 5 << 6 | d[i + 1] >> 5 << 3 | d[i + 2] >> 5); return s.size; })()"""
    await page.run(nav % "iPhone Screen")
    await until("the screen can be started", "document.querySelector('.setup .primary')?.textContent === 'Show the screen'")
    await page.run("document.querySelector('.setup .primary').click()")
    await until("the screen appears", "document.querySelector('.device.ready')", 30)
    if failed:
        return failed + [await page.run("await (async () => JSON.stringify([(await import('/app.js')).S.live.screen, document.querySelector('#title').textContent, performance.getEntriesByType('resource').slice(-6).map(r => r.name + ' ' + r.responseStatus)]))()")]
    await until("the picture has colours", f"{colours} > 15")
    x, y, w, h = await page.run("(() => { const r = document.querySelector('.device canvas').getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; })()")
    if abs(w / h - 632 / 1376) > 0.01 or y + h > 860:
        failed.append(f"shape and size of the screen: {w} x {h}")

    async def mouse(kind, at, buttons=0):
        await page.send("Input.dispatchMouseEvent", type=kind, x=x + w * at[0], y=y + h * at[1], button="left", buttons=buttons, clickCount=1)

    notes = (532 / 632, 380 / 1376)
    await mouse("mousePressed", notes, 1)
    await mouse("mouseReleased", notes)
    await check("a click taps where it was", lambda p: p["app"] == "Notes")
    for letter in "hey":
        await key(f"Key{letter.upper()}", letter)
    await check("typing", lambda p: p["typed"] == "hey")
    await page.run("(() => { const d = new DataTransfer(); d.setData('text/plain', ' from the PC'); document.activeElement.dispatchEvent(new ClipboardEvent('paste', { clipboardData: d, bubbles: true, cancelable: true })); })()")
    await check("pasting", lambda p: p["typed"] == "hey from the PC")
    await check("every key is let go", lambda p: [v for k, v in p["log"] if k == "key"][-1] == {"usages": []})
    await page.send("Input.dispatchMouseEvent", type="mouseWheel", x=x + w / 2, y=y + h / 2, deltaX=0, deltaY=120)
    await check("the wheel drags and lets go", lambda p: p["log"][-1][0] == "touch" and p["log"][-1][1]["type"] == "release" and p["log"][-1][1]["y"] < 32768 - 5000)
    await mouse("mousePressed", (0.5, 0.5), 1)
    await mouse("mouseMoved", (0.5, 0.4), 1)
    await page.run("window.dispatchEvent(new Event('blur'))")
    await check("nothing stays pressed when the window is left", lambda p: p["log"][-1][1]["type"] == "release")
    await mouse("mouseReleased", (0.5, 0.4))
    await page.run("document.querySelector('[aria-label=\"Turn sideways\"]').click()")
    await until("turned", "(() => { const r = document.querySelector('.device canvas').getBoundingClientRect(); return r.width > r.height * 2 && r.right < innerWidth; })()")
    x, y, w, h = await page.run("(() => { const r = document.querySelector('.device canvas').getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; })()")
    await mouse("mousePressed", (0.25, 0.1), 1)  # turned to the left: the upright screen's top right
    await mouse("mouseReleased", (0.25, 0.1))
    await check("a click taps the right place when turned", lambda p: abs(p["log"][-1][1]["x"] / 65535 - 0.9) < 0.02 and abs(p["log"][-1][1]["y"] / 65535 - 0.25) < 0.02)
    saved = await page.run("""await (async () => { const real = window.fetch; let seen;
        window.fetch = async (u, o) => { if (u !== '/api/screen/picture') return real(u, o); const b = await createImageBitmap(o.body); seen = [o.body.type, b.width, b.height];
          return new Response('{"folder": "Pictures"}', { headers: { 'content-type': 'application/json' } }); };
        document.querySelector('[aria-label="Save a screenshot"]').click();
        for (let n = 0; n < 50 && !seen; n++) await new Promise(r => setTimeout(r, 100));
        window.fetch = real; return seen; })()""")
    if saved != ["image/png", 1376, 632]:
        failed.append(f"a screenshot has the screen's own size: {saved}")
    # a PC that can't play the iPhone's own format, and coming back from another view
    await page.run("window.realTest = VideoDecoder.isConfigSupported; VideoDecoder.isConfigSupported = async c => ({ supported: !c.codec.startsWith('hev') })")
    await page.run(nav % "Albums")
    await asyncio.sleep(0.5)
    if await page.run("document.querySelector('.device')"):
        failed.append("the screen goes away with its view")
    await page.run(nav % "iPhone Screen")
    await until("the screen is back, as H.264", f"document.querySelector('.device.ready') && {colours} > 1")
    await page.run("VideoDecoder.isConfigSupported = window.realTest; [...document.querySelectorAll('#actions button')].at(-1).click()")
    await until("Stop ends it and doesn't start again", "document.querySelector('.setup .primary')?.textContent === 'Show the screen'")
    await asyncio.sleep(1)
    await until("still stopped", "document.querySelector('.setup .primary')?.textContent === 'Show the screen'", 1)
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
