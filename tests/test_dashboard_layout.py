"""The dashboard at phone width, in headless Chrome: nothing may overflow the viewport.

The rule: at 360 to 390 px wide, the board, its cards and chips, the tasks-across-sources
panel and the open job dialog all fit inside the viewport (no horizontal scroll, no element
past its right edge), and the header totals sit in a 2x2 grid. Skips when Chrome or a node
with WebSocket isn't installed, or when Chrome doesn't open its debugging port in 2 attempts."""

import json
import os
import shutil
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

import pytest

from test_dashboard import dashboard, free_port, ready_job

CHROMES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome",
           "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
           "/Applications/Chromium.app/Contents/MacOS/Chromium")

# CDP over node's WebSocket: open the page at each width, then report what sticks out
CHECK = r"""
const [ws, url, widths] = [process.argv[1], process.argv[2], JSON.parse(process.argv[3])];
const sock = new WebSocket(ws); let id = 0; const pend = {};
const send = (method, params = {}, sessionId) => new Promise(r => {
  const i = ++id; pend[i] = r; sock.send(JSON.stringify({id: i, method, params, sessionId})); });
sock.onmessage = m => { const d = JSON.parse(m.data); if (d.id && pend[d.id]) { pend[d.id](d); delete pend[d.id]; } };
const sleep = ms => new Promise(r => setTimeout(r, ms));
const MEASURE = `JSON.stringify({scroll: document.documentElement.scrollWidth, width: innerWidth,
  over: [...document.querySelectorAll("body *")].filter(e => !e.closest("dialog:not([open])"))
    .filter(e => { const r = e.getBoundingClientRect(); return r.width && r.right > innerWidth + 0.5; })
    .map(e => e.tagName.toLowerCase() + "." + e.className + ": " + (e.textContent || "").trim().slice(0, 40)),
  totals: [...document.querySelectorAll(".totals > div")].map(d => {
    const r = d.getBoundingClientRect(); return [Math.round(r.left), Math.round(r.top), Math.round(r.width)]; }),
  cards: document.querySelectorAll(".card").length, tasks: document.querySelectorAll("#taskrows tr").length})`;
sock.onopen = async () => {
  const {result: {targetId}} = await send("Target.createTarget", {url: "about:blank"});
  const {result: {sessionId: s}} = await send("Target.attachToTarget", {targetId, flatten: true});
  const ev = async expr => (await send("Runtime.evaluate", {expression: expr, awaitPromise: true,
                                                             returnByValue: true}, s)).result.result.value;
  const out = {};
  for (const w of widths) {
    await send("Emulation.setDeviceMetricsOverride", {width: w, height: 800, deviceScaleFactor: 2, mobile: true}, s);
    await send("Page.navigate", {url}, s);
    for (let i = 0; i < 50 && !(await ev(`document.querySelectorAll(".card").length > 0
         && !document.getElementById("taskpanel").hidden && document.querySelectorAll("#taskrows tr").length > 0`)); i++)
      await sleep(200);
    const board = JSON.parse(await ev(MEASURE));
    await ev(`document.querySelector(".card").click()`);
    await sleep(1000);
    out[w] = {board, dialog: JSON.parse(await ev(MEASURE))};
  }
  process.stdout.write(JSON.stringify(out));
  process.exit(0);
};
"""


def chrome():
    for name in [os.environ.get("CHROME_BIN", "")] + list(CHROMES):
        path = shutil.which(name) if name else None
        if path or (name and Path(name).is_file()):
            return path or name
    return None


def node_with_websocket():
    node = shutil.which("node")
    if not node:
        return None
    for flags in ([], ["--experimental-websocket"]):
        res = subprocess.run([node, *flags, "-e", "process.exit(typeof WebSocket === 'function' ? 0 : 1)"],
                             capture_output=True)
        if res.returncode == 0:
            return [node, *flags]
    return None


def stop(proc):
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def start_chrome(browser, attempts=2, wait=25):
    """Launch headless Chrome and return (process, webSocketDebuggerUrl, profile directory), or None
    when no attempt opens the debugging port within `wait` seconds. Each attempt gets a fresh port
    and profile; a failed attempt's process is stopped and its profile removed."""
    for _ in range(attempts):
        port, profile = free_port(), tempfile.mkdtemp()
        proc = subprocess.Popen([browser, "--headless=new", "--no-first-run", "--no-sandbox", "--disable-gpu",
                                 f"--remote-debugging-port={port}", f"--user-data-dir={profile}", "about:blank"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        up = False
        try:
            deadline = time.monotonic() + wait
            while time.monotonic() < deadline:
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1) as r:
                        ws = json.loads(r.read())["webSocketDebuggerUrl"]
                    up = True
                    return proc, ws, profile
                except (OSError, ValueError, KeyError):
                    time.sleep(0.1)
        finally:
            if not up:
                stop(proc)
                shutil.rmtree(profile, ignore_errors=True)
    return None


def test_start_chrome_gives_up_after_two_attempts(tmp_path):
    pids = tmp_path / "pids"
    fake = tmp_path / "fake-chrome"
    fake.write_text(f"#!/bin/sh\necho $$ >> '{pids}'\nexec sleep 600\n")
    fake.chmod(0o755)
    assert start_chrome(str(fake), wait=1) is None
    launched = [int(p) for p in pids.read_text().split()]
    assert len(launched) == 2, launched
    for pid in launched:
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


def test_nothing_overflows_at_phone_width(project):
    browser, node = chrome(), node_with_websocket()
    if not browser or not node:
        pytest.skip("needs headless Chrome and node with WebSocket")
    long_word = "Supercalifragilisticexpialidocious" * 3
    project.add_issue(1, title=f"Make the importer faster for {long_word} customer files")
    ready_job(project, 1)
    project.add_issue(2, title=f"Queued task with a long title {long_word} that is not started yet")
    started = start_chrome(browser)
    if started is None:
        pytest.skip("Chrome didn't open its debugging port after 2 attempts")
    proc, ws, profile = started
    try:
        with dashboard(project) as base:
            res = subprocess.run([*node, "-e", CHECK, ws, base + "/", json.dumps([360, 375, 390])],
                                 capture_output=True, text=True, timeout=120)
        assert res.returncode == 0, res.stderr
        found = json.loads(res.stdout)
    finally:
        stop(proc)
        shutil.rmtree(profile, ignore_errors=True)
    for width, views in found.items():
        board, dialog = views["board"], views["dialog"]
        assert board["cards"] >= 1 and board["tasks"] >= 1, (width, board)
        for name, view in (("board", board), ("dialog", dialog)):
            assert view["scroll"] <= view["width"] == int(width), (width, name, view)
            assert not view["over"], (width, name, view["over"])
        # the totals: a tidy 2x2 grid, equal widths per column
        (l1, t1, w1), (l2, t2, w2), (l3, t3, w3), (l4, t4, w4) = board["totals"]
        assert t1 == t2 < t3 == t4 and l1 == l3 < l2 == l4 and w1 == w3 and w2 == w4, (width, board["totals"])
