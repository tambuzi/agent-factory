"""Run one factory agent headless, on Claude Code or Kiro CLI.

Used by `factory/bin/agent` (one agent) and `factory/bin/run` (the whole pipeline).
Inside an interactive Claude Code session the /factory skill spawns Claude agents as
subagents instead, and calls `factory/bin/agent` only for roles routed to Kiro.

- claude: `claude -p --agent <role>`; agents come from .claude/agents/ (rendered).
          The JSON result carries the session id (to resume the builder) and the cost.
- kiro:   `kiro-cli chat --no-interactive --agent factory-<role>`; agents come from
          .kiro/agents/ (rendered). Resuming continues the last session in the working
          directory, so the builder runs from its worktree.
- fake:   FACTORY_FAKE_AGENT=<script> is run as `<script> <role> <prompt>` with the job
          folder in the environment. Tests use it to drive the pipeline without a model.
"""

from __future__ import annotations

import json
import os
import shlex
import uuid
from pathlib import Path
from typing import List, Optional

from .common import CONFIG, REPO, Refused, run
from .render import load_roles

MCP_SERVERS = ("graphskill", "aos", "qa-review")


class Result:
    def __init__(self, reply: str, cost_usd: Optional[float], session_id: Optional[str],
                 exit_code: int, runtime: str, model: Optional[str], text: str = ""):
        self.reply, self.cost_usd, self.session_id = reply, cost_usd, session_id
        self.exit_code, self.runtime, self.model = exit_code, runtime, model
        self.text = text or reply  # the agent's whole final message


def _settings(runtime: str) -> dict:
    return (CONFIG.get("runtimes") or {}).get(runtime) or {}


def _timeout(runtime: str) -> float:
    return float(_settings(runtime).get("timeout_min", 60)) * 60


def _last_line(text: str) -> str:
    lines = [l.strip() for l in (text or "").strip().splitlines() if l.strip()]
    return lines[-1] if lines else ""


def claude_argv(role: str, prompt: str, model: Optional[str], session_id: Optional[str],
                resume: bool) -> List[str]:
    s = _settings("claude")
    roles = load_roles()
    if role not in roles:
        raise Refused(f"no role {role!r} in factory/roles/")
    tools = roles[role].claude_tools()
    argv = [s.get("bin") or "claude", "-p", "--agent", role,
            "--output-format", "json",
            "--permission-mode", s.get("permission_mode", "acceptEdits"),
            "--allowedTools", *tools]
    if model:
        argv += ["--model", model]
    if resume and session_id:
        argv += ["--resume", session_id]
    elif session_id:
        argv += ["--session-id", session_id]
    argv += [str(a) for a in s.get("extra_args") or []]
    return argv + ["--", prompt]


def kiro_argv(role: str, prompt: str, model: Optional[str], resume: bool) -> List[str]:
    s = _settings("kiro")
    argv = [s.get("bin") or "kiro-cli", "chat", "--no-interactive", "--agent", f"factory-{role}"]
    kiro_model = (s.get("models") or {}).get(model or "", None) if model else None
    if kiro_model:
        argv += ["--model", kiro_model]
    if resume:
        argv.append("--resume")
    argv += [str(a) for a in s.get("extra_args") or []]
    return argv + ["--", prompt]


def invoke(role: str, prompt: str, *, job_folder: Path, cwd: Path, model: Optional[str] = None,
           runtime: str = "claude", session_id: Optional[str] = None, resume: bool = False) -> Result:
    """Run the agent to completion. The reply is its last line (agents reply with one line)."""
    env = dict(os.environ, FACTORY_JOB_FOLDER=str(job_folder), FACTORY_ROLE=role)
    fake = os.environ.get("FACTORY_FAKE_AGENT")
    if fake:
        res = run(shlex.split(fake) + [role, prompt], cwd=cwd, check=False, env=env, timeout=600)
        return Result(_last_line(res.stdout), 0.0, None, res.returncode, "fake", model, res.stdout)

    if runtime == "claude":
        sid = session_id or str(uuid.uuid4())
        argv = claude_argv(role, prompt, model, sid, resume)
        res = run(argv, cwd=cwd, check=False, env=env, timeout=_timeout("claude"))
        try:
            data = json.loads(res.stdout)
            text = str(data.get("result", ""))
            return Result(_last_line(text), data.get("total_cost_usd"), data.get("session_id") or sid,
                          res.returncode if not data.get("is_error") else 1, "claude", model, text)
        except (json.JSONDecodeError, AttributeError):
            return Result(_last_line(res.stdout or res.stderr), None, sid, res.returncode or 1, "claude", model)

    if runtime == "kiro":
        argv = kiro_argv(role, prompt, model, resume)
        res = run(argv, cwd=cwd, check=False, env=env, timeout=_timeout("kiro"))
        return Result(_last_line(res.stdout), None, None, res.returncode, "kiro", model, res.stdout)

    raise Refused(f"unknown runtime {runtime!r}: use claude or kiro")
