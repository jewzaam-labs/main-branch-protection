# main-branch-protection

Applies the org's branch protection ruleset to a GitHub repository. Run it from
a checkout of the target repo; it derives the required status checks from the
`pull_request` workflows in `.github/workflows`.

```bash
pipx install .                         # or: pip install -e .
main-branch-protection --dry-run       # show the ruleset, change nothing
main-branch-protection                 # create or update it
main-branch-protection --repo OWNER/NAME          # no checkout
main-branch-protection --org ORG [--exclude a,b]  # sweep an org
main-branch-protection --user USER [--exclude a,b]  # sweep your own repos
```

Needs the `gh` CLI logged in with admin rights on the repo. `--repo` and `--org`
need no local checkout. `--org` covers every non-archived repo, keeps going past
failures (for example private repos on a plan without rulesets) and exits non-zero
with the list of failed repos.

| Option | Description |
|--------|-------------|
| `--dry-run` | Print the ruleset, change nothing. |
| `--repo OWNER/NAME` | Target this repo; workflows are read via the API. |
| `--org ORG` | Apply to every non-archived repo of the org. Cannot be combined with `--repo` or `--checks`. |
| `--user USER` | Apply to every non-archived, non-fork repo (private included) owned by USER, which must be the logged-in `gh` account. Cannot be combined with `--org`, `--repo` or `--checks`. |
| `--exclude a,b` | With `--org` or `--user`: repo names to skip. |
| `--checks "a,b"` | Replace the derived check list (for jobs that cannot be expanded: reusable workflows, dynamic matrices). |
| `--template FILE` | Ruleset template JSON file. |
| `--version` | Print the version. |

The default template is [main-branch-protection.json](main_branch_protection/main-branch-protection.json).

The template requires conversation resolution: every review thread must be resolved before merge.
Only `pull_request` workflows become required checks, so a `pull_request_review` workflow such as the retired `automated-review` is never required.

The ruleset targets only the default branch. Other branches (including
Dependabot's `dependabot/**` PR branches) are unprotected, so Dependabot can
push and rebase them; merging into the default branch stays fully gated.

## Merge queue

Public repos merge through a merge queue (method `rebase`, `ALLGREEN`), so PRs
never need a manual rebase and every merge is validated against the current
base branch; "require branches to be up to date" is turned off there. The queue
is only enabled when every `pull_request` workflow also has a `merge_group`
trigger (otherwise queued PRs never get their checks); a repo that lacks it
gets a warning and keeps the up-to-date requirement. Private repos always keep
it: merge queue needs a public repo or Enterprise Cloud. Repos on a plan
without rulesets (private repos on Free) cannot be protected: they are listed in a
warning and a summary on stderr, and the run still exits 0.
