import tomllib
from pathlib import Path

import main_branch_protection
from main_branch_protection import apply_ruleset as ar


def test_version_constant_matches_pyproject():
    root = Path(__file__).resolve().parent.parent
    project = tomllib.loads((root / "pyproject.toml").read_text("utf-8"))["project"]
    assert main_branch_protection.__version__ == project["version"]


def test_warn_uses_capitalised_prefix_on_stderr(capsys):
    ar.warn("careful")
    out, err = capsys.readouterr()
    assert out == "" and err == "Warning: careful\n"
