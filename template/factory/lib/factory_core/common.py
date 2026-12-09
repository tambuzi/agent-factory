"""Paths, config and small file helpers shared by every factory script.

Runs on the system python3 (3.9+), standard library only.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# <repo>/factory/lib/factory_core/common.py → <repo>
REPO = Path(os.environ.get("FACTORY_REPO") or Path(__file__).resolve().parents[3])
FACTORY = REPO / "factory"
JOBS = FACTORY / "jobs"
BIN = FACTORY / "bin"
ROLES = FACTORY / "roles"
MARKER = "<!-- factory -->"

STAGES = ("intake", "needs-info", "spec", "spec-review", "build", "gate", "review", "approve",
          "merging", "ready", "needs-human", "merged", "rejected")
TERMINAL = {"merged", "rejected"}
WAITING = {"needs-info", "spec-review", "needs-human", "ready"}


class Refused(Exception):
    """A move the factory won't make. The message says why."""


def die(tool: str, msg: str, code: int = 1) -> None:
    print(f"{tool}: {msg}", file=sys.stderr)
    sys.exit(code)


def load_config() -> dict:
    return json.loads((FACTORY / "config.json").read_text())


CONFIG = load_config() if (FACTORY / "config.json").exists() else {}


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def run(cmd: List[str], cwd: Path = REPO, check: bool = True, input: Optional[str] = None,
        timeout: Optional[float] = None, env: Optional[dict] = None) -> subprocess.CompletedProcess:
    try:
        res = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, input=input,
                             timeout=timeout, env=env)
    except FileNotFoundError:
        raise Refused(f"`{cmd[0]}` is not installed or not on PATH")
    except subprocess.TimeoutExpired:
        raise Refused(f"`{' '.join(cmd[:3])}` timed out after {timeout:.0f}s")
    if check and res.returncode != 0:
        raise Refused(f"`{' '.join(cmd)}` failed: {(res.stderr or res.stdout).strip()}")
    return res


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    tmp.replace(path)


def first_line(path: Path) -> Optional[str]:
    return path.read_text().split("\n", 1)[0].strip() if path.exists() else None


def header(path: Path) -> Dict[str, str]:
    """KEY: value lines at the top of an agent's file, up to the first blank line."""
    fields: Dict[str, str] = {}
    if not path.exists():
        return fields
    for line in path.read_text().splitlines():
        if not line.strip():
            break
        key, _, value = line.partition(":")
        fields[key.strip().upper()] = value.strip()
    return fields


def section(path: Path, heading: str) -> Optional[str]:
    """Body of a `## heading` section, or None."""
    m = re.search(rf"^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", path.read_text(), re.M | re.S)
    return m.group(1).strip() if m else None


def body_after_header(path: Path) -> str:
    """Everything after the header block (the first blank line)."""
    parts = path.read_text().split("\n\n", 1)
    return parts[1].strip() if len(parts) > 1 else ""


def parse_frontmatter(text: str) -> Tuple[Dict[str, str], str]:
    """Flat `key: value` frontmatter between --- lines. Returns (fields, body)."""
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---\n", 4)
    if end == -1:
        return {}, text
    fields: Dict[str, str] = {}
    for line in text[4:end].splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, _, value = line.partition(":")
        fields[key.strip()] = value.strip()
    return fields, text[end + 5:].lstrip("\n")


def csv(value: Optional[str]) -> List[str]:
    return [v.strip() for v in (value or "").split(",") if v.strip() and v.strip() != "none"]


def job_dir(job_id: str) -> Path:
    return JOBS / job_id


def job_number(job_id: str) -> int:
    return int(job_id.split("-", 1)[0])


def port_for(job_id: str, offset: int = 0) -> int:
    ports = CONFIG.get("ports", {"base": 5100, "step": 10})
    return ports["base"] + ports["step"] * job_number(job_id) + offset


def runtime_for(role: str, job: Optional[dict] = None) -> str:
    """claude | kiro for one role: job routing, then config runtime.roles, then the default.

    FACTORY_RUNTIME (set by `factory/bin/run --runtime`) overrides everything.
    """
    forced = os.environ.get("FACTORY_RUNTIME")
    if forced:
        return forced
    if job and (job.get("agents") or {}).get("runtime", {}).get(role):
        return job["agents"]["runtime"][role]
    rt = CONFIG.get("runtime", {})
    return rt.get("roles", {}).get(role) or rt.get("default", "claude")


def job_header(job: dict) -> str:
    """The first line of every agent prompt. Cost attribution searches for `Job folder: <path>/`."""
    return (f"Job: {job['id']}. Job folder: {job_dir(job['id'])}/. Main checkout: {REPO}. "
            f"Worktree: {job['worktree']}. Branch: {job['branch']}. "
            f"Base: origin/{CONFIG.get('base_branch', 'main')}. Task: {job['issue']}.")


def current_subtask(job: dict) -> Optional[dict]:
    """The sub-task being built, or None (no sub-tasks, a job from before them, or all done)."""
    k = job.get("subtask")
    return next((s for s in job.get("subtasks") or [] if s["n"] == k), None) if k else None


def subtask_line(job: dict) -> str:
    """The builder prompt's `Sub-task <k> of <n>: <title>.` ("" when no sub-task is current).

    Titles come from spec.md, a factory agent's file; they only ever become prompt text."""
    st = current_subtask(job)
    return f"Sub-task {st['n']} of {len(job['subtasks'])}: {st['title']}." if st else ""


def subtasks_line(job: dict) -> str:
    """The reviewer and approver prompt's list of sub-tasks and their commits ("" without sub-tasks)."""
    items = [f"{s['n']} {s['title']} ({', '.join(c[:7] for c in s['commits']) or 'no commits yet'})"
             for s in job.get("subtasks") or []]
    return f"Sub-tasks: {'; '.join(items)}." if items else ""
