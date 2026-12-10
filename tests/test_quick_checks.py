"""factory/checks-quick.sh: the builder's Stop hook runs it when present; the gate never does."""

import json

from conftest import sh


def setup_hook(project, tmp_path, job_id="007-demo"):
    """A job folder whose worktree is a directory, and a transcript whose first prompt names it."""
    worktree = tmp_path / "wt"
    worktree.mkdir()
    jobdir = project.root / "factory" / "jobs" / job_id
    jobdir.mkdir(parents=True)
    (jobdir / "job.json").write_text(json.dumps({"id": job_id, "worktree": str(worktree)}))
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text(json.dumps({"message": {"content": f"Job: {job_id}. Build the spec."}}) + "\n")
    return worktree, transcript


def write_scripts(project, tmp_path, checks_exit=0, quick=True, quick_exec=True):
    """checks.sh and checks-quick.sh that leave markers; the quick one records its cwd and FACTORY_BASE."""
    marks = {"checks": tmp_path / "checks-ran", "quick": tmp_path / "quick-ran"}
    (project.root / "factory" / "checks.sh").write_text(
        f"#!/usr/bin/env bash\ntouch '{marks['checks']}'\necho checks log\nexit {checks_exit}\n")
    q = project.root / "factory" / "checks-quick.sh"
    if quick:
        q.write_text(f"#!/usr/bin/env bash\nprintf '%s\\n%s\\n' \"$PWD\" \"$FACTORY_BASE\" > '{marks['quick']}'\n"
                     "echo quick log\nexit 1\n")
        q.chmod(0o755 if quick_exec else 0o644)
    return marks


def hook(project, event):
    return project.bin("gate", "--hook", input=json.dumps(event), check=False)


def test_hook_runs_the_quick_script_when_executable(project, tmp_path):
    worktree, transcript = setup_hook(project, tmp_path)
    marks = write_scripts(project, tmp_path)
    res = hook(project, {"transcript_path": str(transcript)})
    assert res.returncode == 2, res.stderr
    assert "factory/checks-quick.sh fails in your worktree (exit 1)" in res.stderr
    assert "The gate will reject this build" in res.stderr and "quick log" in res.stderr
    cwd, base = marks["quick"].read_text().splitlines()
    assert cwd == str(worktree.resolve()) and base == "origin/main"
    assert not marks["checks"].exists()


def test_hook_falls_back_to_checks_sh(project, tmp_path):
    _, transcript = setup_hook(project, tmp_path)
    for quick, quick_exec in ((False, False), (True, False)):
        for checks_exit in (1, 0):
            marks = write_scripts(project, tmp_path, checks_exit=checks_exit, quick=quick, quick_exec=quick_exec)
            marks["checks"].unlink(missing_ok=True)
            res = hook(project, {"transcript_path": str(transcript)})
            assert marks["checks"].exists() and not marks["quick"].exists(), (quick, checks_exit)
            if checks_exit:
                assert res.returncode == 2 and "factory/checks.sh fails in your worktree (exit 1)" in res.stderr
                assert "checks-quick" not in res.stderr and "checks log" in res.stderr
            else:
                assert res.returncode == 0, res.stderr


def test_hook_nudges_once(project, tmp_path):
    _, transcript = setup_hook(project, tmp_path)
    marks = write_scripts(project, tmp_path, checks_exit=1)
    res = hook(project, {"transcript_path": str(transcript), "stop_hook_active": True})
    assert res.returncode == 0, res.stderr
    assert not marks["checks"].exists() and not marks["quick"].exists()


def commit_quick(project, body):
    q = project.root / "factory" / "checks-quick.sh"
    q.write_text(body)
    q.chmod(0o755)
    sh(["git", "add", "factory/checks-quick.sh"], project.root, project.env)
    sh(["git", "commit", "-q", "-m", "quick checks"], project.root, project.env)
    sh(["git", "push", "-q", "origin", "main"], project.root, project.env)


def test_gate_never_runs_the_quick_script(project, tmp_path):
    marker = tmp_path / "quick-ran"
    commit_quick(project, f"#!/usr/bin/env bash\ntouch '{marker}'\nexit 1\n")
    project.add_issue(1)
    out = project.bin("run", "--issue", "1").stdout
    [job_id] = project.jobs()
    assert project.job(job_id)["stage"] == "ready", out
    d = project.root / "factory" / "jobs" / job_id
    assert (d / "round-1" / "checks.md").read_text().startswith("GATE: PASS")
    assert (d / "round-1" / "merge-checks.md").read_text().startswith("GATE: PASS")
    assert not marker.exists()


def test_editing_the_quick_script_fails_the_gate(project):
    commit_quick(project, "#!/usr/bin/env bash\nexit 0\n")
    project.scene(protected_rounds=[1], protected_file="factory/checks-quick.sh")
    project.add_issue(1)
    project.bin("run", "--issue", "1")
    d = project.root / "factory" / "jobs" / project.jobs()[0]
    checks = (d / "round-1" / "checks.md").read_text()
    assert checks.startswith("GATE: FAIL") and "M factory/checks-quick.sh" in checks
