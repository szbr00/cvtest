import importlib.util
import json
import os
import shutil
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPEC = importlib.util.spec_from_file_location(
    "nextest_merge", os.path.join(ROOT, "lanes", "nextest_merge.py")
)
nextest_merge = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(nextest_merge)


def summary(total, passed, failed, skipped=0):
    return {
        "total_tests": total,
        "passed_tests": passed,
        "failed_tests": failed,
        "skipped_tests": skipped,
    }


class ClassifyTest(unittest.TestCase):
    def test_clean_run_passes(self):
        verdict = nextest_merge.classify(summary(10, 10, 0), {}, 0)
        self.assertEqual(verdict["status"], "passed")
        self.assertIsNone(verdict["reason"])
        self.assertEqual(verdict["new"], 0)

    def test_known_only_failures_pass(self):
        verdict = nextest_merge.classify(
            summary(10, 9, 1), {"known": 1, "new": 0}, 100
        )
        self.assertEqual(verdict["status"], "passed")
        self.assertEqual(verdict["known"], 1)

    def test_new_failure_fails(self):
        verdict = nextest_merge.classify(
            summary(10, 9, 1), {"known": 0, "new": 1}, 100
        )
        self.assertEqual(verdict["status"], "failed")
        self.assertEqual(verdict["reason"], "test_failures")

    def test_unclassified_failure_fails(self):
        verdict = nextest_merge.classify(
            summary(10, 8, 2), {"known": 1, "new": 0}, 100
        )
        self.assertEqual(verdict["status"], "failed")
        self.assertEqual(verdict["reason"], "test_failures")

    def test_missing_summary_is_harness_failure(self):
        verdict = nextest_merge.classify({}, {"known": 0, "new": 0}, 101)
        self.assertEqual(verdict["status"], "failed")
        self.assertEqual(verdict["reason"], "test_harness_failed")
        self.assertIsNone(verdict["success_rate"])

    def test_harness_exit_with_no_known_failures_fails(self):
        verdict = nextest_merge.classify(summary(10, 10, 0), {}, 101)
        self.assertEqual(verdict["status"], "failed")
        self.assertEqual(verdict["reason"], "test_harness_failed")

    def test_success_rate_is_normalized(self):
        verdict = nextest_merge.classify(
            dict(summary(4, 3, 1), success_rate=75.0), {"known": 1, "new": 0}, 100
        )
        self.assertAlmostEqual(verdict["success_rate"], 0.75)


class ApplyToRunTest(unittest.TestCase):
    def _verdict(self, status, reason=None, known=0, new=0):
        return {
            "status": status,
            "reason": reason,
            "counts": {"total": 4, "passed": 3, "failed": 1, "skipped": 0},
            "success_rate": 0.75,
            "known": known,
            "new": new,
            "stale": 0,
            "has_summary": True,
        }

    def _run(self, status="passed"):
        return {
            "status": status,
            "failure_attribution": None,
            "suites": [],
            "artifacts": [],
        }

    def test_known_only_marks_run_green(self):
        run = self._run()
        status = nextest_merge.apply_to_run(
            run, self._verdict("passed", known=1), "nextest:ci", "r.json", "run.log", 5
        )
        self.assertEqual(status, "known_failures")
        self.assertEqual(run["status"], "known_failures")
        self.assertIsNone(run["failure_attribution"])
        self.assertEqual(run["suites"][0]["classification"]["known"], 1)

    def test_clean_run_stays_passed(self):
        run = self._run()
        nextest_merge.apply_to_run(
            run, self._verdict("passed"), "nextest:ci", "r.json", "run.log", 5
        )
        self.assertEqual(run["status"], "passed")

    def test_new_failure_attributes_to_tests_phase(self):
        run = self._run()
        nextest_merge.apply_to_run(
            run,
            self._verdict("failed", "test_failures", known=0, new=1),
            "nextest:ci",
            "r.json",
            "run.log",
            5,
        )
        self.assertEqual(run["status"], "failed")
        self.assertEqual(run["failure_attribution"]["phase"], "tests")
        self.assertEqual(run["failure_attribution"]["reason"], "test_failures")

    def test_existing_failure_status_is_preserved(self):
        run = self._run("deploy_failed")
        nextest_merge.apply_to_run(
            run, self._verdict("failed", "test_failures", new=1),
            "nextest:ci", "r.json", "run.log", 5,
        )
        self.assertEqual(run["status"], "deploy_failed")
        self.assertEqual(len(run["suites"]), 1)

    def test_baseline_counts_become_risks(self):
        run = self._run()
        nextest_merge.apply_to_run(
            run, self._verdict("failed", "test_failures", known=2, new=1),
            "nextest:ci", "r.json", "run.log", 5,
        )
        self.assertEqual(len(run["risks"]), 2)
        self.assertTrue(run["risks"][0].startswith("2 nextest cases"))
        self.assertLessEqual(max(len(risk) for risk in run["risks"]), 160)


class MergeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.suite = os.path.join(self.tmp, "suites", "nextest_ci")
        os.makedirs(self.suite)
        self.run_json = os.path.join(self.tmp, "run.json")

    def _write(self, path, payload):
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)

    def test_known_only_merge_is_green_and_records_artifacts(self):
        self._write(os.path.join(self.suite, "test_summary.json"), summary(4, 3, 1))
        self._write(
            os.path.join(self.suite, "known_failures.json"),
            {"known": 1, "new": 0, "stale_entries": []},
        )
        self._write(os.path.join(self.suite, "run.log"), {})
        self._write(self.run_json, {"status": "passed", "suites": [], "artifacts": []})

        rc = nextest_merge.merge(self.suite, self.run_json, 1234, 100, "ci")

        self.assertEqual(rc, 0)
        with open(self.run_json, "r", encoding="utf-8") as handle:
            run = json.load(handle)
        self.assertEqual(run["status"], "known_failures")
        entry = run["suites"][0]
        self.assertEqual(entry["suite"], "nextest:ci")
        self.assertEqual(entry["classification"], {"known": 1, "new": 0, "stale": 0})
        self.assertIn(os.path.join("suites", "nextest_ci", "result.json"), run["artifacts"])
        result = json.load(open(os.path.join(self.suite, "result.json"), encoding="utf-8"))
        self.assertEqual(result["known_failures"], 1)
        self.assertEqual(result["new_failures"], 0)
        self.assertEqual(result["exit_code"], 100)

    def test_new_failure_merge_is_red(self):
        self._write(os.path.join(self.suite, "test_summary.json"), summary(4, 3, 1))
        self._write(os.path.join(self.suite, "known_failures.json"), {"known": 0, "new": 1})
        self._write(self.run_json, {"status": "passed", "suites": [], "artifacts": []})

        rc = nextest_merge.merge(self.suite, self.run_json, 10, 100, "ci")

        self.assertEqual(rc, 1)
        with open(self.run_json, "r", encoding="utf-8") as handle:
            run = json.load(handle)
        self.assertEqual(run["status"], "failed")
        self.assertEqual(run["failure_attribution"]["phase"], "tests")

    def test_missing_run_json_still_returns_verdict(self):
        self._write(os.path.join(self.suite, "test_summary.json"), summary(4, 4, 0))
        rc = nextest_merge.merge(self.suite, self.run_json, 10, 0, "ci")
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.isfile(os.path.join(self.suite, "result.json")))


if __name__ == "__main__":
    unittest.main()
