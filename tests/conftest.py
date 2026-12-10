"""A throwaway project with a bare `origin`, the factory installed, a fake `gh` and a fake
`glab` on PATH and a fake agent runtime. Each factory script runs as a real subprocess against it."""

import json
import os
import random
import shutil
import socket
import stat
import subprocess
from pathlib import Path

import pytest

KIT = Path(__file__).resolve().parents[1]
FAKES = Path(__file__).resolve().parent / "fakes"


STEP = 10


def free_ports_base():
    """A `ports.base` whose job-001 range (base + 10 .. base + 19) is free right now, so served
    apps of different test projects never share a port.

    The range is drawn from 20000-32767, below the OS ephemeral ranges (macOS 49152+, Linux
    32768+): an ephemeral port that is free now can be taken by any outgoing connection
    before the gate's serve.sh binds it.
    """
    rng = random.SystemRandom()
    for _ in range(200):
        first = rng.randrange(20000, 32768 - STEP)
        held = []
        try:
            for port in range(first, first + STEP):
                held.append(socket.socket())
                held[-1].bind(("127.0.0.1", port))
            return first - STEP
        except OSError:
            continue
        finally:
            for s in held:
                s.close()
    raise RuntimeError("no free port range for the test project")


def sh(argv, cwd, env=None, input=None, check=True):
    res = subprocess.run([str(a) for a in argv], cwd=str(cwd), capture_output=True, text=True, env=env, input=input)
    if check and res.returncode != 0:
        raise AssertionError(f"{' '.join(map(str, argv))} failed ({res.returncode}):\n{res.stdout}\n{res.stderr}")
    return res


class Project:
    def __init__(self, root: Path, env: dict, state: Path, scenario: Path, glab: Path):
        self.root, self.env, self.state, self.scenario, self.glab = root, env, state, scenario, glab

    def bin(self, name, *args, check=True, input=None):
        return sh([self.root / "factory" / "bin" / name, *args], self.root, self.env, input=input, check=check)

    def gh_state(self):
        return json.loads(self.state.read_text())

    def glab_state(self):
        return json.loads(self.glab.read_text())

    def set_glab_state(self, s):
        self.glab.write_text(json.dumps(s))

    def add_issue(self, n, title="Add a feature file", labels=("factory",), body="Please add feature.txt."):
        s = self.gh_state()
        s["issues"][str(n)] = {"title": title, "body": body, "author": "alice", "labels": list(labels),
                               "state": "OPEN", "comments": []}
        self.state.write_text(json.dumps(s))

    def scene(self, **kw):
        self.scenario.write_text(json.dumps(kw))

    def config(self, **changes):
        p = self.root / "factory" / "config.json"
        cfg = json.loads(p.read_text())
        for k, v in changes.items():
            cfg[k] = v
        p.write_text(json.dumps(cfg, indent=2))
        sh(["git", "add", "factory/config.json"], self.root, self.env)
        sh(["git", "commit", "-q", "-m", "config"], self.root, self.env)
        sh(["git", "push", "-q", "origin", "main"], self.root, self.env)

    def serve_port(self, job_id):
        """The port the gate serves a job's app on (serve.PORT_OFFSET = 5)."""
        ports = json.loads((self.root / "factory" / "config.json").read_text())["ports"]
        return ports["base"] + ports["step"] * int(job_id.split("-")[0]) + 5

    def serve_log(self, job_id):
        """Every serve.log of the job, for assertion messages."""
        d = self.root / "factory" / "jobs" / job_id
        return "\n".join(f"--- {p.relative_to(d)}\n{p.read_text()}" for p in sorted(d.rglob("*serve.log")))

    def job(self, job_id):
        return json.loads((self.root / "factory" / "jobs" / job_id / "job.json").read_text())

    def jobs(self):
        d = self.root / "factory" / "jobs"
        return sorted(p.name for p in d.iterdir() if (p / "job.json").exists()) if d.exists() else []


@pytest.fixture
def project(tmp_path):
    tmp_path = tmp_path.resolve()
    origin, root, fakebin = tmp_path / "origin.git", tmp_path / "proj", tmp_path / "bin"
    fakebin.mkdir()
    for fake in ("gh", "glab"):
        shutil.copy(FAKES / fake, fakebin / fake)
        (fakebin / fake).chmod((fakebin / fake).stat().st_mode | stat.S_IEXEC)
    state, scenario = tmp_path / "gh.json", tmp_path / "scenario.json"
    state.write_text(json.dumps({"operator": "operator", "issues": {}, "prs": {}}))
    scenario.write_text("{}")
    glab = tmp_path / "glab.json"
    glab.write_text(json.dumps({"operator": {"id": 1, "username": "operator"}, "mrs": {}, "members": {}}))
    env = dict(os.environ,
               PATH=f"{fakebin}:{os.environ['PATH']}",
               FAKE_GH_STATE=str(state), FAKE_GLAB_STATE=str(glab), FAKE_SCENARIO=str(scenario),
               FACTORY_FAKE_AGENT=f"python3 {FAKES / 'agent.py'}",
               CLAUDE_CONFIG_DIR=str(tmp_path / "claude-config"),
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    env.pop("FACTORY_RUNTIME", None)
    env.pop("FACTORY_BACKGROUND", None)
    sh(["git", "init", "-q", "--bare", "-b", "main", origin], tmp_path)
    sh(["git", "clone", "-q", origin, root], tmp_path)
    (root / "README.md").write_text("# demo\n")
    (root / "AGENTS.md").write_text("# Agents\n\nRun `bash factory/checks.sh`.\n")
    sh(["git", "add", "."], root, env)
    sh(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init"], root)
    sh(["git", "push", "-q", "origin", "main"], root)

    sh(["python3", KIT / "bin" / "agent-factory", "install", root], root, env)
    (root / "factory" / "checks.sh").write_text("#!/usr/bin/env bash\nset -euo pipefail\ntest ! -f fail-gate\necho checks ok\n")
    cfg_path = root / "factory" / "config.json"
    cfg = json.loads(cfg_path.read_text())
    for name in cfg["integrations"]:
        cfg["integrations"][name]["enabled"] = False
    cfg["ports"] = {"base": free_ports_base(), "step": STEP}
    cfg_path.write_text(json.dumps(cfg, indent=2))
    sh(["git", "add", "."], root, env)
    sh(["git", "commit", "-q", "-m", "install factory"], root, env)
    sh(["git", "push", "-q", "origin", "main"], root, env)
    return Project(root, env, state, scenario, glab)
