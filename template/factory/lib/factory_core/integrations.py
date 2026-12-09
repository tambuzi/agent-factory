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


# ---- qa-review acceptance tests (UACs) ---------------------------------------
# The spec's criteria are task text. The builder saves them as qa/uac/<job id>.feature;
# the gate passes qa-review only the slug, the worktree and the host, as an argv list,
# and every piece of UAC text it writes into Markdown goes through `uac_cell`.

UAC_VERDICTS = {"pass": "ACCEPTED", "fail": "NOT ACCEPTED", "incomplete": "INCOMPLETE"}
CELL_MAX = 160


def acceptance() -> bool:
    """config.json integrations.qa_review.acceptance: the gate runs the spec's UACs."""
    return settings("qa_review").get("acceptance") is True


def uac_cell(text, limit: int = CELL_MAX) -> str:
    """UAC text made safe for one Markdown table cell (and a PR comment)."""
    s = " ".join(str(text if text is not None else "").splitlines())
    s = s[:limit - 1] + "…" if len(s) > limit else s
    for a, b in (("&", "&amp;"), ("<", "&lt;"), (">", "&gt;"), ("`", "&#96;"), ("|", "\\|")):
        s = s.replace(a, b)
    return s


class UACResult:
    def __init__(self, verdict: str, reason: str = "", run_id: Optional[str] = None,
                 uacs: Optional[List[dict]] = None, html: Optional[Path] = None, pdf: Optional[Path] = None):
        self.verdict, self.reason, self.run_id = verdict, reason, run_id
        self.uacs, self.html, self.pdf = uacs or [], html, pdf

    def data(self) -> dict:
        return {"verdict": self.verdict, "reason": self.reason, "run_id": self.run_id, "uacs": self.uacs}


def _uac_rows(data: dict) -> List[dict]:
    changed = {str(e.get("uac")) for e in data.get("changed_after_failing") or [] if isinstance(e, dict)}
    rows = []
    for u in data.get("uacs") or []:
        status = str(u.get("status", ""))
        if u.get("proposed") and status == "failed":
            status = "not met"
        if str(u.get("id")) in changed:
            status = "changed after failing"
        error = next((str(t.get("error")) for t in u.get("tests") or []
                      if isinstance(t, dict) and t.get("error")), "")
        reason = error.strip().splitlines()[0][:CELL_MAX] if error.strip() else ""
        rows.append({"id": str(u.get("id", "")), "name": str(u.get("name", "")), "status": status, "reason": reason})
    return rows


def uac_run(worktree: Path, slug: str, host: str) -> UACResult:
    """`qa-review uac run <slug> <worktree> --host <host>`: the committed UACs against the app."""
    try:
        if not available("qa_review"):
            return UACResult("ERROR", "qa-review is not available")
    except Refused as e:
        return UACResult("ERROR", str(e))
    argv = command("qa_review") + ["uac", "run", slug, str(worktree), "--host", host, "--format", "pdf,html"]
    timeout = float(settings("qa_review").get("timeout_min", 30)) * 60
    try:
        res = run(argv, cwd=worktree, check=False, timeout=timeout)
    except Refused as e:
        return UACResult("ERROR", f"qa-review uac run could not run: {e}")
    paths = {}
    for line in res.stdout.splitlines():
        kind, _, value = line.partition(": ")
        if kind in ("html", "pdf") and value.strip():
            paths[kind] = Path(value.strip())
    tail = " ".join((res.stderr or res.stdout).strip().splitlines()[-3:])[:300]
    if res.returncode == 2 or "html" not in paths:
        return UACResult("ERROR", f"qa-review uac run failed (exit {res.returncode}): {tail}")
    try:
        data = json.loads((paths["html"].parent / "run.json").read_text())
    except (OSError, ValueError) as e:
        return UACResult("ERROR", f"qa-review uac run wrote no readable run.json: {e}")
    verdict = UAC_VERDICTS.get(str(data.get("verdict")), "ERROR")
    reasons = [] if verdict == "ACCEPTED" else [f"qa-review verdict {data.get('verdict')}"]
    pdf = paths.get("pdf")
    if not pdf or not pdf.exists():
        pdf = None
        note = next((ln[len("report: "):] for ln in (res.stderr or "").splitlines() if ln.startswith("report: ")),
                    "qa-review produced no PDF")
        reasons.append(note)
    return UACResult(verdict, "; ".join(reasons), data.get("id"), _uac_rows(data), paths["html"], pdf)


def uac_section(result: dict, files: List[str], heading: str = "## Acceptance tests (UAC)") -> str:
    """The verdict, one escaped table row per UAC and the report files, as Markdown."""
    verdict = uac_cell(result.get("verdict"), 40)
    reason = uac_cell(result.get("reason"), 300)
    out = [heading, "", f"Verdict: {verdict}" + (f". {reason}" if reason else ""), ""]
    rows = result.get("uacs") or []
    if rows:
        out += ["| UAC | Criterion | Status | Reason |", "|---|---|---|---|"]
        out += [f"| {uac_cell(u.get('id'), 40)} | {uac_cell(u.get('name'))} | {uac_cell(u.get('status'), 40)} "
                f"| {uac_cell(u.get('reason'))} |" for u in rows]
        out.append("")
    out.append("Report: " + (", ".join(files) if files else "none saved."))
    return "\n".join(out)
