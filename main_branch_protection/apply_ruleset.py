#!/usr/bin/env python3
"""Create or update the org's branch ruleset on one repo or a whole org.

Needs the `gh` CLI logged in with admin on the repo(s). Required status checks
are derived from the pull_request-triggered jobs in .github/workflows.

  main-branch-protection [--dry-run] [--checks "a,b"]    # repo of the cwd,
                                                         # workflows read locally
  main-branch-protection --repo OWNER/NAME ...           # workflows read via API
  main-branch-protection --org ORG [--exclude a,b] ...   # every non-archived repo

--repo and --org need no checkout: workflows come from the default branch via
the GitHub API. --checks replaces the derived list (use it for jobs this script
cannot expand); it cannot be combined with --org.
"""

import argparse
import itertools
import json
import re
import subprocess
import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

import yaml

GITHUB_ACTIONS_APP_ID = 15368
HERE = Path(__file__).resolve().parent


def triggers_on_pr(wf: dict) -> bool:
    on = wf.get("on", wf.get(True))  # YAML 1.1 parses the key `on` as boolean True
    if isinstance(on, str):
        return on == "pull_request"
    if isinstance(on, list):
        return "pull_request" in on
    return isinstance(on, dict) and "pull_request" in on


def matrix_combos(matrix):
    """Expand list axes minus `exclude`, plus `include` rows.

    Returns a list of dicts, or None if an axis is not a plain list.
    """
    axes = {k: v for k, v in matrix.items() if k not in ("include", "exclude")}
    if any(not isinstance(v, list) for v in axes.values()):
        return None  # e.g. a `${{ fromJson(...) }}` expression
    combos = (
        [dict(zip(axes, vals)) for vals in itertools.product(*axes.values())]
        if axes
        else []
    )
    for ex in matrix.get("exclude") or []:
        combos = [c for c in combos if not all(c.get(k) == v for k, v in ex.items())]
    for inc in matrix.get("include") or []:
        shared = [
            c for c in combos if all(c.get(k) == v for k, v in inc.items() if k in axes)
        ]
        if shared:
            for c in shared:
                c.update(inc)
        else:
            combos.append(dict(inc))
    return combos


def job_checks(job_id, job, warn):
    """Return the check names a job produces, or [] when they cannot be known."""
    if "uses" in job:
        warn(f"job '{job_id}' is a reusable workflow call: skipped, use --checks")
        return []
    # A job skipped by its `if` reports "Success", so it is safe to require.
    name = str(job.get("name", job_id))
    matrix = (job.get("strategy") or {}).get("matrix")
    if matrix is None:
        return [name]
    if isinstance(matrix, str):
        warn(f"job '{job_id}' has a dynamic matrix: skipped, use --checks")
        return []
    combos = matrix_combos(matrix)
    if combos is None:
        warn(f"job '{job_id}' has a dynamic matrix axis: skipped, use --checks")
        return []
    if "${{" in name:
        return [
            re.sub(
                r"\$\{\{\s*matrix\.([\w-]+)\s*\}\}",
                lambda m: str(c.get(m.group(1), "")),
                name,
            )
            for c in combos
        ]
    # GitHub's default matrix job name: "<name> (<value1>, <value2>, ...)"
    return [f"{name} ({', '.join(str(v) for v in c.values())})" for c in combos] or [
        name
    ]


def derive_checks_from(texts, warn):
    """Derive check names from workflow file contents ({filename: yaml text})."""
    checks = []
    for name in sorted(texts):
        wf = yaml.safe_load(texts[name]) or {}
        if not triggers_on_pr(wf):
            continue
        for job_id, job in (wf.get("jobs") or {}).items():
            checks += job_checks(job_id, job, warn)
    return list(dict.fromkeys(checks))


def derive_checks(workflow_dir, warn):
    files = list(workflow_dir.glob("*.yml")) + list(workflow_dir.glob("*.yaml"))
    return derive_checks_from(
        {f.name: f.read_text(encoding="utf-8") for f in files}, warn
    )


def remote_workflows(repo):
    """Workflow files on the repo's default branch, read through the API."""
    try:
        listing = json.loads(gh("api", f"repos/{repo}/contents/.github/workflows"))
    except GhError as e:
        if "Not Found" in str(e):
            return {}
        raise
    texts = {}
    for f in listing:
        if f["type"] == "file" and f["name"].endswith((".yml", ".yaml")):
            texts[f["name"]] = gh(
                "api",
                "-H",
                "Accept: application/vnd.github.raw+json",
                f"repos/{repo}/contents/{f['path']}",
            )
    return texts


def build_ruleset(template, checks):
    rs = json.loads(json.dumps(template))
    rs.pop("id", None), rs.pop("source", None), rs.pop("source_type", None)
    for rule in rs["rules"]:
        if rule["type"] == "required_status_checks":
            rule["parameters"]["required_status_checks"] = [
                {"context": c, "integration_id": GITHUB_ACTIONS_APP_ID} for c in checks
            ]
    return rs


def package_version():
    """Installed version, or 'unknown' when run from a source tree."""
    try:
        return version("main_branch_protection")
    except PackageNotFoundError:
        return "unknown"


def warn(msg):
    print(f"warning: {msg}", file=sys.stderr)


class GhError(Exception):
    pass


def gh(*args, stdin=None):
    r = subprocess.run(
        ["gh", *args],
        input=stdin,
        capture_output=True,
        encoding="utf-8",  # gh emits UTF-8; the Windows default (cp1252) breaks on it
        timeout=60,
    )
    if r.returncode:
        raise GhError(f"gh {' '.join(args)} failed: {r.stderr.strip()}")
    return r.stdout


def org_repos(org, exclude):
    out = gh(
        "api",
        "--paginate",
        f"orgs/{org}/repos?type=all&per_page=100",
        "--jq",
        ".[] | select(.archived | not) | .full_name",
    )
    skip = {e.strip() for e in exclude.split(",") if e.strip()}
    return [r for r in out.split() if r.split("/", 1)[1] not in skip]


def apply_ruleset(repo, template, checks, dry_run, show_json):
    """Create or update the ruleset on one repo."""
    if not checks:
        warn(f"{repo}: no required status checks, branches must still be up to date")
    rs = build_ruleset(template, checks)
    print(f"{repo}: checks = {checks}")
    if dry_run:
        if show_json:
            print(json.dumps(rs, indent=2))
        return
    existing = json.loads(gh("api", f"repos/{repo}/rulesets"))
    match = next((x for x in existing if x["name"] == rs["name"]), None)
    method, url = (
        ("PUT", f"repos/{repo}/rulesets/{match['id']}")
        if match
        else ("POST", f"repos/{repo}/rulesets")
    )
    gh("api", "-X", method, url, "--input", "-", stdin=json.dumps(rs))
    print(f"{'updated' if match else 'created'} ruleset '{rs['name']}' on {repo}")


def main():
    ap = argparse.ArgumentParser(
        prog="main-branch-protection",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {package_version()}",
    )
    ap.add_argument(
        "--dry-run", action="store_true", help="print the ruleset, change nothing"
    )
    ap.add_argument("--repo", help="OWNER/NAME; workflows are read via the API")
    ap.add_argument("--org", help="apply to every non-archived repo of this org")
    ap.add_argument("--exclude", default="", help="with --org: repo names to skip")
    ap.add_argument(
        "--checks", help="comma-separated status checks, replaces the derived list"
    )
    ap.add_argument("--template", default=str(HERE / "main-branch-protection.json"))
    args = ap.parse_args()
    if args.org and (args.repo or args.checks is not None):
        ap.error("--org cannot be combined with --repo or --checks")

    template = json.loads(Path(args.template).read_text(encoding="utf-8"))
    try:
        if args.org:
            failed = []
            for repo in org_repos(args.org, args.exclude):
                try:
                    checks = derive_checks_from(remote_workflows(repo), warn)
                    apply_ruleset(repo, template, checks, args.dry_run, False)
                except GhError as e:
                    print(f"FAILED {repo}: {e}", file=sys.stderr)
                    failed.append(repo)
            if failed:
                sys.exit(f"{len(failed)} repo(s) failed: {', '.join(failed)}")
            return
        local = not args.repo
        repo = (
            args.repo
            or json.loads(gh("repo", "view", "--json", "nameWithOwner"))[
                "nameWithOwner"
            ]
        )
        if args.checks is not None:
            checks = [c.strip() for c in args.checks.split(",") if c.strip()]
        elif local:
            checks = derive_checks(Path(".github/workflows"), warn)
        else:
            checks = derive_checks_from(remote_workflows(repo), warn)
        apply_ruleset(repo, template, checks, args.dry_run, True)
    except GhError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
