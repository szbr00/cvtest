import importlib.util
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIXTURES = os.path.join(ROOT, "tests", "fixtures")


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


rpr = load("render_public_report", os.path.join(ROOT, "tools", "render_public_report.py"))
pub = load("publish_public_report", os.path.join(ROOT, "tools", "publish_public_report.py"))

STARTED = "2026-12-08T01:20:57Z"
IMAGE = "curvine/curvine-tests@sha256:" + "b" * 64
COMMIT = "a" * 40
HOSTNAME = "secret-host-123"


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle)


def suite(tool, name, status, counts, result=None, classified=None, duration_ms=1000):
    return {
        "tool": tool,
        "name": name,
        "status": status,
        "counts": counts,
        "result": result,
        "classified": classified,
        "duration_ms": duration_ms,
    }


def make_run(tmp, status="passed", suites=None, deploy=None, attribution=None,
             cleanup=None, started=STARTED, include_build=True):
    run_dir = os.path.join(tmp, "run")
    os.makedirs(run_dir)
    entries = []
    for item in suites or []:
        rel = os.path.join("suites", "%s_%s" % (item["tool"], item["name"]), "result.json")
        if item["result"] is not None:
            write_json(os.path.join(run_dir, rel), item["result"])
        if item["classified"] is not None:
            write_json(os.path.join(run_dir, os.path.dirname(rel), "known_failures.json"),
                       item["classified"])
        entries.append({
            "tool": item["tool"],
            "suite": "%s:%s" % (item["tool"], item["name"]),
            "status": item["status"],
            "json_path": rel.replace(os.sep, "/"),
            "log_path": rel.replace(os.sep, "/").replace("result.json", "run.log"),
            "counts": item["counts"],
            "success_rate": item.get("success_rate", 0.0),
            "duration_ms": item.get("duration_ms", 1000),
        })
    run = {
        "schema_version": 2,
        "run_id": "20261208_012057-p1-main",
        "started_at": started,
        "finished_at": "2026-12-08T01:21:35Z",
        "status": status,
        "host": {
            "os": "Rocky Linux 9.3",
            "kernel": "6.8.0-149-generic",
            "arch": "x86_64",
            "user": "root",
            "cvtest_version": "unknown",
            "hostname": HOSTNAME,
        },
        "deploy": deploy if deploy is not None else [
            {"name": "preflight", "status": "passed", "duration_ms": 10},
            {"name": "deploy", "status": "passed", "duration_ms": 100},
            {"name": "readiness", "status": "passed", "duration_ms": 27600},
        ],
        "suites": entries,
        "failure_attribution": attribution,
        "cleanup": cleanup or {
            "processes_left": 0,
            "mounts_left": 0,
            "state_removed": False,
            "verified_at": "2026-12-08T01:21:35Z",
        },
        "artifacts": ["logs/deploy.log", "suites/nextest_ci-no-ufs/known_failures.json"],
    }
    if include_build:
        run["build"] = {
            "commit": COMMIT,
            "image": IMAGE,
            "toolchain": "rustc 1.98.1",
            "package_version": "main-aaaaaaa",
        }
    write_json(os.path.join(run_dir, "run.json"), run)
    return run_dir, run


LTP_OK = {
    "tool": "ltp",
    "suite": "posix-cv-smoke",
    "status": "completed",
    "return_code": 0,
    "passed_count": 53,
    "failed_count": 0,
    "total_count": 53,
    "test_cases": [{"name": "access01", "status": "PASSED"}],
}
LTP_FAIL = dict(LTP_OK, status="failed", return_code=1, passed_count=52, failed_count=1,
                test_cases=[{"name": "gf20", "status": "FAILED"}])
NEXTEST_FAILED = {
    "status": "failed",
    "counts": {"total": 4020, "passed": 4008, "failed": 12, "skipped": 0},
    "success_rate": 0.99,
    "duration_ms": 1922830,
    "exit_code": 100,
    "known_failures": 11,
    "new_failures": 1,
}
NEXTEST_KNOWN_ONLY = dict(NEXTEST_FAILED, known_failures=12, new_failures=0)


def classified(known, new):
    known_cases = ["pkg::test_file::test_%02d" % index for index in range(known)]
    new_cases = ["pkg::test_file::new_%02d" % index for index in range(new)]
    return {
        "failed": known + new,
        "known": known,
        "new": new,
        "known_cases": known_cases,
        "new_cases": new_cases,
        "stale_entries": [],
    }


class RenderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def render(self, run_dir, run):
        return rpr.render(run, run_dir)

    def assert_public(self, text):
        for needle in ("20261208_012057", HOSTNAME, COMMIT, "b" * 64, IMAGE,
                       "Rocky Linux", "/data/", "~/"):
            self.assertNotIn(needle, text)
        self.assertEqual([], rpr.validate_document(text))

    def test_passed_run_is_go_and_redacted(self):
        run_dir, run = make_run(self.tmp, suites=[
            suite("ltp", "posix-cv-smoke", "passed",
                  {"total": 53, "passed": 53, "failed": 0, "skipped": 0},
                  result=LTP_OK, duration_ms=9267),
        ])
        text, meta = self.render(run_dir, run)
        self.assertEqual("GO", meta["verdict"])
        self.assertIn("> [!TIP]", text)
        self.assertIn("tags: [container-lane, daily, go]", text)
        self.assertIn("| ltp:posix-cv-smoke | PASS | 53 | 53 | 0 | 0 | - | - | 9.3s |", text)
        self.assertNotIn("## Failures and attribution", text)
        self.assertIn("## Publication note", text)
        self.assertEqual([], rpr.validate_document(text, meta["date"]))
        self.assert_public(text)
        self.assertLessEqual(meta["bytes"], rpr.MAX_BYTES)

    def test_new_failure_is_no_go(self):
        run_dir, run = make_run(self.tmp, status="failed", suites=[
            suite("ltp", "posix-cv-smoke", "passed",
                  {"total": 53, "passed": 53, "failed": 0, "skipped": 0}, result=LTP_OK),
            suite("nextest", "ci-no-ufs", "failed",
                  {"total": 4020, "passed": 4008, "failed": 12, "skipped": 0},
                  result=NEXTEST_FAILED, classified=classified(11, 1),
                  duration_ms=1922830),
        ])
        text, meta = self.render(run_dir, run)
        self.assertEqual("NO-GO", meta["verdict"])
        self.assertIn("> [!CAUTION]", text)
        self.assertIn("tags: [container-lane, daily, no-go]", text)
        self.assertIn("pkg::test_file::new_00", text)
        self.assertIn("pkg::test_file::test_00", text)
        self.assertIn("| nextest:ci-no-ufs | FAIL | 4020 | 4008 | 12 | 0 | 11 | 1 | 32m03s |", text)
        self.assertIn("Open a product defect", text)
        self.assertEqual([], rpr.validate_document(text, meta["date"]))
        self.assert_public(text)

    def test_known_failures_only_is_go(self):
        run_dir, run = make_run(self.tmp, status="failed", suites=[
            suite("nextest", "ci-no-ufs", "failed",
                  {"total": 4020, "passed": 4008, "failed": 12, "skipped": 0},
                  result=NEXTEST_KNOWN_ONLY, classified=classified(12, 0)),
        ])
        text, meta = self.render(run_dir, run)
        self.assertEqual("GO", meta["verdict"])
        self.assertIn("12** known failures", text)
        self.assertIn("## Failures and attribution", text)
        self.assertIn("Known failures", text)
        self.assertEqual([], rpr.validate_document(text, meta["date"]))
        self.assert_public(text)

    def test_known_only_nextest_with_passing_ltp_is_go(self):
        run_dir, run = make_run(self.tmp, status="failed", suites=[
            suite("ltp", "posix-cv-smoke", "passed",
                  {"total": 53, "passed": 53, "failed": 0, "skipped": 0}, result=LTP_OK),
            suite("nextest", "ci-no-ufs", "failed",
                  {"total": 4020, "passed": 4008, "failed": 12, "skipped": 0},
                  result=NEXTEST_KNOWN_ONLY, classified=classified(12, 0),
                  duration_ms=1922830),
        ])
        text, meta = self.render(run_dir, run)
        self.assertEqual("GO", meta["verdict"])
        self.assertIn("| New regressions | No failures outside the known baseline | 0 new failures | PASS |",
                      text)
        self.assertEqual([], rpr.validate_document(text, meta["date"]))
        self.assert_public(text)

    def test_unclassified_failure_is_no_go_even_with_known_suite(self):
        run_dir, run = make_run(self.tmp, status="failed", suites=[
            suite("ltp", "posix-cv-smoke", "failed",
                  {"total": 53, "passed": 52, "failed": 1, "skipped": 0},
                  result=LTP_FAIL),
            suite("nextest", "ci-no-ufs", "failed",
                  {"total": 4020, "passed": 4008, "failed": 12, "skipped": 0},
                  result=NEXTEST_KNOWN_ONLY, classified=classified(12, 0),
                  duration_ms=1922830),
        ])
        text, meta = self.render(run_dir, run)
        self.assertEqual("NO-GO", meta["verdict"])
        self.assertIn("| New regressions | No failures outside the known baseline | 0 new failures | FAIL |",
                      text)
        self.assertEqual([], rpr.validate_document(text, meta["date"]))
        self.assert_public(text)

    def test_zero_known_failure_classification_is_no_go(self):
        run_dir, run = make_run(self.tmp, status="failed", suites=[
            suite("ltp", "posix-cv-smoke", "failed",
                  {"total": 53, "passed": 52, "failed": 1, "skipped": 0},
                  result=LTP_FAIL, classified=classified(0, 0)),
            suite("nextest", "ci-no-ufs", "failed",
                  {"total": 4020, "passed": 4008, "failed": 12, "skipped": 0},
                  result=NEXTEST_KNOWN_ONLY, classified=classified(12, 0),
                  duration_ms=1922830),
        ])
        text, meta = self.render(run_dir, run)
        self.assertEqual("NO-GO", meta["verdict"])
        self.assertIn("| New regressions | No failures outside the known baseline | 0 new failures | FAIL |",
                      text)
        self.assertEqual([], rpr.validate_document(text, meta["date"]))
        self.assert_public(text)

    def test_real_v3_fixture_renders_go(self):
        run_dir = os.path.join(self.tmp, "20261208_095727-p1-main")
        suite_dir = os.path.join(run_dir, "suites", "nextest_ci-no-ufs")
        os.makedirs(suite_dir)
        shutil.copy(os.path.join(FIXTURES, "run-v3-known-failures.json"),
                    os.path.join(run_dir, "run.json"))
        shutil.copy(os.path.join(FIXTURES, "nextest-result-v3.json"),
                    os.path.join(suite_dir, "result.json"))
        shutil.copy(os.path.join(FIXTURES, "known-failures-v3.json"),
                    os.path.join(suite_dir, "known_failures.json"))
        with open(os.path.join(run_dir, "run.json"), encoding="utf-8") as handle:
            run = json.load(handle)
        text, meta = self.render(run_dir, run)
        self.assertEqual("GO", meta["verdict"])
        self.assertIn("**11** known failures", text)
        self.assertIn("| New regressions | No failures outside the known baseline | 0 new failures | PASS |", text)
        self.assertEqual([], rpr.validate_document(text, meta["date"]))
        self.assert_public(text)

    def test_build_failure_is_no_go_and_hides_message(self):
        run_dir, run = make_run(
            self.tmp, status="build_failed", suites=[], deploy=[],
            attribution={"phase": "build", "reason": "build_failed",
                         "message": "failed at /data/secret on 10.1.2.3"})
        text, meta = self.render(run_dir, run)
        self.assertEqual("NO-GO", meta["verdict"])
        self.assertIn("No suites ran.", text)
        self.assertIn("| Build | Scoped build produced a usable dist | failed | FAIL |", text)
        self.assertIn("Phase: **build**. Reason: **build_failed**.", text)
        self.assertNotIn("/data/secret", text)
        self.assertNotIn("10.1.2.3", text)
        self.assertEqual([], rpr.validate_document(text, meta["date"]))
        self.assert_public(text)

    def test_deploy_failure_reports_phase_only(self):
        run_dir, run = make_run(
            self.tmp, status="deploy_failed", suites=[],
            deploy=[{"name": "readiness", "status": "failed", "duration_ms": 120000}],
            attribution={"phase": "readiness", "reason": "readiness_timeout",
                         "message": "curl /var/lib/curvine-cvtest/x 192.168.1.4"})
        text, meta = self.render(run_dir, run)
        self.assertEqual("NO-GO", meta["verdict"])
        self.assertIn("Phase: **readiness**. Reason: **readiness_timeout**.", text)
        self.assertNotIn("/var/lib", text)
        self.assertNotIn("192.168.1.4", text)
        self.assertEqual([], rpr.validate_document(text, meta["date"]))
        self.assert_public(text)

    def test_tests_phase_attribution_is_rendered(self):
        run_dir, run = make_run(
            self.tmp, status="failed", suites=[
                suite("nextest", "ci-no-ufs", "failed",
                      {"total": 4020, "passed": 4008, "failed": 12, "skipped": 0},
                      result=NEXTEST_FAILED, classified=classified(11, 1)),
            ],
            attribution={"phase": "tests", "reason": "test_failures",
                         "message": "nextest: /data/x 10.0.0.1"})
        text, meta = self.render(run_dir, run)
        self.assertEqual("NO-GO", meta["verdict"])
        self.assertIn("Phase: **tests**. Reason: **test_failures**.", text)
        self.assertIn("failed in the **tests** phase", text)
        self.assertNotIn("/data/x", text)
        self.assertEqual([], rpr.validate_document(text, meta["date"]))
        self.assert_public(text)

    def test_cleanup_leftovers_are_no_go(self):
        run_dir, run = make_run(self.tmp, cleanup={
            "processes_left": 1, "mounts_left": 0, "state_removed": False,
            "verified_at": "2026-12-08T01:21:35Z"}, suites=[
            suite("ltp", "posix-cv-smoke", "passed",
                  {"total": 53, "passed": 53, "failed": 0, "skipped": 0}, result=LTP_OK),
        ])
        text, meta = self.render(run_dir, run)
        self.assertEqual("NO-GO", meta["verdict"])
        self.assertIn("| Resource cleanup | No leftover processes or mounts | 1 processes / 0 mounts | FAIL |", text)
        self.assertEqual([], rpr.validate_document(text, meta["date"]))
        self.assert_public(text)

    def test_underscored_suite_names_survive_sanitizing(self):
        run_dir, run = make_run(self.tmp, suites=[
            suite("ltp", "fs_perms_simple", "passed",
                  {"total": 18, "passed": 18, "failed": 0, "skipped": 0},
                  result=dict(LTP_OK, suite="fs_perms_simple", total_count=18,
                              test_cases=[{"name": "chmod01", "status": "PASSED"}])),
        ])
        text, meta = self.render(run_dir, run)
        self.assertIn("| ltp:fs_perms_simple | PASS | 18 |", text)
        self.assertNotIn("unknown:unknown", text)
        self.assert_public(text)

    def test_profiles_add_a_summary_table(self):
        run_dir, run = make_run(self.tmp, status="known_failures", suites=[
            suite("ltp", "posix-cv-smoke", "passed",
                  {"total": 53, "passed": 53, "failed": 0, "skipped": 0}, result=LTP_OK),
            suite("nextest", "ci-no-ufs", "failed",
                  {"total": 4020, "passed": 4009, "failed": 11, "skipped": 0},
                  result=NEXTEST_KNOWN_ONLY, classified=classified(11, 0)),
        ])
        profiles = [
            {"name": "ltp:posix-cv-smoke", "preflight": "PASS", "result": "PASS",
             "duration_ms": 5000, "class": "passed", "cleanup": "PASSED"},
            {"name": "ltp:posix-io", "preflight": "PASS", "result": "PASS",
             "duration_ms": 9000, "class": "known_failures", "cleanup": "PASSED"},
        ]
        text, meta = rpr.render(run, run_dir, profiles)
        self.assertIn("### Profile summary", text)
        self.assertIn("| ltp:posix-io | PASS | PASS | 9.0s | known_failures | PASSED |", text)
        self.assertIn("Container lane **PASSED**; ran **2** profiles, **2** passed, "
                      "**0** failed.", text)
        self.assertIn("| Profiles |", text)
        self.assertIn("All **2** profiles ran without new regressions", text)
        # The per-run deploy table would claim one profile covered every run.
        self.assertNotIn("### Deploy", text)
        self.assertEqual("GO", meta["verdict"])
        self.assertEqual([], rpr.validate_document(text, meta["date"]))
        self.assert_public(text)

    def test_a_failed_profile_blocks_the_release_decision(self):
        run_dir, run = make_run(self.tmp, status="known_failures", suites=[
            suite("ltp", "posix-cv-smoke", "passed",
                  {"total": 53, "passed": 53, "failed": 0, "skipped": 0}, result=LTP_OK),
        ])
        profiles = [
            {"name": "ltp:posix-cv-smoke", "preflight": "PASS", "result": "PASS",
             "duration_ms": 5000, "class": "passed", "cleanup": "PASSED"},
            {"name": "ltp:posix-io", "preflight": "FAIL", "result": "FAIL",
             "duration_ms": 9000, "class": "deploy_failed", "cleanup": "FAILED"},
        ]
        text, meta = rpr.render(run, run_dir, profiles)
        self.assertEqual("NO-GO", meta["verdict"])
        self.assertIn("> [!CAUTION]", text)
        self.assertIn("**1** of **2** profiles did not pass", text)
        self.assertEqual([], rpr.validate_document(text, meta["date"]))
        self.assert_public(text)

    def test_repeated_case_names_are_listed_once(self):
        repeated = {"failed": 4, "known": 4, "new": 0,
                    "known_cases": ["pkg::a", "pkg::a", "pkg::b", "pkg::b"],
                    "new_cases": [], "stale_entries": []}
        run_dir, run = make_run(self.tmp, status="known_failures", suites=[
            suite("nextest", "ci-no-ufs", "failed",
                  {"total": 4020, "passed": 4016, "failed": 4, "skipped": 0},
                  result=NEXTEST_KNOWN_ONLY, classified=repeated),
        ])
        text, meta = self.render(run_dir, run)
        self.assertEqual(text.count("- pkg::a"), 1)
        self.assertIn("- pkg::b", text)
        self.assertIn("### Failed case reconciliation", text)
        self.assertIn("| nextest:ci-no-ufs | 4 | 2 | 2 |", text)
        self.assertEqual([], rpr.validate_document(text, meta["date"]))
        self.assert_public(text)

    def test_date_is_utc_start_date(self):
        run_dir, run = make_run(self.tmp, started="2026-12-07T18:30:00Z")
        _, meta = self.render(run_dir, run)
        self.assertEqual("2026-12-07", meta["date"])
        self.assertEqual("2026-12-07", rpr.report_date("2026-12-07T18:30:00"))

    def test_find_run_json_prefers_newest(self):
        older = os.path.join(self.tmp, "older")
        newer = os.path.join(self.tmp, "newer")
        os.makedirs(older)
        os.makedirs(newer)
        write_json(os.path.join(older, "run.json"), {"status": "passed"})
        write_json(os.path.join(newer, "run.json"), {"status": "failed"})
        os.utime(os.path.join(older, "run.json"), (1000, 1000))
        os.utime(os.path.join(newer, "run.json"), (2000, 2000))
        self.assertEqual(os.path.join(newer, "run.json"),
                         rpr.find_run_json(self.tmp))


class ValidatorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        run_dir, run = make_run(self.tmp, suites=[
            suite("ltp", "posix-cv-smoke", "passed",
                  {"total": 53, "passed": 53, "failed": 0, "skipped": 0}, result=LTP_OK),
        ])
        self.text, self.meta = rpr.render(run, run_dir)

    def assert_rejected(self, text, fragment):
        errors = rpr.validate_document(text)
        self.assertTrue(any(fragment in error for error in errors), errors)

    def test_rejects_backtick(self):
        self.assert_rejected(self.text.replace("### Conclusion", "### `Conclusion`"), "backticks")

    def test_rejects_cjk(self):
        self.assert_rejected(self.text.replace("Conclusion", "结论"), "CJK")

    def test_rejects_absolute_path(self):
        self.assert_rejected(self.text.replace("No defects", "/data/x No defects"), "absolute path")

    def test_rejects_ip(self):
        self.assert_rejected(self.text.replace("No defects", "10.0.0.1 No defects"), "IPv4")

    def test_rejects_h1(self):
        self.assert_rejected(self.text.replace("## Test results", "# Test results"), "H1")

    def test_rejects_raw_html(self):
        self.assert_rejected(self.text.replace("No defects", "<script>x</script>"), "angle")

    def test_rejects_bad_table(self):
        self.assert_rejected(self.text.replace("| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
                                               "| --- | --- | --- |"), "table header/separator")

    def test_rejects_tag_mismatch(self):
        self.assert_rejected(self.text.replace("daily, go]", "daily, no-go]"), "tags disagree")

    def test_rejects_future_date(self):
        future = self.text.replace("2026-12-08", "2099-01-01")
        self.assert_rejected(future, "future")

    def test_rejects_bad_weight(self):
        self.assert_rejected(self.text.replace("weight: -20261208", "weight: -1"), "weight")


class PublisherTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        run_dir, run = make_run(self.tmp, suites=[
            suite("ltp", "posix-cv-smoke", "passed",
                  {"total": 53, "passed": 53, "failed": 0, "skipped": 0}, result=LTP_OK),
        ])
        self.text, self.meta = rpr.render(run, run_dir)
        self.report = os.path.join(self.tmp, "report.md")
        self.meta_path = os.path.join(self.tmp, "meta.json")
        with open(self.report, "w", encoding="utf-8") as handle:
            handle.write(self.text)
        write_json(self.meta_path, self.meta)

    def test_payload_shape(self):
        payload, filename = pub.build_payload(self.text, self.meta)
        data = json.loads(payload.decode("utf-8"))
        self.assertEqual("curvine-container-report", data["event_type"])
        self.assertEqual("container-lane", data["client_payload"]["slug"])
        self.assertEqual(self.meta["date"], data["client_payload"]["date"])
        self.assertEqual("release", data["client_payload"]["channel"])
        self.assertEqual(self.text, data["client_payload"]["content"])
        self.assertEqual("%s-container-lane.md" % self.meta["date"], filename)
        self.assertLessEqual(len(payload), pub.MAX_PAYLOAD_BYTES)

    def test_probe_channel_is_tagged(self):
        payload, _ = pub.build_payload(self.text, self.meta, "probe")
        data = json.loads(payload.decode("utf-8"))
        self.assertEqual("probe", data["client_payload"]["channel"])

    def test_rejects_unknown_channel(self):
        with self.assertRaises(ValueError):
            pub.build_payload(self.text, self.meta, "staging")

    def test_withdraw_payload_carries_no_content(self):
        payload, filename = pub.build_withdraw_payload(self.meta, "probe")
        data = json.loads(payload.decode("utf-8"))
        self.assertEqual("curvine-container-report-withdraw", data["event_type"])
        self.assertEqual("probe", data["client_payload"]["channel"])
        self.assertNotIn("content", data["client_payload"])
        self.assertEqual("%s-container-lane.md" % self.meta["date"], filename)

    def test_withdraw_dry_run_needs_only_meta(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            code = pub.main(["--meta", self.meta_path, "--withdraw", "--dry-run"])
        self.assertEqual(0, code)

    def test_repo_and_channel_come_from_environment(self):
        proc = mock.Mock(returncode=0, stdout=b"", stderr=b"")
        env = {"GH_TOKEN": "t", "TEST_REPORTS_REPO": "szbr00/test-reports",
               "TEST_REPORTS_CHANNEL": "probe"}
        with mock.patch.object(pub.shutil, "which", return_value="/usr/bin/gh"), \
             mock.patch.object(pub.subprocess, "run", return_value=proc) as run, \
             mock.patch.dict(os.environ, env, clear=True):
            code = pub.main(["--report", self.report, "--meta", self.meta_path])
        self.assertEqual(0, code)
        self.assertIn("repos/szbr00/test-reports/dispatches", run.call_args.args[0])
        sent = json.loads(run.call_args.kwargs["input"].decode("utf-8"))
        self.assertEqual("probe", sent["client_payload"]["channel"])

    def test_rejects_wrong_slug(self):
        meta = dict(self.meta, slug="full-chain")
        with self.assertRaises(ValueError):
            pub.build_payload(self.text, meta)

    def test_rejects_oversize_payload(self):
        with self.assertRaises(ValueError):
            pub.build_payload("x" * (pub.MAX_PAYLOAD_BYTES + 1), self.meta)

    def test_dry_run_needs_no_gh_or_token(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            code = pub.main(["--report", self.report, "--meta", self.meta_path, "--dry-run"])
        self.assertEqual(0, code)

    def test_dispatch_uses_gh_without_printing_token(self):
        proc = mock.Mock(returncode=0, stdout=b"", stderr=b"")
        with mock.patch.object(pub.shutil, "which", return_value="/usr/bin/gh"), \
             mock.patch.object(pub.subprocess, "run", return_value=proc) as run, \
             mock.patch.dict(os.environ, {"GH_TOKEN": "secret-token"}, clear=True):
            code = pub.main(["--report", self.report, "--meta", self.meta_path])
        self.assertEqual(0, code)
        self.assertEqual("secret-token", run.call_args.kwargs["env"]["GH_TOKEN"])
        self.assertIn("repos/CurvineIO/test-reports/dispatches", run.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
