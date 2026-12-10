# main-branch-protection

Applies the org's branch protection ruleset to a GitHub repository. Run it from
a checkout of the target repo; it derives the required status checks from the
`pull_request` workflows in `.github/workflows`.

```bash
pipx install .                         # or: pip install -e .
main-branch-protection --dry-run       # show the ruleset, change nothing
main-branch-protection                 # create or update it
```

Needs the `gh` CLI logged in with admin rights on the repo. Options: `--repo
OWNER/NAME`, `--checks "a,b"` (replaces the derived list, for jobs that cannot
be expanded: reusable workflows, dynamic matrices, jobs with `if`), `--template
FILE`.

The template is `main_branch_protection/main-branch-protection.json`.
