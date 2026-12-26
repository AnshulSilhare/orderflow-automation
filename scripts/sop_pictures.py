"""Makes the pictures in the SOPs again: real pages of the app with dummy data, and a number on each place to click.

    python scripts/sop_pictures.py

Run it after a change of the order page or of the steps in app/sop.py. It needs Chrome or Edge, and no extra packages.
It uses its own new database in a temporary folder, a fixed day and no AI key, so the pictures come out the same each time.
"""
import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMP = Path(tempfile.mkdtemp(prefix="orderflow-pictures-"))
os.environ["DATABASE_URL"] = f"sqlite:///{(TEMP / 'pictures.db').as_posix()}"  # before the app is loaded, so the real data is never touched
for name in ("GEMINI_API_KEY", "GEMINI_MODEL"):
    os.environ.pop(name, None)
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402

from app import main  # noqa: E402
from app.sop import SOPS  # noqa: E402

DAY = datetime(2026, 12, 28, 15, 0)  # a Monday. The dummy data counts back from here
SIZES = {"": (1000, False), "-phone": (390, True)}  # end of the file name: width in pixels, is it a phone
BROWSERS = ["chrome", "google-chrome", "chromium", "msedge", r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"]

# Runs in the page. Puts a circle with the number beside each place, and returns where the picture ends
NUMBERS = """(places) => {
  const seen = (e) => e && e.getClientRects().length && (e.matches('summary') || !e.closest('details:not([open])'));
  const css = getComputedStyle(document.documentElement);
  const marks = places.map((place, i) => {
    let spot = place.startsWith('#') ? document.querySelector(place) : [...document.querySelectorAll('button, a')].find((e) => seen(e) && e.textContent.trim() === place);
    if (place.startsWith('#') && !seen(spot)) spot = document.querySelector('#details .brief');  // on a phone the details are closed, so the summary gets the number
    if (!seen(spot)) throw new Error('Not on the page: ' + place);
    const heading = spot.matches('section') && spot.querySelector('h3');
    const text = document.createRange();
    text.selectNodeContents(heading || spot);
    const box = heading ? text.getBoundingClientRect() : spot.getBoundingClientRect();
    const middle = box.top + box.height / 2 + scrollY;
    // No number may cover a word: after a heading, under a menu link, on the corner of a box, on the left edge of a button or field
    if (heading) return {n: i + 1, x: box.right + 22, y: middle};
    if (spot.matches('summary')) return {n: i + 1, x: text.getBoundingClientRect().right + 22, y: middle};
    if (spot.matches('a:not(.btn)')) return {n: i + 1, x: box.left + box.width / 2, y: box.bottom + scrollY + 6};
    if (spot.matches('section')) return {n: i + 1, x: box.left + 2, y: box.top + scrollY};
    if (spot.matches('.you a')) return {n: i + 1, x: box.right - 1, y: box.top + scrollY};
    return {n: i + 1, x: box.left - 6, y: middle};
  });
  for (const {n, x, y} of marks) {
    const dot = document.createElement('b');
    dot.textContent = n;
    dot.style.cssText = `position:absolute;z-index:99;left:${Math.max(x, 17) - 16}px;top:${y - 16}px;width:32px;height:32px;border:2px solid ${css.getPropertyValue('--surface')};border-radius:50%;` +
      `background:${css.getPropertyValue('--accent')};color:${css.getPropertyValue('--surface')};font-size:16px;font-weight:600;line-height:28px;text-align:center`;
    document.body.append(dot);
  }
  return {marks, bottom: Math.max(document.querySelector('#next').getBoundingClientRect().bottom, document.querySelector('#details .block').getBoundingClientRect().bottom) + scrollY + 12};
}"""


class Browser:
    """The few commands of Chrome that are needed, sent over its own debugging connection (a WebSocket)."""
    def __init__(self):
        program = next((found for name in BROWSERS if (found := shutil.which(name))), None)
        if not program:
            raise SystemExit("Chrome or Edge was not found.")
        folder = TEMP / "browser"
        self.process = subprocess.Popen([program, "--headless=new", "--remote-debugging-port=0", f"--user-data-dir={folder}", "--no-first-run",
                                         "--hide-scrollbars", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        port_file = folder / "DevToolsActivePort"
        wait_until(lambda: port_file.exists() and port_file.read_text().count("\n"))
        port = int(port_file.read_text().split()[0])
        tab = next(tab for tab in json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json")) if tab["type"] == "page")
        self.socket = socket.create_connection(("127.0.0.1", port), timeout=40)
        path = tab["webSocketDebuggerUrl"].split(str(port), 1)[1]
        key = base64.b64encode(os.urandom(16)).decode()
        self.socket.sendall(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode())
        self.answers, self.number = self.socket.makefile("rb"), 0
        while self.answers.readline().strip():
            pass

    def read(self) -> dict:
        data, last = b"", False
        while not last:
            first, size = self.answers.read(2)
            size &= 127
            if size > 125:
                size = struct.unpack(">H", self.answers.read(2))[0] if size == 126 else struct.unpack(">Q", self.answers.read(8))[0]
            data, last = data + self.answers.read(size), first & 128
        return json.loads(data)

    def send(self, method, **params) -> dict:
        self.number += 1
        body = json.dumps({"id": self.number, "method": method, "params": params}).encode()
        size = bytes([128 | len(body)]) if len(body) < 126 else bytes([254]) + struct.pack(">H", len(body))
        self.socket.sendall(b"\x81" + size + bytes(4) + body)  # the four zeros are the mask, so the text stays as it is
        while (answer := self.read()).get("id") != self.number:
            pass
        if "error" in answer:
            raise RuntimeError(answer["error"])
        return answer["result"]

    def run(self, code):
        answer = self.send("Runtime.evaluate", expression=code, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in answer:
            raise RuntimeError(answer["exceptionDetails"]["exception"]["description"])
        return answer["result"].get("value")

    def open(self, address):
        self.send("Page.navigate", url=address)
        wait_until(lambda: self.run(f"document.readyState === 'complete' && location.href === {json.dumps(address)}"))
        self.run("document.fonts.ready.then(() => new Promise((done) => setTimeout(done, 100)))")

    def close(self):
        try:
            self.send("Browser.close")
        except OSError:
            pass
        self.process.wait(10)


def wait_until(ready, seconds=20):
    end = time.time() + seconds
    while not ready():
        if time.time() > end:
            raise SystemExit("The app or the browser did not answer.")
        time.sleep(0.05)


def take(browser, site, role, part, folder):
    main.now = lambda: DAY + timedelta(hours=part["hours"])
    browser.send("Network.setCookie", name="role", value=f'"{role}"', url=site)
    for ending, (width, phone) in SIZES.items():
        browser.send("Emulation.setDeviceMetricsOverride", width=width, height=900, deviceScaleFactor=1, mobile=phone)
        browser.open(f"{site}/orders/{part['order']}")
        if part["note"] and part["note"] not in browser.run("document.querySelector('#notes').textContent"):
            browser.run(f"document.querySelector('#note').value = {json.dumps(part['note'])}; document.querySelector('#note').form.submit()")
            wait_until(lambda: browser.run("location.hash") == "#notes" and part["note"] in browser.run("document.querySelector('#notes')?.textContent || ''"))
            browser.open(f"{site}/orders/{part['order']}")
        found = browser.run(f"({NUMBERS})({json.dumps([place for _, place in part['steps']])})")
        picture = browser.send("Page.captureScreenshot", format="webp", quality=88, captureBeyondViewport=True,
                               clip={"x": 0, "y": 0, "width": width, "height": found["bottom"], "scale": 2})
        file = folder / f"{part['picture']}{ending}.webp"
        file.write_bytes(base64.b64decode(picture["data"]))
        print(f"{file.name}: {len(found['marks'])} numbers, {width} x {found['bottom']:.0f}, {file.stat().st_size // 1024} KB")


def make(folder=ROOT / "app" / "static" / "sop"):
    main.now = lambda: DAY
    server = uvicorn.Server(uvicorn.Config(main.app, port=0, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    wait_until(lambda: server.started)
    site = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    browser = Browser()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        for sop in SOPS.values():
            for part in sop["parts"]:
                take(browser, site, sop["role"], part, folder)
    finally:
        browser.close()
        server.should_exit = True


if __name__ == "__main__":
    try:
        make()
    finally:
        main.Session.kw["bind"].dispose()
        shutil.rmtree(TEMP, ignore_errors=True)
