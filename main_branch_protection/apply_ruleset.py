#!/usr/bin/env python3
"""Create or update the org's branch ruleset on the repo in the current directory.

Run from a checkout. Needs the `gh` CLI logged in with admin on the repo.
Required status checks are derived from the pull_request-triggered jobs in
.github/workflows.

  python -m main_branch_protection [--dry-run] [--repo OWNER/NAME]
      [--checks "a,b"] [--template FILE]
  --checks replaces the derived list (use it for jobs this script cannot expand).
"""

import argparse
import itertools
import json
import re
import subprocess
import sys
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
    if "if" in job:
        warn(f"job '{job_id}' has an `if`: skipped, may not run on every PR")
        return []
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


def derive_checks(workflow_dir, warn):
    checks = []
    for path in sorted(
        list(workflow_dir.glob("*.yml")) + list(workflow_dir.glob("*.yaml"))
    ):
        wf = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not triggers_on_pr(wf):
            continue
        for job_id, job in (wf.get("jobs") or {}).items():
            checks += job_checks(job_id, job, warn)
    return list(dict.fromkeys(checks))


def build_ruleset(template, checks):
    rs = json.loads(json.dumps(template))
    rs.pop("id", None), rs.pop("source", None), rs.pop("source_type", None)
    if checks:
        for rule in rs["rules"]:
            if rule["type"] == "required_status_checks":
                rule["parameters"]["required_status_checks"] = [
                    {"context": c, "integration_id": GITHUB_ACTIONS_APP_ID}
                    for c in checks
                ]
    else:
        rs["rules"] = [r for r in rs["rules"] if r["type"] != "required_status_checks"]
    return rs


def warn(msg):
    print(f"warning: {msg}", file=sys.stderr)


def gh(*args, stdin=None):
    r = subprocess.run(
        ["gh", *args], input=stdin, capture_output=True, text=True, timeout=60
    )
    if r.returncode:
        sys.exit(f"gh {' '.join(args)} failed: {r.stderr.strip()}")
    return r.stdout


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "--dry-run", action="store_true", help="print the ruleset, change nothing"
    )
    ap.add_argument(
        "--repo", help="OWNER/NAME (default: the repo of the current directory)"
    )
    ap.add_argument(
        "--checks", help="comma-separated status checks, replaces the derived list"
    )
    ap.add_argument("--template", default=str(HERE / "main-branch-protection.json"))
    args = ap.parse_args()

    repo = (
        args.repo
        or json.loads(gh("repo", "view", "--json", "nameWithOwner"))["nameWithOwner"]
    )
    if args.checks is not None:
        checks = [c.strip() for c in args.checks.split(",") if c.strip()]
    else:
        checks = derive_checks(Path(".github/workflows"), warn)
    if not checks:
        warn("no required status checks: the status check rule is left out")
    rs = build_ruleset(
        json.loads(Path(args.template).read_text(encoding="utf-8")), checks
    )
    print(f"{repo}: checks = {checks}")
    if args.dry_run:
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


if __name__ == "__main__":
    main()
