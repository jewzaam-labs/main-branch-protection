import json
import subprocess
import sys
from pathlib import Path

import pytest

from main_branch_protection import apply_ruleset as ar
from main_branch_protection.apply_ruleset import (
    build_ruleset,
    derive_checks,
    job_checks,
    matrix_combos,
    triggers_on_pr,
)


def test_matrix_default_name():
    job = {"strategy": {"matrix": {"python-version": ["3.12", "3.13"]}}}
    assert job_checks("test", job, print) == ["test (3.12)", "test (3.13)"]


def test_matrix_two_axes_and_exclude():
    m = {"os": ["a", "b"], "py": ["1", "2"], "exclude": [{"os": "b", "py": "2"}]}
    combos = matrix_combos(m)
    assert combos is not None
    assert [tuple(c.values()) for c in combos] == [("a", "1"), ("a", "2"), ("b", "1")]


def test_matrix_include_extends_and_adds():
    m = {"py": ["1"], "include": [{"py": "1", "x": "y"}, {"py": "2"}]}
    assert matrix_combos(m) == [{"py": "1", "x": "y"}, {"py": "2"}]


def test_matrix_name_template():
    job = {
        "name": "t-${{ matrix.v }}",
        "strategy": {"matrix": {"v": ["1", "2"]}},
    }
    assert job_checks("t", job, print) == ["t-1", "t-2"]


def test_plain_and_named_job():
    assert job_checks("lint", {}, print) == ["lint"]
    assert job_checks("x", {"name": "Lint"}, print) == ["Lint"]


def test_skips_unknowable():
    warned: list[str] = []
    assert job_checks("a", {"uses": "o/r/w.yml@v1"}, warned.append) == []
    assert job_checks("c", {"if": "x"}, warned.append) == []
    dyn = {"strategy": {"matrix": "${{ fromJson(x) }}"}}
    assert job_checks("b", dyn, warned.append) == []
    axis = {"strategy": {"matrix": {"v": "${{ x }}"}}}
    assert job_checks("d", axis, warned.append) == []
    assert len(warned) == 4


def test_on_key_forms():
    assert triggers_on_pr({True: {"pull_request": {}}})
    assert triggers_on_pr({"on": ["push", "pull_request"]})
    assert triggers_on_pr({"on": "pull_request"})
    assert not triggers_on_pr({"on": {"push": {}}})


def test_build_strips_server_fields_and_keeps_rule_with_no_checks():
    t = {
        "id": 1,
        "source": "x",
        "source_type": "Repository",
        "rules": [{"type": "required_status_checks", "parameters": {}}],
    }
    assert "id" not in build_ruleset(t, ["lint"])
    kept = build_ruleset(t, [])["rules"][0]
    assert kept["parameters"]["required_status_checks"] == []


def test_derive_checks_only_pr_workflows(tmp_path: Path):
    (tmp_path / "a.yml").write_text(
        "on: [pull_request]\njobs:\n  lint: {}\n  t:\n    strategy:\n"
        "      matrix: {v: ['1', '2']}\n"
    )
    (tmp_path / "release.yml").write_text("on: push\njobs:\n  release: {}\n")
    assert derive_checks(tmp_path, print) == ["lint", "t (1)", "t (2)"]


def _fake_gh(calls: list, existing: list):
    def run(cmd, **kw):
        calls.append((cmd, kw.get("input")))
        out = json.dumps(existing) if cmd[2].endswith("/rulesets") else "{}"
        return subprocess.CompletedProcess(cmd, 0, out, "")

    return run


@pytest.mark.parametrize(
    "existing,method",
    [([], "POST"), ([{"name": "main-branch-protection", "id": 7}], "PUT")],
)
def test_main_creates_or_updates(monkeypatch, capsys, existing, method):
    calls: list = []
    monkeypatch.setattr(ar.subprocess, "run", _fake_gh(calls, existing))
    monkeypatch.setattr(sys, "argv", ["x", "--repo", "o/r", "--checks", "lint,test"])
    ar.main()
    write = calls[-1]
    assert method in write[0]
    body = json.loads(write[1])
    checks = [r for r in body["rules"] if r["type"] == "required_status_checks"]
    names = [c["context"] for c in checks[0]["parameters"]["required_status_checks"]]
    assert names == ["lint", "test"]
    assert "ruleset" in capsys.readouterr().out


def test_main_dry_run_changes_nothing(monkeypatch, capsys):
    calls: list = []
    monkeypatch.setattr(ar.subprocess, "run", _fake_gh(calls, []))
    monkeypatch.setattr(
        sys, "argv", ["x", "--repo", "o/r", "--checks", "", "--dry-run"]
    )
    ar.main()
    assert calls == []
    assert "no required status checks" in capsys.readouterr().err


def test_gh_failure_names_the_call(monkeypatch):
    def run(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 1, "", "locked")

    monkeypatch.setattr(ar.subprocess, "run", run)
    with pytest.raises(SystemExit) as e:
        ar.gh("api", "-X", "POST", "repos/o/r/rulesets")
    assert "repos/o/r/rulesets" in str(e.value)


def test_console_script_target_resolves():
    import tomllib
    from importlib import import_module

    root = Path(__file__).resolve().parent.parent
    scripts = tomllib.loads((root / "pyproject.toml").read_text("utf-8"))["project"][
        "scripts"
    ]
    module, func = scripts["main-branch-protection"].split(":")
    assert callable(getattr(import_module(module), func))
