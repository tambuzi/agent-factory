"""`factory/bin/run --background`, `--status` and `--stop`: a detached polling run, its pid
file and log under factory/run/, the single-instance guard and the process-group stop."""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from conftest import sh


def run_dir(project):
    return project.root / "factory" / "run"


def log(project):
    p = run_dir(project) / "run.log"
    return f"--- factory/run/run.log\n{p.read_text() if p.exists() else '(missing)'}"


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@pytest.fixture
def bg(project):
    """Starts background runs on demand; always stops them when the test ends."""
    started = []

    def start(*args):
        t0 = time.monotonic()
        res = project.bin("run", "--background", "--poll", "1", *args, check=False)
        assert time.monotonic() - t0 < 10, res.stdout + res.stderr
        m = re.fullmatch(r"run: started in the background \(pid (\d+), log factory/run/run\.log\)\n", res.stdout)
        assert res.returncode == 0 and m, res.stdout + res.stderr
        started.append(int(m.group(1)))
        return int(m.group(1))

    try:
        yield start
    finally:
        project.bin("run", "--stop", check=False)
        for pid in started:
            if alive(pid):
                try:
                    os.killpg(pid, 9)
                except ProcessLookupError:
                    pass


def test_background_starts_a_detached_run_with_a_pid_file(project, bg):
    pid = bg()
    assert alive(pid), log(project)
    assert os.getsid(pid) == pid, log(project)
    info = json.loads((run_dir(project) / "run.pid").read_text())
    assert set(info) >= {"pid", "started", "poll", "runtime", "log"}
    assert info["pid"] == pid and info["poll"] == 1 and info["runtime"] is None
    assert info["log"] == "factory/run/run.log" and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", info["started"])


def test_a_second_background_run_is_refused(project, bg):
    pid = bg()
    before = (run_dir(project) / "run.pid").read_text()
    res = project.bin("run", "--background", "--poll", "1", check=False)
    assert res.returncode == 1, res.stdout + res.stderr
    assert f"already running in the background (pid {pid})" in res.stderr
    assert (run_dir(project) / "run.pid").read_text() == before


def test_status_reports_the_run(project, bg):
    res = project.bin("run", "--status", check=False)
    assert (res.returncode, res.stdout) == (1, "not running\n")
    pid = bg()
    res = project.bin("run", "--status", check=False)
    assert res.returncode == 0, res.stdout + res.stderr + log(project)
    assert re.fullmatch(rf"running: pid {pid}, started \S+, poll 1(\.0)?s, runtime config, "
                        r"log factory/run/run\.log\n", res.stdout), res.stdout
    project.bin("run", "--stop")
    res = project.bin("run", "--status", check=False)
    assert (res.returncode, res.stdout) == (1, "not running\n")


def test_stop_ends_the_run_and_its_pid_file(project, bg):
    pid = bg()
    res = project.bin("run", "--stop", check=False)
    assert (res.returncode, res.stdout) == (0, f"stopped (pid {pid})\n"), res.stderr + log(project)
    assert not alive(pid)
    assert not (run_dir(project) / "run.pid").exists()
    res = project.bin("run", "--stop", check=False)
    assert (res.returncode, res.stdout) == (1, "not running\n")


def test_a_stale_pid_file_is_cleaned_up(project, bg):
    dead = subprocess.Popen(["true"])
    dead.wait()
    run_dir(project).mkdir(parents=True, exist_ok=True)
    pidfile = run_dir(project) / "run.pid"
    pidfile.write_text(json.dumps({"pid": dead.pid, "started": "2026-01-01T00:00:00Z", "poll": 1,
                                   "runtime": None, "log": "factory/run/run.log"}))
    res = project.bin("run", "--status", check=False)
    assert (res.returncode, res.stdout) == (1, "not running\n")
    assert not pidfile.exists()
    pidfile.write_text(json.dumps({"pid": dead.pid}))
    pid = bg()
    assert json.loads(pidfile.read_text())["pid"] == pid != dead.pid


def test_the_background_run_picks_up_tasks_added_later(project, bg):
    bg()
    time.sleep(2)
    project.add_issue(1)
    assert wait_ready(project), log(project)


def test_background_refuses_a_single_task(project):
    res = project.bin("run", "--background", "--task", "gh:1", check=False)
    assert res.returncode == 2 and res.stderr.startswith("run: "), res.stdout + res.stderr
    assert not (run_dir(project) / "run.pid").exists()
    res = project.bin("run", "--background", "--issue", "1", check=False)
    assert res.returncode == 2 and not (run_dir(project) / "run.pid").exists()


def test_git_ignores_the_run_folder(project, bg):
    bg()
    out = sh(["git", "status", "--porcelain", "--untracked-files=all"], project.root, project.env).stdout
    assert "factory/run" not in out, out + log(project)
    assert (run_dir(project) / "run.log").exists()


def test_help_documents_the_background_commands(project):
    out = project.bin("run", "--help").stdout
    for word in ("--background", "--status", "--stop", "factory/run/run.pid", "factory/run/run.log", "limit_wait_sec"):
        assert word in out


def wait_ready(project, seconds=120):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        jobs = project.jobs()
        if jobs and project.job(jobs[0])["stage"] == "ready":
            return True
        time.sleep(1)
    return False


def last_line(res):
    return res.stdout.strip().splitlines()[-1]


def test_a_background_run_waits_out_a_usage_limit(project, bg):
    project.config(limit_wait_sec=1)
    project.scene(limit={"builder": 1})
    project.add_issue(1)
    bg()
    assert wait_ready(project), log(project)
    assert re.search(r"^limit reached \(resets 3am\); waiting 1s before polling again "
                     r"\(at \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\)$", log(project), re.M), log(project)
    res = project.bin("run", "--status", check=False)
    assert res.returncode == 0, res.stdout + log(project)


def test_a_background_run_waits_out_a_limit_by_default(project, bg):
    project.scene(limit={"builder": 1})
    project.add_issue(1)
    bg()
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline and "waiting 1800s" not in log(project):
        time.sleep(1)
    assert "limit reached (resets 3am); waiting 1800s before polling again (at " in log(project), log(project)
    res = project.bin("run", "--status", check=False)
    assert res.returncode == 0, res.stdout + log(project)
    assert "resume with factory/bin/run" not in log(project)


def test_a_background_run_with_a_zero_wait_stops_at_a_limit(project, bg):
    project.config(limit_wait_sec=0)
    project.scene(limit={"builder": 1})
    project.add_issue(1)
    bg()
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline and project.bin("run", "--status", check=False).returncode == 0:
        time.sleep(1)
    assert project.bin("run", "--status", check=False).stdout == "not running\n", log(project)
    assert log(project).rstrip().endswith("limit reached (resets 3am); resume with factory/bin/run --task gh:1"), log(project)


@pytest.mark.parametrize("value,background,expected", [
    ("absent", False, 0), ("absent", True, 1800), (None, False, 0), (None, True, 1800),
    (0, False, 0), (0, True, 0), (5, False, 5), (5, True, 5), (True, True, 0), ("60", True, 0),
])
def test_limit_wait_resolves_the_config_value(tmp_path, value, background, expected):
    cfg = {} if value == "absent" else {"limit_wait_sec": value}
    (tmp_path / "factory").mkdir()
    (tmp_path / "factory" / "config.json").write_text(json.dumps(cfg))
    kit = Path(__file__).resolve().parents[1]
    code = f"from factory_core import driver; print(driver.limit_wait({background}))"
    env = dict(os.environ, PYTHONPATH=str(kit / "template" / "factory" / "lib"), FACTORY_REPO=str(tmp_path))
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=30)
    assert res.returncode == 0, res.stderr
    assert float(res.stdout) == expected


def test_a_polling_run_still_stops_on_a_limit_by_default(project):
    project.scene(limit={"builder": 1})
    project.add_issue(1)
    res = project.bin("run", "--poll", "1", check=False)
    assert res.returncode == 3, res.stdout + res.stderr
    assert last_line(res) == "limit reached (resets 3am); resume with factory/bin/run --task gh:1"


def test_a_one_shot_run_still_stops_on_a_limit_with_a_wait_set(project):
    project.config(limit_wait_sec=1)
    project.scene(limit={"builder": 1})
    project.add_issue(1)
    res = project.bin("run", "--issue", "1", check=False)
    assert res.returncode == 3, res.stdout + res.stderr
    assert last_line(res) == "limit reached (resets 3am); resume with factory/bin/run --task gh:1"
    assert "waiting" not in res.stdout


def test_config_and_docs_describe_the_background_run():
    kit = Path(__file__).resolve().parents[1]
    assert json.loads((kit / "template" / "factory" / "config.json").read_text())["limit_wait_sec"] is None
    for doc in ("README.md", "INSTALL.md", "DESIGN.md", "docs/PLAN.md", "template/.claude/skills/factory/SKILL.md",
                "template/.kiro/steering/factory.md"):
        text = (kit / doc).read_text()
        for word in ("--background", "--status", "--stop", "limit_wait_sec"):
            assert word in text, f"{doc} doesn't mention {word}"
