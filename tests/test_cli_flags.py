import json
import sys

from main_branch_protection import apply_ruleset as ar
from tests.test_apply_ruleset import _fake_gh


def test_template_flag_is_used(monkeypatch, tmp_path, capsys):
    tpl = tmp_path / "t.json"
    tpl.write_text(json.dumps({"name": "custom", "rules": []}), encoding="utf-8")
    monkeypatch.setattr(ar.subprocess, "run", _fake_gh([], []))
    monkeypatch.setattr(
        sys, "argv", ["x", "--repo", "o/r", "--checks", "a", "--template", str(tpl)]
    )
    ar.main()
    assert "o/r: checks = ['a']" in capsys.readouterr().out


def test_combined_flags_dry_run_prints_json_and_writes_nothing(
    monkeypatch, tmp_path, capsys
):
    tpl = tmp_path / "t.json"
    tpl.write_text(json.dumps({"name": "custom", "rules": []}), encoding="utf-8")
    calls: list = []
    monkeypatch.setattr(ar.subprocess, "run", _fake_gh(calls, []))
    monkeypatch.setattr(
        sys,
        "argv",
        ["x", "--dry-run", "--repo", "o/r", "--checks", "a,b", "--template", str(tpl)],
    )
    ar.main()
    out = capsys.readouterr().out
    assert '"name": "custom"' in out and "checks = ['a', 'b']" in out
    assert not any("-X" in c for c, _ in calls)
