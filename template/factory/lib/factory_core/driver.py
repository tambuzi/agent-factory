"""Headless orchestrator: the /factory skill's pipeline as code, for any runtime.

It never touches job.json itself: every move goes through factory/bin/job, gate,
route, agent and learn as subprocesses, exactly like the Claude Code skill. So a
job started headless can be resumed by /factory in Claude Code, and the other way
round.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional, Tuple

from .common import BIN, CONFIG, JOBS, WAITING, TERMINAL, current_subtask, first_line, header

LOCK = threading.Lock()
LEARN_STAGES = {"merged", "ready", "needs-human", "rejected"}


def say(msg: str) -> None:
    with LOCK:
        print(msg, flush=True)


def sh(name: str, *args: str, stdin: Optional[str] = None) -> Tuple[int, str]:
    res = subprocess.run([str(BIN / name), *args], capture_output=True, text=True, input=stdin)
    return res.returncode, (res.stdout.strip() or res.stderr.strip())


def job_json(job_id: str) -> dict:
    return json.loads((JOBS / job_id / "job.json").read_text())


class Stop(Exception):
    """This job can't continue in this run; the message says why."""


class Limit(Exception):
    """The account hit a usage or rate limit: the whole run stops, and resumes later."""

    def __init__(self, task: str, resets: str):
        super().__init__(f"limit reached{f' (resets {resets})' if resets else ''}")
        self.task, self.resets = task, resets


_limit: List[Limit] = []  # the first limit this process saw; once set, no agent starts

BACKGROUND_LIMIT_WAIT_SEC = 1800  # what `limit_wait_sec: null` means for a `run --background`


def limit_wait(background: bool = False) -> float:
    """Seconds a polling run waits out a usage limit; 0 means stop with exit 3.

    `limit_wait_sec` from config.json wins when it is a number (0 stops). When it is null
    or absent, a background run waits BACKGROUND_LIMIT_WAIT_SEC and a foreground one stops.
    """
    wait = CONFIG.get("limit_wait_sec")
    if wait is None and background:
        wait = BACKGROUND_LIMIT_WAIT_SEC
    if isinstance(wait, bool) or not isinstance(wait, (int, float)) or wait <= 0:
        return 0
    return float(wait)


def must(name: str, *args: str) -> str:
    code, out = sh(name, *args)
    if code != 0:
        raise Stop(f"{name} {' '.join(args)}: {out}")
    return out


def agent(job_id: str, role: str, note: str = "", fresh: bool = False, extra: Tuple[str, ...] = ()) -> str:
    if _limit:
        raise _limit[0]
    args = [job_id, role, *extra] + (["--note", note] if note else []) + (["--fresh"] if fresh else [])
    code, out = sh("agent", *args)
    if code == 2:
        raise Stop(f"agent {role}: {out}")
    if code == 3:
        m = re.search(r"\(resets (.*)\)\s*$", out)
        with LOCK:
            if not _limit:
                _limit.append(Limit(job_json(job_id)["issue"], m.group(1) if m else ""))
        raise _limit[0]
    return out


def build_note(job: dict) -> str:
    d = JOBS / job["id"]
    n = job["round"]
    prev = d / f"round-{n - 1}"
    feedback = sorted(d.glob("feedback-*.md"), key=lambda p: p.stat().st_mtime)
    if feedback and (not prev.exists() or feedback[-1].stat().st_mtime >= max(
            [p.stat().st_mtime for p in prev.iterdir()] or [0])):
        return (f"The user gave feedback: read {feedback[-1].name} and address it, push, "
                f"and update build.md for round {n}.")
    if n > 1 and first_line(prev / "checks.md") == "GATE: FAIL":
        return (f"The gate failed: read round-{n - 1}/checks.md and checks.log, fix it, push, "
                f"and update build.md for round {n}.")
    st = current_subtask(job)
    if st and st["rounds"] == 1:
        k, total = st["n"], len(job["subtasks"])
        note = (f"Build sub-task {k} of {total}: {st['title']}. Its scope and criteria are item {k} under "
                "## Sub-tasks in spec.md; build only that, commit and push, and update build.md.")
        if k > 1 and first_line(prev / "checks.md") == "GATE: PASS":
            note = f"Sub-task {k - 1} passed the gate in round {n - 1}. " + note
        return note
    if n > 1:
        return (f"Round {n - 1} reviews are in round-{n - 1}/. Address every VERDICT: CHANGES, push, "
                f"and update build.md for round {n}.")
    if (d / "build.md").exists():
        return "You may be resuming an earlier builder: read build.md and git log to see how far it got."
    return "Build the spec."


def spec_note(job: dict) -> str:
    d = JOBS / job["id"]
    notes = sorted(d.glob("spec-feedback-*.md"), key=lambda p: p.stat().st_mtime)
    if notes and (d / "spec.md").exists() and notes[-1].stat().st_mtime >= (d / "spec.md").stat().st_mtime:
        return (f"The user gave feedback on the spec: read {notes[-1].name}, revise spec.md to address it, "
                "and keep its format.")
    return ""


def back_to_build(job_id: str) -> None:
    code, out = sh("job", "advance", job_id, "build")
    if code != 0 and "needs-human" in out:
        must("job", "advance", job_id, "needs-human")
    elif code != 0:
        raise Stop(out)


def run_reviews(job: dict) -> None:
    rd = JOBS / job["id"] / f"round-{job['round']}"
    missing = [r for r in (job.get("agents") or {}).get("reviewers", {}) if not (rd / f"review-{r}.md").exists()]
    hit: Optional[Limit] = None
    with ThreadPoolExecutor(max_workers=max(1, len(missing))) as pool:
        futures = [(r, pool.submit(agent, job["id"], f"reviewer-{r}")) for r in missing]
        for r, future in futures:
            try:
                reply = future.result()
            except Limit as e:  # the reviewers already running finish and keep their files
                hit = hit or e
                continue
            say(f"{job['id']}: reviewer-{r} → {reply}")
            sh("job", "sync", job["id"])
    if hit:
        raise hit


def finish(job: dict) -> None:
    """Retro + learner once, when the job stops in a learnable stage after a build."""
    d = JOBS / job["id"]
    if job["stage"] not in LEARN_STAGES or job["round"] < 1 or (d / "learn.md").exists():
        return
    code, out = sh("learn", job["id"], "--capture")
    say(f"{job['id']}: {out.splitlines()[-1] if out else 'learn failed'}")
    if code == 0 and "LEARN: yes" in out:
        say(f"{job['id']}: learner → {agent(job['id'], 'learner')}")
        code, out = sh("learn", job["id"], "--store")
        if code == 0:
            say(f"{job['id']}: {out}")


def drive(job_id: str) -> str:
    """Advance one job until it waits, ends, or stops. Returns its final stage."""
    builder_retried = False
    while True:
        job = job_json(job_id)
        stage = job["stage"]
        d = JOBS / job_id
        if stage in WAITING | TERMINAL:
            finish(job)
            return stage

        if stage == "intake":
            reply = agent(job_id, "intake")
            decision = header(d / "intake.md").get("DECISION")
            say(f"{job_id}: intake → {reply}")
            if decision == "ACCEPT":
                say(f"{job_id}: {must('route', job_id)}")
                must("job", "advance", job_id, "spec")
            elif decision == "NEEDS-INFO":
                must("job", "advance", job_id, "needs-info")
            elif decision == "REJECT":
                must("job", "advance", job_id, "rejected")
            else:
                raise Stop(f"intake.md has no valid DECISION (got {decision!r})")

        elif stage == "spec":
            say(f"{job_id}: spec-writer → {agent(job_id, 'spec-writer', spec_note(job))}")
            target = "spec-review" if CONFIG.get("spec_approval") else "build"
            code, out = sh("job", "advance", job_id, target)
            if code != 0:
                say(f"{job_id}: spec refused: {out}")
                fix = agent(job_id, "spec-writer", f"`factory/bin/job advance` refused spec.md: {out}. "
                                                   "Fix spec.md in place and keep everything else.")
                say(f"{job_id}: spec-writer → {fix}")
                must("job", "advance", job_id, target)

        elif stage == "build":
            reply = agent(job_id, "builder", build_note(job), fresh=(job["round"] == 1 and not (d / "build.md").exists()))
            status = first_line(d / "build.md")
            say(f"{job_id}: builder round {job['round']} → {status or reply}")
            if status == "STATUS: BLOCKED":
                must("job", "advance", job_id, "needs-human")
            elif status == "STATUS: READY":
                code, out = sh("job", "advance", job_id, "gate")
                if code != 0:
                    if builder_retried:
                        raise Stop(f"the builder's work was refused twice: {out}")
                    builder_retried = True
                    agent(job_id, "builder", f"`factory/bin/job advance` refused your build: {out}. Fix that, "
                                             "push, and keep build.md's first line STATUS: READY.")
                    continue
            else:
                raise Stop(f"build.md starts with {status!r}")

        elif stage == "gate":
            code, out = sh("gate", job_id)
            say(f"{job_id}: {out}")
            if code == 0:
                st = current_subtask(job_json(job_id))
                more = st is not None and st["n"] < len(job["subtasks"])
                must("job", "advance", job_id, "build" if more else "review")
            elif code == 1:
                back_to_build(job_id)
            else:
                raise Stop(out)

        elif stage == "review":
            run_reviews(job)
            job = job_json(job_id)
            sh("job", "sync", job_id)
            job = job_json(job_id)
            changes = [r for r, v in job["reviews"].items() if v == "CHANGES"]
            if changes:
                say(f"{job_id}: changes requested by {', '.join(changes)}")
                back_to_build(job_id)
            else:
                must("job", "advance", job_id, "approve")

        elif stage == "approve":
            say(f"{job_id}: approver → {agent(job_id, 'approver')}")
            line = first_line(d / "decision.md")
            if line == "APPROVE":
                say(must("job", "merge", job_id))
            elif line == "ESCALATE":
                must("job", "advance", job_id, "needs-human")
            else:
                raise Stop(f"decision.md starts with {line!r}")

        elif stage == "merging":
            say(must("job", "merge", job_id))

        else:
            raise Stop(f"unknown stage {stage!r}")


def safe_drive(job_id: str) -> str:
    try:
        stage = drive(job_id)
        say(f"{job_id}: {stage}")
        return stage
    except Limit:  # run() reports it once, at the end
        return "limit"
    except Stop as e:
        say(f"{job_id}: STOPPED: {e}")
        return "stopped"
    except Exception as e:  # one job's crash never takes the others down
        say(f"{job_id}: CRASHED: {type(e).__name__}: {e}")
        return "crashed"


_last_sync = [0.0]
SYNC_EVERY = 60


def sync_sources(force: bool = False) -> None:
    """Run the courier for each MCP source that needs it (Jira over the Atlassian MCP)."""
    if not force and time.time() - _last_sync[0] < SYNC_EVERY:
        return
    _last_sync[0] = time.time()
    code, out = sh("sources", "sync")
    if code != 0:
        say(f"sources: {out}")
        return
    for line in out.splitlines():
        if line.startswith("COURIER "):
            name = line.split()[1].rstrip(":")
            say(f"{name}: courier syncing ({line.split(':', 1)[1].strip()})")
            code, reply = sh("agent", "-", "courier", "--note", f"Source: {name}.")
            say(f"{name}: courier → {reply}")


def queue_rows() -> List[List[str]]:
    code, out = sh("job", "queue")
    if code != 0:
        raise SystemExit(f"run: job queue failed: {out}")
    return [line.split("\t") for line in out.splitlines() if line.strip()]


def start(row: List[str]) -> Optional[str]:
    action, issue, job_id, stage = row[0], row[1], row[2], row[3]
    if action == "new":
        code, out = sh("job", "create", issue)
        if code != 0:
            say(f"{issue}: create refused: {out}")
            return None
        say(f"{issue}: new job {out}")
        return out
    if action == "resume":
        if stage == "needs-info":
            code, out = sh("job", "advance", job_id, "intake")
            if code != 0:
                say(f"{job_id}: {out}")
                return None
        return job_id
    return None


def triage(row: List[str], tried: set) -> None:
    """A `triage` queue row: run the triage agent on one suggestion, then publish it.

    Takes no slot and never moves the job. Each suggestion is tried once per run.
    """
    m = re.match(r"suggestion (\d+)\b", row[4] if len(row) > 4 else "")
    if not m or (row[2], m.group(1)) in tried or _limit:
        return
    job_id, k = row[2], m.group(1)
    tried.add((job_id, k))
    try:
        reply = agent(job_id, "triage", extra=("--suggestion", k))
    except (Stop, Limit) as e:
        say(f"{job_id}: triage of suggestion {k} failed: {e}")
        return
    code, out = sh("job", "triaged", job_id, k)
    say(f"{job_id}: triage → {reply}" if code == 0 else f"{job_id}: triage of suggestion {k} failed: {out}")
    if code == 0:
        say(out)


def run(task: Optional[str] = None, poll: float = 0, background: bool = False) -> int:
    touched: List[str] = []
    tried: set = set()  # suggestions triaged (or tried) in this run
    sync_sources(force=True)
    for r in queue_rows():
        if r[0] == "error":
            say(f"source {r[1]}: {r[4]}")
    if task:
        task = f"gh:{task}" if task.isdigit() else task
        rows = [r for r in queue_rows() if r[1] == task]
        for r in rows:
            if r[0] == "triage":
                triage(r, tried)
        rows = [r for r in rows if r[0] != "triage"]
        row = rows[0] if rows else ["new", task, "-", "-", ""]
        if row[0] in ("wait", "skip", "hold"):
            say(f"{task}: {row[0]}: {row[4] if len(row) > 4 else ''}")
            return 0
        job_id = start(row)
        if job_id:
            touched.append(job_id)
            safe_drive(job_id)
    else:
        active: dict = {}
        seen: set = set()  # issues handled in this run: a stopped job isn't retried in a loop
        with ThreadPoolExecutor(max_workers=32) as pool:
            while True:
                rows: List[List[str]] = []
                if not _limit:  # after a limit, start nothing new
                    sync_sources()
                    rows = queue_rows()
                for row in rows:
                    if row[0] == "triage":
                        triage(row, tried)
                    if row[0] in ("new", "resume") and row[1] not in seen:
                        seen.add(row[1])
                        job_id = start(row)
                        if job_id and job_id not in active:
                            touched.append(job_id)
                            active[job_id] = (row[1], pool.submit(safe_drive, job_id))
                        elif not job_id:
                            seen.discard(row[1])
                done = [j for j, (_, f) in active.items() if f.done()]
                for j in done:
                    issue_n, f = active.pop(j)
                    if f.result() not in ("stopped", "crashed"):
                        seen.discard(issue_n)  # it waits or ended; a later poll may resume it
                if not active and not done:
                    wait = limit_wait(background) if _limit and poll else 0
                    if wait:
                        again = (datetime.now(timezone.utc) + timedelta(seconds=wait)).strftime("%Y-%m-%dT%H:%M:%SZ")
                        say(f"{_limit[0]}; waiting {wait:g}s before polling again (at {again})")
                        time.sleep(wait)
                        _limit.clear()  # jobs it stopped left `seen`, so this poll resumes them
                        continue
                    if not poll or _limit:
                        break
                    time.sleep(poll)
                elif not done:
                    time.sleep(2)
    if _limit:
        e = _limit[0]
        say(f"{e}; resume with factory/bin/run --task {e.task}")
        return 3
    sync_sources(force=True)  # deliver what the jobs said to MCP sources
    if touched:
        say(must("job", "summary", *dict.fromkeys(touched)))
    waits = [r for r in queue_rows() if r[0] == "wait"]
    for r in waits:
        say(f"waiting on a human: {r[1]} {r[2]} ({r[3]}): {r[4]}")
    return 0
