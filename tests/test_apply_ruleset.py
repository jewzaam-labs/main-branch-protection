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
    dyn = {"strategy": {"matrix": "${{ fromJson(x) }}"}}
    assert job_checks("b", dyn, warned.append) == []
    axis = {"strategy": {"matrix": {"v": "${{ x }}"}}}
    assert job_checks("d", axis, warned.append) == []
    assert len(warned) == 3


def test_job_with_if_is_required():
    # skipped-by-conditional jobs report Success, so requiring them never blocks
    assert job_checks("release", {"if": "github.ref == 'x'"}, print) == ["release"]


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


def test_review_event_workflow_is_not_a_required_check(tmp_path: Path):
    # automated-review runs on pull_request_review, so it is never derived
    # and the ruleset can be applied before repos delete the workflow.
    (tmp_path / "automated-review.yml").write_text(
        "on:\n  pull_request_review:\n    types: [submitted]\n"
        "jobs:\n  automated-review: {}\n"
    )
    assert derive_checks(tmp_path, print) == []


def test_template_requires_thread_resolution():
    template = json.loads(
        (Path(ar.__file__).parent / "main-branch-protection.json").read_text()
    )
    pr = next(r for r in template["rules"] if r["type"] == "pull_request")
    assert pr["parameters"]["required_review_thread_resolution"] is True


def _fake_gh(calls: list, existing: list):
    def run(cmd, **kw):
        calls.append((cmd, kw.get("input")))
        if "/contents/" in cmd[2]:
            return subprocess.CompletedProcess(cmd, 1, "", "HTTP 404 Not Found")
        if cmd[2].endswith("/rulesets"):
            out = json.dumps(existing)
        else:
            out = json.dumps({"private": False})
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
    assert not any("-X" in c for c, _ in calls)  # reads only
    assert "no required status checks" in capsys.readouterr().err


def test_gh_failure_names_the_call(monkeypatch):
    def run(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 1, "", "locked")

    monkeypatch.setattr(ar.subprocess, "run", run)
    with pytest.raises(ar.GhError) as e:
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


PR_WF = "on: [pull_request, merge_group]\njobs:\n  lint: {}\n"
PR_ONLY_WF = "on: pull_request\njobs:\n  lint: {}\n"


def _fake_api(repos, files, calls, fail=(), private=(), no_plan=()):
    """Route gh calls: org listing, workflow listing/raw, rulesets, writes."""

    def run(cmd, **kw):
        args = cmd[1:]
        url = next((a for a in args if a.startswith(("orgs/", "user/", "repos/"))), "")
        calls.append((args, kw.get("input")))
        repo = "/".join(url.split("/")[1:3])
        if repo in fail:
            return subprocess.CompletedProcess(cmd, 1, "", "HTTP 403 locked")
        if url.startswith(("orgs/", "user/")):
            return subprocess.CompletedProcess(cmd, 0, "\n".join(repos), "")
        if url == f"repos/{repo}":
            body = json.dumps(
                {
                    "private": repo in private,
                    "owner": {
                        "type": "User" if repo.startswith("me/") else "Organization"
                    },
                }
            )
            return subprocess.CompletedProcess(cmd, 0, body, "")
        if "/contents/.github/workflows/" in url:
            text = files[repo][url.rsplit("/", 1)[1]]
            return subprocess.CompletedProcess(cmd, 0, text, "")
        if url.endswith("/contents/.github/workflows"):
            if repo not in files:
                msg = "gh: This repository is empty. (HTTP 404)"
                return subprocess.CompletedProcess(cmd, 1, "", msg)
            names = [
                {"type": "file", "name": n, "path": f".github/workflows/{n}"}
                for n in files[repo]
            ]
            return subprocess.CompletedProcess(cmd, 0, json.dumps(names), "")
        if url.endswith("/rulesets") and repo in no_plan:
            msg = "HTTP 403 Upgrade to GitHub Pro or make this repository public"
            return subprocess.CompletedProcess(cmd, 1, "", msg)
        if url.endswith("/rulesets") and "-X" not in args:
            return subprocess.CompletedProcess(cmd, 0, "[]", "")
        return subprocess.CompletedProcess(cmd, 0, "{}", "")

    return run


def test_repo_flag_reads_workflows_without_checkout(monkeypatch, capsys):
    calls: list = []
    files = {"o/r": {"ci.yml": PR_WF, "notes.txt": "x"}}
    monkeypatch.setattr(ar.subprocess, "run", _fake_api([], files, calls))
    monkeypatch.setattr(sys, "argv", ["x", "--repo", "o/r", "--dry-run"])
    ar.main()
    assert "checks = ['lint']" in capsys.readouterr().out


def test_org_sweep_applies_skips_and_reports_failures(monkeypatch, capsys):
    calls: list = []
    repos = ["o/a", "o/b", "o/skipme", "o/nowf"]
    files = {"o/a": {"ci.yml": PR_WF}, "o/b": {"ci.yml": PR_WF}}
    monkeypatch.setattr(
        ar.subprocess, "run", _fake_api(repos, files, calls, fail={"o/b"})
    )
    monkeypatch.setattr(sys, "argv", ["x", "--org", "o", "--exclude", "skipme"])
    with pytest.raises(SystemExit) as e:
        ar.main()
    assert "o/b" in str(e.value) and "1 repo(s) failed" in str(e.value)
    out, err = capsys.readouterr()
    assert "created ruleset 'main-branch-protection' on o/a" in out
    assert "o/nowf: checks = []" in out
    assert "skipme" not in out and "FAILED o/b" in err


def test_user_sweep_lists_owned_repos_and_applies(monkeypatch, capsys):
    calls: list = []
    repos = ["me/a", "me/skipme", "other/x"]
    files = {"me/a": {"ci.yml": PR_WF}}
    monkeypatch.setattr(ar.subprocess, "run", _fake_api(repos, files, calls))
    monkeypatch.setattr(sys, "argv", ["x", "--user", "Me", "--exclude", "skipme"])
    ar.main()
    out = capsys.readouterr().out
    assert "created ruleset 'main-branch-protection' on me/a" in out
    assert "skipme" not in out and "other/x" not in out
    listing = next(
        a for a, _ in calls if "user/repos?affiliation=owner&per_page=100" in a
    )
    assert "select((.archived or .fork) | not)" in listing[-1]


def test_user_unknown_account_fails(monkeypatch):
    monkeypatch.setattr(ar.subprocess, "run", _fake_api(["me/a"], {}, []))
    monkeypatch.setattr(sys, "argv", ["x", "--user", "nobody"])
    with pytest.raises(SystemExit) as e:
        ar.main()
    assert "no repos found for 'nobody'" in str(e.value)


@pytest.mark.parametrize(
    "extra", [["--org", "o"], ["--repo", "a/b"], ["--checks", "a"]]
)
def test_user_rejects_conflicting_flags(monkeypatch, extra):
    monkeypatch.setattr(sys, "argv", ["x", "--user", "me", *extra])
    with pytest.raises(SystemExit) as e:
        ar.main()
    assert e.value.code == 2


def test_org_rejects_checks_and_repo(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["x", "--org", "o", "--checks", "a"])
    with pytest.raises(SystemExit) as e:
        ar.main()
    assert e.value.code == 2


def test_version_flag_prints_package_version(monkeypatch, capsys):
    from importlib.metadata import version

    monkeypatch.setattr(sys, "argv", ["x", "--version"])
    with pytest.raises(SystemExit) as e:
        ar.main()
    assert e.value.code == 0
    out = capsys.readouterr().out.strip()
    assert out == f"main-branch-protection {version('main_branch_protection')}"


def test_version_unknown_when_not_installed(monkeypatch):
    from importlib.metadata import PackageNotFoundError

    def missing(name):
        raise PackageNotFoundError(name)

    monkeypatch.setattr(ar, "version", missing)
    monkeypatch.setattr(ar.subprocess, "run", _fake_gh([], []))
    monkeypatch.setattr(
        sys, "argv", ["x", "--dry-run", "--repo", "o/r", "--checks", ""]
    )
    ar.main()  # a missing package must not break the normal path
    assert ar.package_version() == "unknown"


def _rules(body):
    return {r["type"]: r.get("parameters") for r in body["rules"]}


def test_build_queue_replaces_strict_with_merge_queue():
    t = json.loads(ar.HERE.joinpath("main-branch-protection.json").read_text("utf-8"))
    plain = _rules(build_ruleset(t, ["a"]))
    queued = _rules(build_ruleset(t, ["a"], queue=True))
    assert plain["required_status_checks"]["strict_required_status_checks_policy"]
    assert "merge_queue" not in plain
    assert not queued["required_status_checks"]["strict_required_status_checks_policy"]
    assert queued["merge_queue"]["merge_method"] == "REBASE"
    assert queued["pull_request"]["allowed_merge_methods"] == ["rebase"]


def test_queue_ready():
    assert ar.queue_ready({"a.yml": PR_WF, "r.yml": "on: push\njobs: {}\n"})
    assert not ar.queue_ready({"a.yml": PR_WF, "b.yml": PR_ONLY_WF})
    assert not ar.queue_ready({})
    assert not ar.queue_ready({"r.yml": "on: push" + chr(10) + "jobs: {}" + chr(10)})


def _sweep(monkeypatch, capsys, repos, files, **kw):
    calls: list = []
    monkeypatch.setattr(ar.subprocess, "run", _fake_api(repos, files, calls, **kw))
    monkeypatch.setattr(sys, "argv", ["x", "--org", "o"])
    ar.main()
    return calls, capsys.readouterr()


def _written(calls, repo):
    return next(
        json.loads(i) for a, i in calls if i and f"repos/{repo}/rulesets" in " ".join(a)
    )


def test_org_public_gets_queue_private_keeps_strict_and_plan_limit_skips(
    monkeypatch, capsys
):
    files = {r: {"ci.yml": PR_WF} for r in ("o/pub", "o/priv", "o/free")}
    files["o/nomg"] = {"ci.yml": PR_ONLY_WF}
    calls, (out, err) = _sweep(
        monkeypatch,
        capsys,
        list(files),
        files,
        private={"o/priv", "o/free"},
        no_plan={"o/free"},
    )
    assert "merge_queue" in _rules(_written(calls, "o/pub"))
    assert "merge_queue" not in _rules(_written(calls, "o/priv"))
    assert "merge_queue" not in _rules(_written(calls, "o/nomg"))
    assert "o/nomg: pull_request workflows missing or lack merge_group" in err
    assert "o/free is NOT protected" in err
    assert "1 repo(s) unprotected (plan has no rulesets): o/free" in err
    assert "FAILED" not in err


def test_other_ruleset_errors_still_fail(monkeypatch, capsys):
    files = {"o/a": {"ci.yml": PR_WF}}
    with pytest.raises(SystemExit):
        _sweep(monkeypatch, capsys, ["o/a"], files, fail={"o/a"})


def test_no_required_checks_keeps_up_to_date_requirement(monkeypatch, capsys):
    files = {"o/nochecks": {"r.yml": "on: push" + chr(10) + "jobs: {}" + chr(10)}}
    calls, (out, err) = _sweep(monkeypatch, capsys, ["o/nochecks"], files)
    rules = _rules(_written(calls, "o/nochecks"))
    assert "merge_queue" not in rules
    assert rules["required_status_checks"]["strict_required_status_checks_policy"]


def test_empty_repo_is_not_a_failure(monkeypatch, capsys):
    calls, (out, err) = _sweep(monkeypatch, capsys, ["o/empty"], {})
    assert "o/empty: checks = []" in out and "FAILED" not in err


def test_personal_repo_swaps_org_admin_bypass():
    tpl = json.loads((ar.HERE / "main-branch-protection.json").read_text())
    assert (
        ar.build_ruleset(tpl, [])["bypass_actors"][0]["actor_type"]
        == "OrganizationAdmin"
    )
    rs = ar.build_ruleset(tpl, [], personal=True)
    assert rs["bypass_actors"][0]["actor_type"] == "RepositoryRole"


def test_gh_error_includes_stdout_body(monkeypatch):
    def run(cmd, **kw):
        return subprocess.CompletedProcess(
            cmd, 1, '{"errors":["boom"]}', "gh: Validation Failed (HTTP 422)"
        )

    monkeypatch.setattr(ar.subprocess, "run", run)
    with pytest.raises(ar.GhError, match="boom"):
        ar.gh("api", "x")


def test_public_personal_repo_gets_no_merge_queue(monkeypatch, capsys):
    files = {"me/a": {"ci.yml": PR_WF}}
    monkeypatch.setattr(ar.subprocess, "run", _fake_api([], files, []))
    monkeypatch.setattr(sys, "argv", ["x", "--repo", "me/a", "--dry-run"])
    ar.main()
    assert "merge queue = False" in capsys.readouterr().out


PATH_WF = "on:\n  pull_request:\n    paths: ['src/**']\njobs:\n  build: {}\n"
BRANCH_WF = "on:\n  pull_request:\n    branches: [main]\njobs:\n  test: {}\n"


def test_path_filtered_pr_workflow_is_not_required():
    warnings: list = []
    texts = {
        "image.yml": PATH_WF,
        "ci.yml": BRANCH_WF,
    }
    assert ar.derive_checks_from(texts, warnings.append) == ["test"]
    assert any("image.yml" in w and "paths filter" in w for w in warnings)
