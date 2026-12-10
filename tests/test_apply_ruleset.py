import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from apply_ruleset import build_ruleset, job_checks, matrix_combos, triggers_on_pr  # noqa: E402


class Derive(unittest.TestCase):
    def test_matrix_default_name(self):
        job = {"strategy": {"matrix": {"python-version": ["3.12", "3.13"]}}}
        self.assertEqual(job_checks("test", job, print), ["test (3.12)", "test (3.13)"])

    def test_matrix_two_axes_and_exclude(self):
        m = {"os": ["a", "b"], "py": ["1", "2"], "exclude": [{"os": "b", "py": "2"}]}
        self.assertEqual([tuple(c.values()) for c in matrix_combos(m)], [("a", "1"), ("a", "2"), ("b", "1")])

    def test_plain_and_named_job(self):
        self.assertEqual(job_checks("lint", {}, print), ["lint"])
        self.assertEqual(job_checks("x", {"name": "Lint"}, print), ["Lint"])

    def test_skips_unknowable(self):
        warned = []
        self.assertEqual(job_checks("a", {"uses": "o/r/.github/workflows/w.yml@v1"}, warned.append), [])
        self.assertEqual(job_checks("b", {"strategy": {"matrix": "${{ fromJson(x) }}"}}, warned.append), [])
        self.assertEqual(len(warned), 2)

    def test_on_key_forms(self):
        self.assertTrue(triggers_on_pr({True: {"pull_request": {}}}))
        self.assertTrue(triggers_on_pr({"on": ["push", "pull_request"]}))
        self.assertFalse(triggers_on_pr({"on": {"push": {}}}))

    def test_build_strips_server_fields_and_drops_empty_checks(self):
        t = {"id": 1, "source": "x", "source_type": "Repository", "rules": [{"type": "required_status_checks", "parameters": {}}]}
        self.assertNotIn("id", build_ruleset(t, ["lint"]))
        self.assertEqual(build_ruleset(t, [])["rules"], [])


if __name__ == "__main__":
    unittest.main()
