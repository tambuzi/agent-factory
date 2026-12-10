"""The forge layer: detection from config and origin, and factory/bin/pr on GitHub."""

import json
import sys
from pathlib import Path

import pytest

from conftest import KIT, sh

LIB = KIT / "template" / "factory" / "lib"

DETECT = """
import json, sys
from factory_core import forge
from factory_core.common import Refused
out = []
for cfg, url in json.loads(sys.argv[1]):
    try:
        out.append(forge.detect(cfg, url))
    except Refused as e:
        out.append("refused: " + str(e))
print(json.dumps(out))
"""


def detect(cases, tmp_path):
    res = sh([sys.executable, "-c", DETECT, json.dumps(cases)], tmp_path, {"PYTHONPATH": str(LIB)})
    return json.loads(res.stdout)


@pytest.mark.parametrize("cfg, url, want", [
    ({}, "https://gitlab.com/g/p.git", "gitlab"),
    ({}, "git@gitlab.com:g/p.git", "gitlab"),
    ({}, "ssh://git@gitlab.com:22/g/p.git", "gitlab"),
    ({"forge": "auto"}, "https://GitLab.com/g/p.git", "gitlab"),
    ({"gitlab_host": "git.acme.io"}, "https://git.acme.io/g/p.git", "gitlab"),
    ({"gitlab_host": "git.acme.io"}, "git@git.acme.io:g/p.git", "gitlab"),
    ({"gitlab_host": None}, "https://git.acme.io/g/p.git", "github"),
    ({}, "git@github.com:o/r.git", "github"),
    ({}, "https://github.com/o/r.git", "github"),
    ({}, "/tmp/origin.git", "github"),
    ({}, "../origin.git", "github"),
    ({}, "file:///tmp/origin.git", "github"),
    ({}, None, "github"),
    ({}, "https://github.com/gitlab.com/x", "github"),
    ({}, "git@github.com:gitlab.com/x.git", "github"),
    ({"forge": "gitlab"}, "git@github.com:o/r.git", "gitlab"),
    ({"forge": "github"}, "https://gitlab.com/g/p.git", "github"),
])
def test_forge_detect(cfg, url, want, tmp_path):
    assert detect([[cfg, url]], tmp_path) == [want]


PROJECT = """
import json, sys
from factory_core import forge
print(json.dumps([forge.project(u) for u in json.loads(sys.argv[1])]))
"""


def test_forge_project_from_origin_urls(tmp_path):
    urls = ["https://gitlab.com/g/p.git", "git@gitlab.com:g/sub/p.git", "ssh://git@git.acme.io:2222/g/p.git",
            "https://gitlab.com/g/p/", "/tmp/origin.git", "../origin.git", None, "https://gitlab.com/p.git",
            "https://gitlab.com/g/p;rm -rf.git", "https://git.acme.io:8443/g/p.git", "ssh://git@git.acme.io:2222/g/p",
            "https://git.acme.io:notaport/g/p"]
    res = sh([sys.executable, "-c", PROJECT, json.dumps(urls)], tmp_path, {"PYTHONPATH": str(LIB)})
    assert json.loads(res.stdout) == [["gitlab.com", "g/p"], ["gitlab.com", "g/sub/p"], ["git.acme.io", "g/p"],
                                      ["gitlab.com", "g/p"], None, None, None, None, None,
                                      ["git.acme.io:8443", "g/p"], ["git.acme.io", "g/p"], None]


def test_forge_detect_refuses_an_unknown_forge(tmp_path):
    [out] = detect([[{"forge": "bogus"}, "https://gitlab.com/g/p.git"]], tmp_path)
    assert out.startswith("refused: ") and "'bogus'" in out and "auto, github or gitlab" in out


def test_forge_defaults_keep_github(project):
    cfg = json.loads((project.root / "factory" / "config.json").read_text())
    assert cfg["forge"] == "auto" and cfg["gitlab_host"] is None
    env = dict(project.env, PYTHONPATH=str(project.root / "factory" / "lib"))
    out = sh([sys.executable, "-c", "from factory_core import forge; print(forge.get().name)"], project.root, env)
    assert out.stdout.strip() == "github"  # origin is a local bare repo


def test_forge_jobs_py_has_no_direct_gh_pr_calls():
    src = (LIB / "factory_core" / "jobs.py").read_text()
    for needle in ('"gh", "pr"', 'gh("pr"', 'gh_json("pr"'):
        assert needle not in src


def test_forge_bin_pr_opens_a_draft_on_github(project):
    assert project.bin("pr", "exists", "feat", check=False).returncode == 1
    out = project.bin("pr", "open", "--base", "main", "--head", "feat", "--title", "T", input="Closes #1\n\nBody\n")
    gh = project.gh_state()
    [(n, pr)] = gh["prs"].items()
    assert out.stdout.strip() == f"https://github.test/o/r/pull/{n}"
    assert pr["head"] == "feat" and pr["base"] == "main" and pr["title"] == "T"
    assert pr["body"] == "Closes #1\n\nBody" and pr["isDraft"] is True
    assert project.bin("pr", "exists", "feat", check=False).returncode == 0
    assert project.bin("pr", "exists", "other", check=False).returncode == 1


def test_forge_bin_pr_refuses_a_bad_forge(project):
    p = project.root / "factory" / "config.json"
    p.write_text(json.dumps(dict(json.loads(p.read_text()), forge="bogus")))
    res = project.bin("pr", "exists", "feat", check=False)
    assert res.returncode == 2 and "bogus" in res.stderr


# ---- doctor ----------------------------------------------------------------------


def doctor_lines(project, env=None):
    res = sh([project.root / "factory" / "bin" / "doctor"], project.root, env or project.env, check=False)
    return res.stdout.splitlines()


def test_forge_doctor_on_github_by_default(project):
    lines = doctor_lines(project)
    assert "ok    forge: github (from origin)" in lines
    assert any(l.startswith("ok    gh auth") for l in lines)
    assert not any("glab auth" in l for l in lines)


def test_forge_doctor_on_gitlab_checks_glab(project, tmp_path):
    project.config(forge="gitlab")
    lines = doctor_lines(project)
    assert "ok    forge: gitlab (from config)" in lines
    assert any(l.startswith("ok    glab auth") for l in lines)
    assert not any("gh auth" in l for l in lines)
    nobin = tmp_path / "no-glab"
    nobin.mkdir()
    fakebin = Path(project.env["FAKE_GH_STATE"]).parent / "bin"
    (nobin / "gh").symlink_to(fakebin / "gh")
    env = dict(project.env, PATH=f"{nobin}:{project.env['PATH'].split(':', 1)[1]}")
    lines = doctor_lines(project, env)
    assert any(l.startswith("FAIL  glab auth") for l in lines), lines


def test_forge_doctor_refuses_a_bad_forge(project):
    p = project.root / "factory" / "config.json"
    p.write_text(json.dumps(dict(json.loads(p.read_text()), forge="bogus")))
    assert any(l.startswith("FAIL  forge") and "bogus" in l for l in doctor_lines(project))


# ---- builder role and docs ---------------------------------------------------------


def test_forge_builder_role_and_docs_point_at_the_forge():
    builder = (KIT / "template" / "factory" / "roles" / "builder.md").read_text()
    assert "gh pr create" not in builder
    for path in ("template/factory/roles/builder.md", "template/.claude/skills/factory/SKILL.md",
                 "template/.kiro/steering/factory.md"):
        assert "factory/bin/pr" in (KIT / path).read_text(), path
    install = (KIT / "INSTALL.md").read_text()
    assert '"forge"' in install and "gitlab_host" in install
    for path in ("README.md", "DESIGN.md", "docs/PLAN.md"):
        assert "gitlab" in (KIT / path).read_text().lower(), path
    design = (KIT / "DESIGN.md").read_text()
    assert "access_level" in design and "user id" in design
