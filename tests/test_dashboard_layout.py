"""The dashboard at phone width, in headless Chrome: nothing may overflow the viewport.

The rule: at 360 to 390 px wide, the board, its cards and chips, the tasks-across-sources
panel and the open job dialog (a ready job's, and a needs-info job's with its What's asked panel and
Send answer action) all fit inside the viewport (no horizontal scroll, no element
past its right edge), and the header totals sit in a 2x2 grid. The out-of-date banner, when the
server's code differs from the code on disk, fits too. A failed job action keeps its error in the open
dialog through the board's refresh. Skips when Chrome or a node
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

from test_dashboard import dashboard, free_port, gh_needs_info_job, ready_job

CHROMES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome",
           "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
           "/Applications/Chromium.app/Contents/MacOS/Chromium")

# CDP over node's WebSocket: open the page at each width, then report what sticks out
CHECK = r"""
const [ws, url, widths, extra] = [process.argv[1], process.argv[2], JSON.parse(process.argv[3]),
                                  JSON.parse(process.argv[4] || "[]")];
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
  banner: (b => b && !b.hidden && b.getBoundingClientRect().height > 0 ? b.textContent : null)(document.getElementById("outdated")),
  cards: document.querySelectorAll(".card").length,
  badges: document.querySelectorAll(".card .subtask-badge").length,
  subtasks: document.querySelectorAll("#dlg[open] .subtasks li").length,
  suggestions: document.querySelectorAll("#dlg[open] #dlg-sugg:not([hidden]) li").length,
  accepts: document.querySelectorAll("#dlg[open] #dlg-sugg:not([hidden]) button[data-k]").length,
  tasks: document.querySelectorAll("#taskrows tr").length})`;
// a needs-info job's dialog: the What's asked panel, the action box and the card's next-step line
const ASKED = id => `JSON.stringify((() => {
  const box = document.getElementById("dlg-asked"), acts = document.getElementById("dlg-actions");
  const card = document.querySelector('.card[data-id="${id}"] .next');
  return {visible: !box.hidden && box.getBoundingClientRect().height > 0,
          headings: [...box.querySelectorAll(".asked-part h4")].map(h => h.textContent),
          text: box.querySelector(".asked-part .md") ? box.querySelector(".asked-part .md").textContent : "",
          opens: box.querySelectorAll(".asked-part button").length,
          above: !!(box.compareDocumentPosition(acts) & Node.DOCUMENT_POSITION_FOLLOWING),
          label: document.getElementById("dlg-actlabel").textContent, actsVisible: !acts.hidden,
          textbox: !document.getElementById("dlg-text").hidden,
          placeholder: document.getElementById("dlg-text").placeholder,
          buttons: [...document.querySelectorAll("#dlg-btns button")].map(b => b.textContent),
          next: card ? card.textContent : null}; })())`;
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
    await ev(`[...document.querySelectorAll(".card")].find(c => !${JSON.stringify(extra)}.includes(c.dataset.id)).click()`);
    await sleep(1000);
    out[w] = {board, dialog: JSON.parse(await ev(MEASURE)), extra: {}};
    for (const id of extra) {
      await ev(`dlg.close()`);
      await ev(`document.querySelector('.card[data-id="${id}"]').click()`);
      for (let i = 0; i < 50 && !(await ev(`!document.getElementById("dlg-asked").hidden
           && /intake\.md/.test(document.getElementById("dlg-asked-list").textContent)`)); i++) await sleep(100);
      const view = {measure: JSON.parse(await ev(MEASURE)), asked: JSON.parse(await ev(ASKED(id)))};
      // Send answer with an empty box: a message, no POST
      await ev(`window.posts = 0; window.realFetch = window.realFetch || window.fetch;
        window.fetch = (u, o) => { if (o && o.method === "POST") window.posts++; return window.realFetch(u, o); };
        document.getElementById("dlg-text").value = "";
        [...document.querySelectorAll("#dlg-btns button")].find(b => b.textContent === "Send answer").click()`);
      await sleep(300);
      view.empty = await ev(`JSON.stringify({msg: document.getElementById("dlg-msg").textContent, posts: window.posts})`);
      // Open the full file: the file view shows it, its button pressed
      await ev(`document.querySelector("#dlg-asked .asked-part button").click()`);
      for (let i = 0; i < 50 && !(await ev(`(document.querySelector('#dlg-files button[aria-pressed="true"]') || {}).textContent === "intake.md"
           && /NEEDS-INFO/.test(document.getElementById("dlg-body").textContent)`)); i++)
        await sleep(100);
      view.opened = await ev(`JSON.stringify({pressed: (document.querySelector('#dlg-files button[aria-pressed="true"]') || {}).textContent,
        body: document.getElementById("dlg-body").textContent})`);
      view.after = JSON.parse(await ev(MEASURE));
      out[w].extra[id] = view;
    }
  }
  process.stdout.write(JSON.stringify(out));
  process.exit(0);
};
"""


# CDP: open a ready job whose merge GitHub refuses, click Merge PR, then Send feedback with fetch failing,
# then Send feedback for real; report the message, the dialog and the text box after each
ACT = r"""
const [ws, url] = [process.argv[1], process.argv[2]];
const sock = new WebSocket(ws); let id = 0; const pend = {};
const send = (method, params = {}, sessionId) => new Promise(r => {
  const i = ++id; pend[i] = r; sock.send(JSON.stringify({id: i, method, params, sessionId})); });
sock.onmessage = m => { const d = JSON.parse(m.data); if (d.id && pend[d.id]) { pend[d.id](d); delete pend[d.id]; } };
const sleep = ms => new Promise(r => setTimeout(r, ms));
const STATE = `JSON.stringify((() => { const m = document.getElementById("dlg-msg");
  return {open: document.getElementById("dlg").open, text: m.textContent, error: m.classList.contains("error"),
          role: m.getAttribute("role"), visible: !m.hidden && m.getBoundingClientRect().height > 0,
          typed: document.getElementById("dlg-text").value, status: document.getElementById("status").textContent}; })())`;
const button = label => `[...document.querySelectorAll("#dlg-btns button")].find(b => b.textContent === ${JSON.stringify(label)})`;
sock.onopen = async () => {
  const {result: {targetId}} = await send("Target.createTarget", {url: "about:blank"});
  const {result: {sessionId: s}} = await send("Target.attachToTarget", {targetId, flatten: true});
  const ev = async expr => {
    const {result} = await send("Runtime.evaluate", {expression: expr, awaitPromise: true, returnByValue: true}, s);
    if (result.exceptionDetails) throw new Error(expr + ": " + JSON.stringify(result.exceptionDetails));
    return result.result.value;
  };
  const until = async (expr, tries = 100) => { for (let i = 0; i < tries && !(await ev(expr)); i++) await sleep(100); };
  const state = async () => JSON.parse(await ev(STATE));
  const click = async label => { await until(`(${button(label)} || {}).disabled === false`); await ev(`${button(label)}.click()`); };
  const out = {};
  await send("Page.navigate", {url}, s);
  await until(`document.querySelectorAll(".card").length > 0 && !document.getElementById("taskpanel").hidden`);
  await ev(`window.confirm = () => true; document.querySelector(".card").click()`);
  await click("Merge PR");
  await until(`document.getElementById("dlg-msg").textContent.startsWith("Merge PR failed:")`);
  out.refused = await state();
  await sleep(6500);  // a 5 s board refresh and the live updates it schedules
  out.refreshed = await state();
  await ev(`document.getElementById("dlg-text").value = "Please add a CSV export";
    window.realFetch = window.fetch;
    window.fetch = (u, o) => o && o.method === "POST" ? Promise.reject(new TypeError("Failed to fetch")) : window.realFetch(u, o)`);
  await click("Send feedback");
  await until(`document.getElementById("dlg-msg").textContent.startsWith("Send feedback failed:")`);
  out.network = await state();
  await ev(`window.fetch = window.realFetch`);
  await click("Send feedback");
  await until(`!/…$|failed:/.test(document.getElementById("dlg-msg").textContent)`);
  out.sent = await state();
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
    job_id = ready_job(project, 1)
    # a current sub-task with a long unbroken title: the card's badge and the dialog's list must wrap
    path = project.root / "factory" / "jobs" / job_id / "job.json"
    job = json.loads(path.read_text())
    job["subtask"], job["subtasks"] = 2, [
        {"n": 1, "title": f"Add {long_word}", "status": "done", "commits": ["a" * 40, "b" * 40], "rounds": 1,
         "round_limit": 3},
        {"n": 2, "title": long_word * 2, "status": "in-progress", "commits": [], "rounds": 2, "round_limit": 3}]
    # two suggestions: a posted one with a long unbroken summary, who and url, and a not-relevant one
    job.setdefault("steer", {})["suggestions"] = [
        {"k": 1, "who": "@" + long_word, "where": "gh:1", "at": "2026-12-01T10:00:00Z",
         "url": f"https://github.com/o/r/issues/1#issuecomment-{long_word}", "fingerprint": "f1",
         "status": "posted", "summary": f"Rename the module to {long_word * 2}.\nKeep the old name as an alias."},
        {"k": 2, "who": "@mallory", "where": "gh:1", "at": "2026-12-01T10:05:00Z", "url": None,
         "fingerprint": "f2", "status": "not-relevant", "summary": None}]
    path.write_text(json.dumps(job))
    # a needs-info job whose question is one long unbroken word
    asking = gh_needs_info_job(project, 3)
    question = f"Which {long_word * 3} should the importer use?"
    (project.root / "factory" / "jobs" / asking / "intake.md").write_text(
        f"DECISION: NEEDS-INFO\nRISK: low\n\n## Questions\n1. {question}\n\n## Notes\nnone\n")
    project.add_issue(2, title=f"Queued task with a long title {long_word} that is not started yet")
    started = start_chrome(browser)
    if started is None:
        pytest.skip("Chrome didn't open its debugging port after 2 attempts")
    proc, ws, profile = started
    try:
        with dashboard(project) as base:
            res = subprocess.run([*node, "-e", CHECK, ws, base + "/", json.dumps([360, 375, 390]),
                                  json.dumps([asking])],
                                 capture_output=True, text=True, timeout=120)
        assert res.returncode == 0, res.stderr
        found = json.loads(res.stdout)
    finally:
        stop(proc)
        shutil.rmtree(profile, ignore_errors=True)
    for width, views in found.items():
        board, dialog = views["board"], views["dialog"]
        assert board["cards"] >= 1 and board["tasks"] >= 1, (width, board)
        assert board["badges"] == 1 and dialog["subtasks"] == 2, (width, board["badges"], dialog["subtasks"])
        assert dialog["suggestions"] == 2 and dialog["accepts"] == 1, (width, dialog)
        for name, view in (("board", board), ("dialog", dialog)):
            assert view["scroll"] <= view["width"] == int(width), (width, name, view)
            assert not view["over"], (width, name, view["over"])
        # the totals: a tidy 2x2 grid, equal widths per column
        (l1, t1, w1), (l2, t2, w2), (l3, t3, w3), (l4, t4, w4) = board["totals"]
        assert t1 == t2 < t3 == t4 and l1 == l3 < l2 == l4 and w1 == w3 and w2 == w4, (width, board["totals"])
        assert board["banner"] is None, (width, "no banner on an up-to-date server")
        view = views["extra"][asking]
        asked = view["asked"]
        assert asked["visible"] and asked["above"] and asked["opens"] == 1, (width, asked)
        assert asked["headings"] == ["Intake's questions (intake.md)"] and question in asked["text"], (width, asked)
        assert asked["actsVisible"] and asked["textbox"] and asked["buttons"] == ["Send answer"], (width, asked)
        assert asked["label"] == "Waiting on you: intake's questions", (width, asked)
        assert asked["placeholder"] == "Your answer to intake's questions", (width, asked)
        assert asked["next"] == "Answer intake's questions", (width, asked)
        assert json.loads(view["empty"]) == {"msg": "Send answer: write the answer first.", "posts": 0}, width
        opened = json.loads(view["opened"])
        assert opened["pressed"] == "intake.md" and question in opened["body"], (width, opened)
        for name in ("measure", "after"):
            assert view[name]["scroll"] <= view[name]["width"] == int(width), (width, name, view[name])
            assert not view[name]["over"], (width, name, view[name]["over"])


def run_in_chrome(project, script, *args, started_server=None):
    """Run a CDP node script on the page of a running dashboard and return its JSON output.
    `started_server(project)` runs once the server is up, before the script."""
    browser, node = chrome(), node_with_websocket()
    if not browser or not node:
        pytest.skip("needs headless Chrome and node with WebSocket")
    started = start_chrome(browser)
    if started is None:
        pytest.skip("Chrome didn't open its debugging port after 2 attempts")
    proc, ws, profile = started
    try:
        with dashboard(project) as base:
            if started_server:
                started_server(project)
            res = subprocess.run([*node, "-e", script, ws, base + "/", *args], capture_output=True, text=True,
                                 timeout=120)
        assert res.returncode == 0, res.stderr
        return json.loads(res.stdout)
    finally:
        stop(proc)
        shutil.rmtree(profile, ignore_errors=True)


def update_core(project):
    core = project.root / "factory" / "lib" / "factory_core" / "common.py"
    core.write_text(core.read_text() + "\n# updated while the dashboard runs\n")


def test_an_outdated_server_shows_a_banner_that_fits_a_phone(project):
    ready_job(project, 1)
    project.add_issue(2, title="Queued task")
    found = run_in_chrome(project, CHECK, json.dumps([360, 375, 390]), started_server=update_core)
    for width, views in found.items():
        for name, view in (("board", views["board"]), ("dialog", views["dialog"])):
            assert view["scroll"] <= view["width"] == int(width), (width, name, view)
            assert not view["over"], (width, name, view["over"])
        assert views["board"]["banner"] == \
            "The dashboard server is out of date: restart factory/bin/dashboard", (width, views["board"])


def test_a_failed_action_keeps_its_error_in_the_open_dialog(project):
    job_id = ready_job(project)
    pr = str(project.job(job_id)["pr"])
    gh = project.gh_state()
    gh["prs"][pr]["merge_error"] = "Pull request is not mergeable: required checks have not passed"
    project.state.write_text(json.dumps(gh))
    found = run_in_chrome(project, ACT)
    refused = found["refused"]
    assert refused["text"].startswith("Merge PR failed: GitHub refused to merge PR #"), found
    assert refused["text"].endswith(": Pull request is not mergeable: required checks have not passed"), found
    assert refused["open"] and refused["visible"] and refused["error"] and refused["role"] == "alert", found
    refreshed = found["refreshed"]
    assert refreshed["status"] != refused["status"], ("no board refresh happened", found)
    assert {k: refreshed[k] for k in ("open", "text", "error", "visible")} == \
        {k: refused[k] for k in ("open", "text", "error", "visible")}, found
    network = found["network"]
    assert network["text"] == "Send feedback failed: Failed to fetch", found
    assert network["open"] and network["visible"] and network["error"], found
    assert network["typed"] == "Please add a CSV export", found
    sent = found["sent"]
    assert sent["open"] and sent["visible"] and not sent["error"] and sent["role"] is None, found
    assert "feedback" in sent["text"] and sent["typed"] == "", found
