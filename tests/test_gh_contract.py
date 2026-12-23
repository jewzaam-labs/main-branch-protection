import pytest

from main_branch_protection import apply_ruleset as ar


@pytest.mark.real_tool
def test_gh_accepts_the_flags_this_tool_uses(require_gh):
    """Read-only: `gh api --help` must still document every flag we pass."""
    help_text = ar.gh("api", "--help")
    for flag in ("--paginate", "--jq", "--input", "--method", "--header"):
        assert flag in help_text
