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
```

Needs the `gh` CLI logged in with admin rights on the repo. `--repo` and `--org`
need no local checkout. `--org` covers every non-archived repo, keeps going past
failures (for example private repos on a plan without rulesets) and exits non-zero
with the list of failed repos; `--checks` cannot be used with it. Options: `--repo
OWNER/NAME`, `--checks "a,b"` (replaces the derived list, for jobs that cannot
be expanded: reusable workflows, dynamic matrices), `--template
FILE`.

The template is `main_branch_protection/main-branch-protection.json`.

The Dependabot GitHub App (id 29110) is a bypass actor, so it can push and
rebase its own `dependabot/**` PR branches. Merging into main stays gated. The
app must be installed on the repo for GitHub to accept the actor.
