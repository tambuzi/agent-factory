"""The notify hook: run config.json `notify.command` when a job enters a listed stage.

`jobs.advance` records the new stage with `record`; `jobs.save` calls `send` once job.json
is written. The command comes only from config.json, runs without a shell, and gets the
event in FACTORY_* variables and a two-line message on stdin, never in its arguments.
It is best-effort: a failure is logged to notify.log in the job folder and never raised.
"""

from __future__ import annotations

import os
import shlex
import signal
import subprocess
import sys
from typing import Dict, List

from . import events
from .common import CONFIG, REPO, job_dir, now

DEFAULT_STAGES = ["spec-review", "needs-info", "needs-human", "ready", "merged", "rejected"]

_pending: Dict[str, str] = {}


def _cfg() -> dict:
    return CONFIG.get("notify") or {}


def record(job: dict, stage: str) -> None:
    """Remember that `job` moved to `stage`; `send` runs the hook after the job is saved."""
    if _cfg().get("command") and stage in _cfg().get("stages", DEFAULT_STAGES):
        _pending[job["id"]] = stage


def message(job: dict, stage: str) -> str:
    """Two lines: what happened, and what to do next."""
    jid, pr = job["id"], job.get("pr")
    happened, next_step = {
        "needs-info": ("intake has questions for the task's author", "answer the questions on the task"),
        "spec-review": ("the spec is ready for review",
                        f"approve the spec (factory/bin/job approve-spec {jid}) "
                        f"or send changes (factory/bin/job feedback {jid})"),
        "needs-human": ("the job needs a human",
                        f"read the factory's comment on PR #{pr}, then merge it "
                        f"or send feedback (factory/bin/job feedback {jid})" if pr else
                        f"read decision.md in the job folder, then send feedback "
                        f"(factory/bin/job feedback {jid}) or reject it (factory/bin/job reject {jid})"),
        "ready": ("the work is approved", f"merge PR #{pr}"),
        "merged": (f"PR #{pr} is merged", "nothing to do"),
        "rejected": ("the job was rejected", "nothing to do"),
    }.get(stage, (f"the job moved to {stage}", "nothing to do"))
    title = " ".join(str(job.get("title") or "").splitlines())
    return f'{job["issue"]} "{title}" (job {jid}): {happened}.\nNext: {next_step}.\n'


def _argv(cmd: str) -> List[str]:
    parts = shlex.split(cmd)
    if parts and not parts[0].startswith("/") and (REPO / parts[0]).exists():
        parts[0] = str(REPO / parts[0])
    return parts


def send(job: dict) -> None:
    """Run the hook for the stage `record` saw for this job, if any. Never raises."""
    stage = _pending.pop(job["id"], None)
    if not stage:
        return
    try:
        _run(job, stage)
    except Exception as e:  # the notifier must never fail the job
        print(f"notify: {type(e).__name__}: {e}", file=sys.stderr)


def _run(job: dict, stage: str) -> None:
    cfg = _cfg()
    cmd = str(cfg.get("command") or "")
    timeout = float(cfg.get("timeout_sec", 10))
    env = dict(os.environ,
               FACTORY_JOB_ID=job["id"], FACTORY_TASK_KEY=job["issue"],
               FACTORY_TASK_TITLE=str(job.get("title") or ""), FACTORY_STAGE=stage,
               FACTORY_TASK_URL=job.get("issue_url") or "", FACTORY_PR_URL=job.get("pr_url") or "")
    log_path = job_dir(job["id"]) / "notify.log"
    with open(log_path, "a") as log:
        log.write(f"{now()} {stage}: {cmd}\n")
        log.flush()
        try:
            argv = _argv(cmd)
            if not argv:
                raise ValueError("empty command")
            proc = subprocess.Popen(argv, cwd=str(REPO), env=env, stdin=subprocess.PIPE,
                                    stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        except (OSError, ValueError) as e:
            result = f"failed to start: {e}"
        else:
            try:
                proc.communicate(message(job, stage).encode(), timeout=timeout)
                result = f"exit {proc.returncode}"
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    proc.kill()
                proc.wait()
                result = f"timed out after {timeout:g}s"
        with open(log_path, "rb") as f:
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                log.write("\n")
        log.write(result + "\n")
    events.append(job["id"], "notify", stage=stage, result=result)
    if result != "exit 0":
        print(f"notify: {result} (see {log_path})", file=sys.stderr)
