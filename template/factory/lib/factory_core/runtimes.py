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
import re
import shlex
import uuid
from pathlib import Path
from typing import List, Optional

from .common import BIN, CONFIG, REPO, Refused, run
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


# Account usage / rate limit wording, as the runtimes print it when they stop.
_LIMIT = re.compile(r"you['\u2019]?ve hit your .*limit|usage limit (reached|exceeded)|rate limit (reached|exceeded)"
                    r"|rate_limit_error|rate limited|too many requests|\b429\b", re.I)
_RESETS = re.compile(r"resets\b([^\u00b7\n]*)", re.I)


def limit_reached(text: str) -> Optional[str]:
    """None when `text` doesn't report a usage or rate limit; else its reset time, or "" without one.

    Only the last 3 non-empty lines count, so an agent that merely discusses rate limits
    earlier in its message isn't mistaken for one that hit a limit."""
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()][-3:]
    if not any(_LIMIT.search(l) for l in lines):
        return None
    for line in lines:
        m = _RESETS.search(line)
        if m and m.group(1).strip():
            return m.group(1).strip()
    return ""


def _with_stderr(res) -> str:
    """stdout, plus stderr when the run failed: that's where runtimes report rate-limit errors."""
    if res.returncode != 0 and (res.stderr or "").strip():
        return f"{res.stdout or ''}\n{res.stderr}"
    return res.stdout or ""


# Every role hook (render.HOOKS) as a headless Claude settings entry: hook name ->
# (event, matcher or None, command, timeout in seconds or None). Commands are absolute
# paths into the main checkout's factory/bin, so they work from any cwd.
HEADLESS_HOOKS = {
    # the checks take minutes; a hook that times out would never nudge
    "stop-gate": ("Stop", None, shlex.quote(str(BIN / "gate")) + " --hook", 1800),
    "triage-guard": ("PreToolUse", "*", shlex.quote(str(BIN / "triage-guard")), None),
}


def headless_hook(name: str) -> dict:
    """The `hooks` settings entry that runs role hook `name` in a `claude -p` run."""
    event, matcher, command, timeout = HEADLESS_HOOKS[name]
    hook = {"type": "command", "command": command}
    if timeout:
        hook["timeout"] = timeout
    entry = {"matcher": matcher} if matcher else {}
    entry["hooks"] = [hook]
    return {event: [entry]}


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
    hooks = {}
    for name in roles[role].hooks:
        for event, entries in headless_hook(name).items():
            hooks.setdefault(event, []).extend(entries)
    if hooks:
        # `claude -p --agent` ignores hooks in the agent's frontmatter; --settings hooks always run
        argv += ["--settings", json.dumps({"hooks": hooks})]
    if "triage-guard" in roles[role].hooks:
        # its output is posted publicly: keep the host's user-level CLAUDE.md, hooks and context out
        argv += ["--setting-sources", "project"]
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
           runtime: str = "claude", session_id: Optional[str] = None, resume: bool = False,
           env_extra: Optional[dict] = None) -> Result:
    """Run the agent to completion. The reply is its last line (agents reply with one line)."""
    env = dict(os.environ, FACTORY_JOB_FOLDER=str(job_folder), FACTORY_ROLE=role, **(env_extra or {}))
    fake = os.environ.get("FACTORY_FAKE_AGENT")
    if fake:
        res = run(shlex.split(fake) + [role, prompt], cwd=cwd, check=False, env=env, timeout=600)
        return Result(_last_line(res.stdout), 0.0, None, res.returncode, "fake", model, _with_stderr(res))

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
        return Result(_last_line(res.stdout), None, None, res.returncode, "kiro", model, _with_stderr(res))

    raise Refused(f"unknown runtime {runtime!r}: use claude or kiro")
