"""Run the project locally, from a job's worktree, for the tests that need a live app.

qa-review's e2e (Playwright), API (Schemathesis) and UAC checks run against a host. A
factory job has no deployed environment, so the gate starts the branch's own app with
`factory/serve.sh` (from the main checkout, like checks.sh: a branch can't change how
it is judged), waits until it answers, hands qa-review `http://127.0.0.1:<port>`, and
stops it afterwards.

serve.sh runs in the foreground with the worktree as its working directory and gets:
  PORT, FACTORY_PORT      the port to listen on (one per job, from config.json `ports`)
  FACTORY_HOST            http://127.0.0.1:<port>
  FACTORY_JOB             the job id
  COMPOSE_PROJECT_NAME    factory-<job id>, so `docker compose` stacks don't collide
Its whole process group is stopped when the tests end; `serve.stop` (optional) runs
after that for anything the group doesn't own (e.g. `docker compose down -v`).
"""

from __future__ import annotations

import os
import signal
import subprocess
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

from .common import CONFIG, FACTORY, Refused, port_for

PORT_OFFSET = 5  # builder and reviewers use offsets 0-3


def settings() -> dict:
    return CONFIG.get("serve") or {}


def wanted() -> bool:
    """The gate starts the app when qa-review runs in full mode or runs the acceptance
    tests (`acceptance`), with host "local"."""
    qa = (CONFIG.get("integrations") or {}).get("qa_review") or {}
    return (qa.get("mode") == "full" or qa.get("acceptance") is True) and qa.get("host") == "local"


def script() -> Path:
    return FACTORY / str(settings().get("cmd") or "serve.sh")


def placeholder() -> bool:
    return "has no serve command yet" in script().read_text() if script().exists() else True


# The app is on 127.0.0.1: never ask a proxy (HTTP_PROXY, macOS system settings) for it.
_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _answers(url: str) -> bool:
    try:
        with _DIRECT.open(url, timeout=3) as r:
            return r.status < 500
    except urllib.error.HTTPError as e:
        return e.code < 500
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _stop(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    for sig, wait in ((signal.SIGTERM, 20), (signal.SIGKILL, 5)):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            return
        try:
            proc.wait(timeout=wait)
            return
        except subprocess.TimeoutExpired:
            continue


@contextmanager
def local_app(worktree: Path, job_id: str, log: Path) -> Iterator[str]:
    """Start the app from the worktree; yield its URL once it answers; always stop it."""
    s = settings()
    if not script().exists():
        raise Refused(f"{script()} doesn't exist: add the command that starts this project")
    port = port_for(job_id, PORT_OFFSET)
    host = f"http://127.0.0.1:{port}"
    env = dict(os.environ, PORT=str(port), FACTORY_PORT=str(port), FACTORY_HOST=host,
               FACTORY_JOB=job_id, COMPOSE_PROJECT_NAME=f"factory-{job_id}".lower())
    log.parent.mkdir(parents=True, exist_ok=True)
    out = log.open("w")
    proc = subprocess.Popen(["bash", str(script())], cwd=str(worktree), env=env, stdout=out,
                            stderr=subprocess.STDOUT, start_new_session=True)
    try:
        health = host + "/" + str(s.get("health") or "/").lstrip("/")
        deadline = time.monotonic() + float(s.get("ready_timeout_sec", 180))
        while not _answers(health):
            if proc.poll() is not None:
                raise Refused(f"serve.sh exited with {proc.returncode} before {health} answered; see {log.name}")
            if time.monotonic() > deadline:
                raise Refused(f"{health} didn't answer within {s.get('ready_timeout_sec', 180)}s; see {log.name}")
            time.sleep(1)
        yield host
    finally:
        _stop(proc)
        stop: Optional[str] = s.get("stop")
        if stop:
            subprocess.run(["bash", "-c", stop], cwd=str(worktree), env=env, stdout=out,
                           stderr=subprocess.STDOUT, timeout=300, check=False)
        out.close()
