"""The three tools the factory builds on. Each is optional: when one is missing the
factory still runs, and says so in the files it writes.

- graphskill  (code knowledge graph): repo map for intake/spec, worktree indexing so
              qa-review's impact analysis sees the branch, MCP tools for every agent.
- agenticOS   (`aos`, shared memory + lessons): the project's memory, rules and lessons
              go into every job's context.md; the learner writes back what a job taught.
- qa-review   (deterministic QA + review packets): part of the gate's verdict; its review
              packet (diff + impact + flags + lessons) is the reviewers' starting point.

All settings live in config.json `integrations`. `enabled` is "auto" (use it when the
command is on PATH), true (required: a missing tool is an error) or false.
"""

from __future__ import annotations

import json
import shlex
import shutil
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .common import CONFIG, JOBS, REPO, Refused, run, write_atomic

NAMES = ("graphskill", "agenticos", "qa_review")
LESSONS_FALLBACK = JOBS / "_lessons.md"


def settings(name: str) -> dict:
    return (CONFIG.get("integrations") or {}).get(name) or {}


def command(name: str) -> List[str]:
    default = {"graphskill": "graphskill", "agenticos": "aos", "qa_review": "qa-review"}[name]
    return shlex.split(str(settings(name).get("command") or default))


def status(name: str) -> Tuple[bool, str]:
    """(usable, why)."""
    enabled = settings(name).get("enabled", "auto")
    if enabled is False or enabled == "false":
        return False, "disabled in config.json"
    cmd = command(name)
    found = shutil.which(cmd[0]) or (Path(cmd[0]).exists() and cmd[0])
    if found:
        return True, f"on ({' '.join(cmd)})"
    if enabled is True or enabled == "true":
        raise Refused(f"{name} is required by config.json but `{cmd[0]}` isn't on PATH")
    return False, f"off (`{cmd[0]}` not on PATH)"


def available(name: str) -> bool:
    try:
        return status(name)[0]
    except Refused:
        raise


def report() -> Dict[str, str]:
    out = {}
    for n in NAMES:
        try:
            out[n] = status(n)[1]
        except Refused as e:
            out[n] = f"ERROR: {e}"
    return out


# ---- graphskill --------------------------------------------------------------


def repo_map(root: Path = REPO) -> Optional[str]:
    if not available("graphskill"):
        return None
    budget = str(settings("graphskill").get("map_budget", 2000))
    try:
        res = run(command("graphskill") + ["map", str(root), "--budget", budget], check=False, timeout=180)
    except Refused:
        return None
    return res.stdout.strip() if res.returncode == 0 and res.stdout.strip() else None


def index(root: Path) -> str:
    """Refresh the graph for a worktree, so impact analysis sees the branch. Returns a note."""
    if not available("graphskill"):
        return "graphskill: off"
    if not settings("graphskill").get("index_worktrees", True):
        return "graphskill: worktree indexing off"
    try:
        res = run(command("graphskill") + ["index", str(root)], check=False, timeout=900)
    except Refused as e:
        return f"graphskill: index failed ({e})"
    return "graphskill: indexed" if res.returncode == 0 else f"graphskill: index failed (exit {res.returncode})"


# ---- agenticOS ---------------------------------------------------------------


def aos_context(root: Path = REPO) -> Optional[str]:
    if not available("agenticos"):
        return None
    try:
        res = run(command("agenticos") + ["context", "--project", str(root)], check=False, timeout=60)
    except Refused:
        return None
    text = (res.stdout or "").strip()
    if res.returncode != 0 or not text or "is not linked to agenticOS" in text:
        return None
    return text


def aos_capture(transcript: Path, tool: str = "claude") -> str:
    """Queue an agent transcript for agenticOS's session learner (best effort)."""
    if not available("agenticos") or not settings("agenticos").get("learn", True):
        return "agenticos: learning off"
    try:
        res = run(command("agenticos") + ["lessons", "capture", "--tool", tool, "--transcript", str(transcript),
                                          "--project-dir", str(REPO)], check=False, timeout=60)
    except Refused as e:
        return f"agenticos: capture failed ({e})"
    return "agenticos: transcript queued" if res.returncode == 0 else f"agenticos: capture exit {res.returncode}"


def snapshot_context(job_dir: Path) -> Path:
    """context.md: what every agent of this job should know before reading code."""
    parts = ["# Job context",
             "",
             "Background for every agent of this job, gathered when the job started. Facts here",
             "come from the team's memory and the code graph; the spec and the code win if they disagree.",
             ""]
    ctx = aos_context()
    parts += ["## Team memory, rules and lessons (agenticOS)", "",
              ctx if ctx else "_agenticOS is not available or this project isn't linked (`aos link`)._", ""]
    if LESSONS_FALLBACK.exists():
        lessons = LESSONS_FALLBACK.read_text().strip().splitlines()
        parts += ["## Factory lessons (local)", "", "\n".join(lessons[-60:]), ""]
    rmap = repo_map()
    parts += ["## Code map (graphskill)", "",
              f"```\n{rmap}\n```" if rmap else "_graphskill is not available; use search and read tools._", ""]
    path = job_dir / "context.md"
    write_atomic(path, "\n".join(parts))
    return path


# ---- qa-review ---------------------------------------------------------------


class QAResult:
    def __init__(self, verdict: str, ok: bool, run_id: Optional[str], reasons: List[str],
                 report_md: str, packet_md: str, note: str):
        self.verdict, self.ok, self.run_id, self.reasons = verdict, ok, run_id, reasons
        self.report_md, self.packet_md, self.note = report_md, packet_md, note


def qa_run(worktree: Path, base: str, mode: Optional[str] = None,
           host: Optional[str] = None) -> Optional[QAResult]:
    """Run qa-review on the branch. None when qa-review is off.

    mode: "rules" (security rules + impact; checks.sh stays the test runner),
          "quick" (+ tests related to the change), "full" (+ e2e/API against `host`).
    host: the URL the tests target. Default: config `host`, unless that is "local"
          (the gate then starts the app with factory/serve.sh and passes its URL).
    """
    if not available("qa_review"):
        return None
    s = settings("qa_review")
    mode = mode or s.get("mode", "rules")
    argv = command("qa_review") + ["run", str(worktree), "--base", base, "--format", "json",
                                   "--fail-on", s.get("fail_on", "block")]
    if mode == "rules":
        argv.append("--no-checks")
    else:
        argv += ["--level", "quick" if mode == "quick" else "full"]
    host = host or (s.get("host") if s.get("host") != "local" else None)
    if host and mode == "full":
        argv += ["--host", str(host)]
    timeout = float(s.get("timeout_min", 30)) * 60
    try:
        res = run(argv, cwd=worktree, check=False, timeout=timeout)
    except Refused as e:
        return QAResult("error", False, None, [str(e)], "", "", f"qa-review could not run: {e}")
    try:
        data = json.loads(res.stdout)
    except json.JSONDecodeError:
        tail = "\n".join((res.stdout + res.stderr).strip().splitlines()[-20:])
        return QAResult("error", False, None, [f"exit {res.returncode}"], "", "",
                        f"qa-review failed (exit {res.returncode}):\n{tail}")
    run_id = data.get("id")
    verdict = data.get("verdict", "error")
    reasons = [str(r) for r in data.get("reasons") or []]

    def text(cmd: str) -> str:
        r = run(command("qa_review") + [cmd, str(worktree)] + (["--run", run_id] if run_id else []),
                cwd=worktree, check=False, timeout=120)
        return r.stdout if r.returncode == 0 else f"(qa-review {cmd} failed: {r.stderr.strip()})"

    return QAResult(verdict, res.returncode == 0, run_id, reasons, text("report"), text("packet"),
                    f"qa-review {mode}: {verdict}")
