#!/usr/bin/env python3
"""Create or update the org's branch ruleset on one repo or a whole org.

Needs the `gh` CLI logged in with admin on the repo(s). Required status checks
are derived from the pull_request-triggered jobs in .github/workflows.

Public repos merge through a merge queue (rebase) when every pull_request
workflow also has a merge_group trigger; otherwise, and for private repos,
branches must be up to date before merging. Repos whose plan has no rulesets get a
warning and an end-of-run summary on stderr; the run does not fail on them.

  main-branch-protection [--dry-run] [--checks "a,b"]    # repo of the cwd,
                                                         # workflows read locally
  main-branch-protection --repo OWNER/NAME ...           # workflows read via API
  main-branch-protection --org ORG [--exclude a,b] ...   # every non-archived repo
  main-branch-protection --user USER [--exclude a,b] ... # every non-archived,
                                                         # non-fork repo USER owns

--repo, --org and --user need no checkout: workflows come from the default
branch via the GitHub API. --checks replaces the derived list (use it for jobs
this script cannot expand); it cannot be combined with --org or --user. --user
lists the repos of the authenticated gh account, so USER must be that login.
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
PLAN_LIMIT = ("403", "Upgrade to GitHub Pro")  # gh error when rulesets are unavailable
MERGE_QUEUE_RULE = {
    "type": "merge_queue",
    "parameters": {
        "check_response_timeout_minutes": 60,
        "grouping_strategy": "ALLGREEN",
        "max_entries_to_build": 5,
        "max_entries_to_merge": 5,
        "merge_method": "REBASE",
        "min_entries_to_merge": 1,
        "min_entries_to_merge_wait_minutes": 0,
    },
}
# OrganizationAdmin bypass is rejected on user-owned repos ("ruleset source must
# be in an organization"); repo admins bypass instead.
PERSONAL_BYPASS = [
    {"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "pull_request"}
]
HERE = Path(__file__).resolve().parent


def triggers_on(wf: dict, event: str) -> bool:
    on = wf.get("on", wf.get(True))  # YAML 1.1 parses the key `on` as boolean True
    if isinstance(on, str):
        return on == event
    if isinstance(on, list):
        return event in on
    return isinstance(on, dict) and event in on


def triggers_on_pr(wf: dict) -> bool:
    return triggers_on(wf, "pull_request")


def path_filtered(wf: dict) -> bool:
    """True when the pull_request trigger has a paths filter: the workflow does
    not run on every PR, so its checks never report and would block the merge."""
    on = wf.get("on", wf.get(True))
    pr = on.get("pull_request") if isinstance(on, dict) else None
    return isinstance(pr, dict) and ("paths" in pr or "paths-ignore" in pr)


def queue_ready(texts):
    """True when there is a pull_request workflow and each one also runs in the
    merge queue.

    A queued PR waits for its required checks on the merge_group event; a
    workflow without that trigger would never report and the merge would hang.
    """
    wfs = [yaml.safe_load(t) or {} for t in texts.values()]
    pr = [w for w in wfs if triggers_on_pr(w)]
    return bool(pr) and all(triggers_on(w, "merge_group") for w in pr)


def _apply_excludes(combos, excludes):
    for ex in excludes:
        combos = [c for c in combos if not all(c.get(k) == v for k, v in ex.items())]
    return combos


def _apply_includes(combos, includes, axes):
    for inc in includes:
        shared = [
            c for c in combos if all(c.get(k) == v for k, v in inc.items() if k in axes)
        ]
        if shared:
            for c in shared:
                c.update(inc)
        else:
            combos.append(dict(inc))
    return combos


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
    combos = _apply_excludes(combos, matrix.get("exclude") or [])
    return _apply_includes(combos, matrix.get("include") or [], axes)


def _matrix_names(name, combos):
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
    return _matrix_names(name, combos)


def derive_checks_from(texts, warn):
    """Derive check names from workflow file contents ({filename: yaml text})."""
    checks = []
    for name in sorted(texts):
        wf = yaml.safe_load(texts[name]) or {}
        if not triggers_on_pr(wf):
            continue
        if path_filtered(wf):
            warn(f"{name} has a pull_request paths filter: its checks are not required")
            continue
        for job_id, job in (wf.get("jobs") or {}).items():
            checks += job_checks(job_id, job, warn)
    return list(dict.fromkeys(checks))


def local_workflows(workflow_dir):
    files = list(workflow_dir.glob("*.yml")) + list(workflow_dir.glob("*.yaml"))
    return {f.name: f.read_text(encoding="utf-8") for f in files}


def derive_checks(workflow_dir, warn):
    return derive_checks_from(local_workflows(workflow_dir), warn)


def remote_workflows(repo):
    """Workflow files on the repo's default branch, read through the API."""
    try:
        listing = json.loads(gh("api", f"repos/{repo}/contents/.github/workflows"))
    except GhError as e:
        if "HTTP 404" in str(e):  # no workflows dir, or an empty repo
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


def build_ruleset(template, checks, queue=False, personal=False):
    """Fill in the checks; with `queue`, merge through a queue instead of
    requiring PR branches to be up to date (the queue validates against the
    current base branch itself)."""
    rs = json.loads(json.dumps(template))
    rs.pop("id", None), rs.pop("source", None), rs.pop("source_type", None)
    if personal:
        rs["bypass_actors"] = json.loads(json.dumps(PERSONAL_BYPASS))
    for rule in rs["rules"]:
        if rule["type"] == "required_status_checks":
            rule["parameters"]["required_status_checks"] = [
                {"context": c, "integration_id": GITHUB_ACTIONS_APP_ID} for c in checks
            ]
            if queue:
                rule["parameters"]["strict_required_status_checks_policy"] = False
    if queue:
        rs["rules"].append(json.loads(json.dumps(MERGE_QUEUE_RULE)))
    return rs


def package_version():
    """Installed version, or 'unknown' when run from a source tree."""
    try:
        return version("main_branch_protection")
    except PackageNotFoundError:
        return "unknown"


def warn(msg):
    print(f"Warning: {msg}", file=sys.stderr)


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
        # gh prints the API's JSON error body (the actual reason) on stdout
        detail = " ".join(x.strip() for x in (r.stderr, r.stdout) if x.strip())
        raise GhError(f"gh {' '.join(args)} failed: {detail}")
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


def user_repos(user, exclude):
    """Non-archived, non-fork repos owned by `user`, private ones included.

    Lists the authenticated account's repos, so `user` must be that login.
    """
    out = gh(
        "api",
        "--paginate",
        "user/repos?affiliation=owner&per_page=100",
        "--jq",
        ".[] | select((.archived or .fork) | not) | .full_name",
    )
    skip = {e.strip() for e in exclude.split(",") if e.strip()}
    prefix = f"{user.lower()}/"
    repos = [r for r in out.split() if r.lower().startswith(prefix)]
    if not repos:
        raise GhError(f"no repos found for '{user}': is it the logged-in gh account?")
    return [r for r in repos if r.split("/", 1)[1] not in skip]


def use_queue(repo, texts, checks):
    """Merge queue needs a public org repo, required checks to run on the
    queued result, and merge_group triggers; otherwise keep the up-to-date
    requirement so the repo is never left unmergeable or less protected."""
    if not checks:
        return False
    info = json.loads(gh("api", f"repos/{repo}"))
    if info.get("private", True):
        return False
    if info.get("owner", {}).get("type") == "User":  # merge_queue is org-only (422)
        return False
    if not queue_ready(texts):
        warn(f"{repo}: pull_request workflows missing or lack merge_group, no queue")
        return False
    return True


def _list_rulesets(repo):
    """The repo's rulesets, or None (with a warning) when its plan has none."""
    try:
        return json.loads(gh("api", f"repos/{repo}/rulesets"))
    except GhError as e:
        if not all(t in str(e) for t in PLAN_LIMIT):
            raise
        warn(f"{repo} is NOT protected: its plan does not support rulesets")
        return None


def apply_ruleset(repo, template, checks, texts, dry_run, show_json):
    """Create or update the ruleset on one repo."""
    if not checks:
        warn(f"{repo}: no required status checks, branches must still be up to date")
    queue = use_queue(repo, texts, checks)
    owner = json.loads(gh("api", f"repos/{repo}")).get("owner", {})
    personal = owner.get("type") == "User"
    rs = build_ruleset(template, checks, queue, personal)
    print(f"{repo}: checks = {checks}, merge queue = {queue}")
    if dry_run:
        if show_json:
            print(json.dumps(rs, indent=2))
        return True
    existing = _list_rulesets(repo)
    if existing is None:
        return False
    match = next((x for x in existing if x["name"] == rs["name"]), None)
    method, url = (
        ("PUT", f"repos/{repo}/rulesets/{match['id']}")
        if match
        else ("POST", f"repos/{repo}/rulesets")
    )
    gh("api", "-X", method, url, "--input", "-", stdin=json.dumps(rs))
    print(f"{'updated' if match else 'created'} ruleset '{rs['name']}' on {repo}")
    return True


def _parse_args():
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
    ap.add_argument(
        "--user",
        help="apply to every non-archived, non-fork repo owned by this gh account",
    )
    ap.add_argument(
        "--exclude", default="", help="with --org/--user: repo names to skip"
    )
    ap.add_argument(
        "--checks", help="comma-separated status checks, replaces the derived list"
    )
    ap.add_argument(
        "--template",
        default=str(HERE / "main-branch-protection.json"),
        help="ruleset template JSON file",
    )
    args = ap.parse_args()
    if args.org and args.user:
        ap.error("--org and --user cannot be combined")
    if (args.org or args.user) and (args.repo or args.checks is not None):
        ap.error("--org/--user cannot be combined with --repo or --checks")
    return args


def _run_sweep(repos, args, template):
    failed, unprotected = [], []
    for repo in repos:
        try:
            texts = remote_workflows(repo)
            checks = derive_checks_from(texts, warn)
            if not apply_ruleset(repo, template, checks, texts, args.dry_run, False):
                unprotected.append(repo)
        except GhError as e:
            print(f"FAILED {repo}: {e}", file=sys.stderr)
            failed.append(repo)
    if unprotected:
        warn(
            f"{len(unprotected)} repo(s) unprotected (plan has no rulesets): "
            f"{', '.join(unprotected)}"
        )
    if failed:
        sys.exit(f"{len(failed)} repo(s) failed: {', '.join(failed)}")


def _run_single(args, template):
    local = not args.repo
    repo = (
        args.repo
        or json.loads(gh("repo", "view", "--json", "nameWithOwner"))["nameWithOwner"]
    )
    texts = (
        local_workflows(Path(".github/workflows")) if local else remote_workflows(repo)
    )
    if args.checks is not None:
        checks = [c.strip() for c in args.checks.split(",") if c.strip()]
    else:
        checks = derive_checks_from(texts, warn)
    apply_ruleset(repo, template, checks, texts, args.dry_run, True)


def main():
    args = _parse_args()
    template = json.loads(Path(args.template).read_text(encoding="utf-8"))
    try:
        if args.org:
            _run_sweep(org_repos(args.org, args.exclude), args, template)
        elif args.user:
            _run_sweep(user_repos(args.user, args.exclude), args, template)
        else:
            _run_single(args, template)
    except GhError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
