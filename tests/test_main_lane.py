import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPEC = importlib.util.spec_from_file_location(
    "main_lane", os.path.join(ROOT, "lanes", "main_lane.py")
)
main_lane = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(main_lane)


def git(repo, *args, check=True):
    return subprocess.run(
        ["git", "-C", repo] + list(args),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=check,
    ).stdout.strip()


def make_repo(tmp):
    repo = os.path.join(tmp, "repo")
    os.makedirs(repo)
    subprocess.run(["git", "init", "-b", "main", repo], check=True, stdout=subprocess.DEVNULL)
    git(repo, "config", "user.email", "lane@example.invalid")
    git(repo, "config", "user.name", "lane")
    with open(os.path.join(repo, "tracked.txt"), "w", encoding="utf-8") as handle:
        handle.write("one\n")
    git(repo, "add", "tracked.txt")
    git(repo, "commit", "-m", "initial")
    return repo


class VersionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = make_repo(self.tmp)

    def test_branch_version(self):
        short = git(self.repo, "rev-parse", "--short", "HEAD")
        self.assertEqual(main_lane.predict_version(self.repo), "main-%s" % short)

    def test_tagged_head_uses_tag_and_strips_v(self):
        short = git(self.repo, "rev-parse", "--short", "HEAD")
        git(self.repo, "tag", "v0.6.1-alpha")
        self.assertEqual(
            main_lane.predict_version(self.repo), "0.6.1-alpha-%s" % short
        )

    def test_detached_head_is_rejected(self):
        git(self.repo, "checkout", "--detach", "HEAD")
        with self.assertRaises(main_lane.LaneError):
            main_lane.predict_version(self.repo)

    def test_dirty_tracked_file_suffixes_version(self):
        with open(os.path.join(self.repo, "tracked.txt"), "w", encoding="utf-8") as handle:
            handle.write("two\n")
        short = git(self.repo, "rev-parse", "--short", "HEAD")
        self.assertEqual(
            main_lane.predict_version(self.repo), "main-%s-dirty" % short
        )

    def test_sanitize_component(self):
        self.assertEqual(main_lane.sanitize_component("codex/fix-1243"), "codex-fix-1243")
        self.assertEqual(main_lane.sanitize_component("release/1.0"), "release-1.0")


class CheckoutTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = make_repo(self.tmp)
        git(self.repo, "remote", "add", "origin", self.repo)
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")

    def _cfg(self):
        return {"repo": self.repo, "remote": "origin", "branch": "main", "fetch": False, "update": False}

    def test_clean_checkout_matches_upstream(self):
        self.assertEqual(
            main_lane.ensure_checkout(self._cfg()), git(self.repo, "rev-parse", "HEAD")
        )

    def test_dirty_checkout_is_rejected(self):
        with open(os.path.join(self.repo, "tracked.txt"), "w", encoding="utf-8") as handle:
            handle.write("dirty\n")
        with self.assertRaises(main_lane.LaneError) as caught:
            main_lane.ensure_checkout(self._cfg())
        self.assertIn("not clean", str(caught.exception))

    def test_wrong_branch_is_rejected(self):
        git(self.repo, "checkout", "-b", "other")
        with self.assertRaises(main_lane.LaneError) as caught:
            main_lane.ensure_checkout(self._cfg())
        self.assertIn("expected branch main", str(caught.exception))

    def test_missing_loose_tag_ref_is_restored(self):
        git(self.repo, "tag", "v0.6.1-alpha")
        git(self.repo, "pack-refs", "--all")
        common = git(self.repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
        loose = os.path.join(common, "refs", "tags", "v0.6.1-alpha")
        self.assertFalse(os.path.exists(loose))
        main_lane.ensure_checkout(self._cfg())
        self.assertTrue(os.path.exists(loose))


class ConfigTest(unittest.TestCase):
    def _env(self, **overrides):
        env = {
            "REPO_DIR": "/repo",
            "CVTEST_DIR": "/cvtest",
            "RUNS_DIR": "/runs",
            "IMAGE": "curvine/curvine-tests@sha256:" + "a" * 64,
        }
        env.update(overrides)
        return env

    def test_valid(self):
        cfg = main_lane.load_config(self._env())
        self.assertEqual(cfg["instance"], "p1-main")
        self.assertEqual(
            cfg["suites"],
            [
                "ltp:posix-cv-smoke",
                "ltp:fs_perms_simple",
                "ltp:fsx",
                "ltp:fs_bind",
                "ltp:smoketest",
                "ltp:io",
                "ltp:fs-jfs",
                "ltp:syscalls-jfs",
            ],
        )
        self.assertEqual(cfg["cargo_jobs"], 4)
        self.assertEqual(cfg["lane_timeout"], 18000)
        self.assertEqual(cfg["suite_timeouts"]["ltp:syscalls-jfs"], 4200)
        self.assertTrue(cfg["run_tests"])
        self.assertFalse(cfg["run_perf"])
        self.assertEqual(cfg["perf_timeout"], 2700)
        self.assertEqual(cfg["nextest_profile"], "ci-no-ufs")
        self.assertEqual(cfg["nextest_features"], "curvine-server/fault-injection")
        self.assertEqual(cfg["nextest_timeout"], 4800)
        self.assertEqual(cfg["cargo_cache"], "curvine-main-lane-cargo")
        self.assertEqual(cfg["cargo_registry_dir"], "")
        self.assertEqual(cfg["rustup_toolchains_dir"], "")
        self.assertEqual(cfg["profile_debug"], "line-tables-only")
        self.assertTrue(cfg["known_failures"].endswith("config/known-failures.txt"))

    def test_registry_dir_disables_named_volume(self):
        cfg = main_lane.load_config(
            self._env(CARGO_REGISTRY_DIR="/cache/cargo", RUSTUP_TOOLCHAINS_DIR="/cache/rustup")
        )
        self.assertEqual(cfg["cargo_cache"], "")
        self.assertEqual(cfg["cargo_registry_dir"], "/cache/cargo")
        self.assertEqual(cfg["rustup_toolchains_dir"], "/cache/rustup")

    def test_local_image_id_is_accepted(self):
        cfg = main_lane.load_config(self._env(IMAGE="sha256:" + "b" * 64))
        self.assertEqual(cfg["image"], "sha256:" + "b" * 64)

    def test_nextest_can_be_disabled(self):
        cfg = main_lane.load_config(self._env(RUN_NEXTEST="0"))
        self.assertFalse(cfg["run_tests"])

    def test_perf_is_opt_in_and_bounded(self):
        cfg = main_lane.load_config(self._env(RUN_PERF="1", PERF_TIMEOUT="1200"))
        self.assertTrue(cfg["run_perf"])
        self.assertEqual(cfg["perf_timeout"], 1200)
        with self.assertRaises(main_lane.LaneError):
            main_lane.load_config(self._env(PERF_TIMEOUT="soon"))

    def test_a_kept_cluster_disables_perf(self):
        cfg = main_lane.load_config(self._env(RUN_PERF="1", KEEP_CLUSTER="1"))
        self.assertFalse(main_lane.perf_enabled(cfg))

    def test_timeout_override(self):
        cfg = main_lane.load_config(self._env(LANE_TIMEOUT="120"))
        self.assertEqual(cfg["lane_timeout"], 120)

    def test_image_must_be_digest_pinned(self):
        with self.assertRaises(main_lane.LaneError):
            main_lane.load_config(self._env(IMAGE="curvine/curvine-tests:rocky9"))

    def test_bad_integer_is_rejected(self):
        with self.assertRaises(main_lane.LaneError):
            main_lane.load_config(self._env(CARGO_BUILD_JOBS="many"))

    def test_bad_instance_is_rejected(self):
        with self.assertRaises(main_lane.LaneError):
            main_lane.load_config(self._env(INSTANCE_ID="../escape"))

    def test_bad_cargo_volume_is_rejected(self):
        with self.assertRaises(main_lane.LaneError):
            main_lane.load_config(self._env(CARGO_CACHE_VOLUME="../escape"))

    def test_suites_accept_an_ordered_list(self):
        cfg = main_lane.load_config(
            self._env(SUITES=" ltp:posix-cv-smoke, nextest:ci-no-ufs ,ltp:posix-cv-smoke")
        )
        self.assertEqual(cfg["suites"], ["ltp:posix-cv-smoke", "nextest:ci-no-ufs"])

    def test_legacy_suite_env_still_applies(self):
        cfg = main_lane.load_config(self._env(SUITE="ltp:posix-cv-edge"))
        self.assertEqual(cfg["suites"], ["ltp:posix-cv-edge"])

    def test_suites_accept_upstream_ltp_names(self):
        cfg = main_lane.load_config(
            self._env(SUITES="ltp:fs_perms_simple,ltp:fcntl-locktests")
        )
        self.assertEqual(cfg["suites"], ["ltp:fs_perms_simple", "ltp:fcntl-locktests"])

    def test_suites_must_look_like_tool_names(self):
        for bad in ("LTP:posix-cv-smoke", "ltp posix-cv-smoke", "ltp:", "ltp:../../etc"):
            with self.assertRaises(main_lane.LaneError):
                main_lane.load_config(self._env(SUITES=bad))

    def test_suites_reject_a_shell_injection(self):
        with self.assertRaises(main_lane.LaneError):
            main_lane.load_config(self._env(SUITES="ltp:x;rm -rf /"))

    def test_empty_suites_is_rejected(self):
        with self.assertRaises(main_lane.LaneError):
            main_lane.load_config(self._env(SUITES=" , "))

    def test_suite_timeouts_override_one_entry(self):
        cfg = main_lane.load_config(self._env(SUITE_TIMEOUTS="ltp:syscalls-jfs=5400"))
        self.assertEqual(cfg["suite_timeouts"]["ltp:syscalls-jfs"], 5400)
        self.assertEqual(cfg["suite_timeouts"]["ltp:fsx"], 900)

    def test_suite_timeouts_reject_bad_entries(self):
        for bad in ("ltp:syscalls-jfs", "ltp:syscalls-jfs=soon", "ltp:syscalls-jfs=0", "nope=60"):
            with self.assertRaises(main_lane.LaneError):
                main_lane.load_config(self._env(SUITE_TIMEOUTS=bad))


class SuiteBudgetTest(unittest.TestCase):
    def setUp(self):
        self.now = time.monotonic()
        self.cfg = {
            "lane_timeout": 18000,
            "suite_timeouts": dict(main_lane.SUITE_TIMEOUTS),
            "run_tests": False,
            "run_perf": False,
            "nextest_timeout": 4800,
            "perf_timeout": 2700,
        }

    def _budget(self, suite, elapsed=0, cfg=None, extras=False):
        return main_lane.suite_budget(
            cfg or self.cfg, self.now - elapsed, suite, extras=extras
        )

    def test_known_suite_uses_its_cap(self):
        self.assertEqual(self._budget("ltp:fs_perms_simple"), 600)
        self.assertEqual(self._budget("ltp:syscalls-jfs"), 4200)

    def test_unknown_suite_gets_the_neutral_cap(self):
        self.assertEqual(
            self._budget("ltp:posix-cv-edge"), main_lane.DEFAULT_SUITE_TIMEOUT
        )

    def test_elapsed_time_trims_the_cap(self):
        self.assertEqual(self._budget("ltp:syscalls-jfs", elapsed=15000), 3000)

    def test_floor_when_the_budget_is_spent(self):
        self.assertEqual(
            self._budget("ltp:syscalls-jfs", elapsed=17999), main_lane.MIN_SUITE_TIMEOUT
        )

    def test_first_container_carries_nextest_and_perf(self):
        cfg = dict(self.cfg, run_tests=True, run_perf=True)
        self.assertEqual(
            self._budget("ltp:fsx", cfg=cfg, extras=True),
            900 + 4800 + 2700,
        )

    def test_kept_cluster_drops_the_perf_reservation(self):
        cfg = dict(self.cfg, run_tests=False, run_perf=True, keep_cluster=True)
        self.assertEqual(self._budget("ltp:fsx", cfg=cfg, extras=True), 900)

    def test_later_containers_get_no_extras(self):
        cfg = dict(self.cfg, run_tests=True, run_perf=True)
        self.assertEqual(self._budget("ltp:fsx", cfg=cfg), 900)


class NextestBudgetTest(unittest.TestCase):
    def test_requested_timeout_is_passed_through(self):
        self.assertEqual(main_lane.nextest_budget({"nextest_timeout": 4800}), 4800)
        self.assertEqual(main_lane.nextest_budget({"nextest_timeout": 600}), 600)


class ManifestTest(unittest.TestCase):
    def setUp(self):
        self.cfg = {
            "instance": "p1-main",
            "image": "curvine/curvine-tests@sha256:" + "a" * 64,
            "cargo_jobs": 4,
            "keep_cluster": False,
            "base_dir": "/repo",
            "known_failures": "/repo/config/known-failures.txt",
            "run_tests": True,
            "run_perf": False,
            "perf_timeout": 3600,
            "nextest_profile": "ci-no-ufs",
            "nextest_features": "curvine-server/fault-injection",
            "nextest_timeout": 7200,
            "cargo_cache": "curvine-main-lane-cargo",
            "cargo_registry_dir": "",
            "rustup_toolchains_dir": "",
            "profile_debug": "line-tables-only",
        }

    def test_build_dir_manifest_shape(self):
        head = "d" * 40
        manifest = main_lane.build_manifest(
            self.cfg, head, "main-dec55ca3", "rustc 1.98.1 (test)"
        )
        self.assertEqual(manifest["schema_version"], 1)
        self.assertEqual(manifest["artifact"]["source"], "build_dir")
        self.assertEqual(manifest["artifact"]["path"], "/workspace/build/dist")
        self.assertNotIn("sha256", manifest["artifact"])
        self.assertEqual(manifest["build"]["commit"], head)
        self.assertFalse(manifest["build"]["dirty"])
        self.assertTrue(manifest["fuse"]["enabled"])
        self.assertTrue(manifest["dirs"]["logs"].startswith(manifest["instance"]["work_dir"] + "/"))

    def test_container_command_mounts_and_env(self):
        cfg = dict(
            self.cfg,
            repo="/src",
            cvtest="/checkout",
            lane_timeout=60,
            suite_budget=900,
        )
        cmd = main_lane.container_command(
            cfg,
            "/runs/20261207_000000-p1-main",
            "a" * 40,
            "main-deadbee",
            "lane-name",
            "/lane",
            "ltp:posix-cv-smoke",
        )
        joined = " ".join(cmd)
        self.assertIn("/src:/workspace", joined)
        self.assertIn("/checkout:/cvtest:ro", joined)
        self.assertIn("/runs/20261207_000000-p1-main:/runs", joined)
        self.assertIn("SUITE=ltp:posix-cv-smoke", joined)
        self.assertIn("SUITE_BUDGET=900", joined)
        self.assertIn("CONTAINER_BUDGET=60", joined)
        self.assertIn("EXPECTED_COMMIT=" + "a" * 40, joined)
        self.assertIn("EXPECTED_VERSION=main-deadbee", joined)
        self.assertIn("--device /dev/fuse", joined)
        self.assertIn("net.ipv6.conf.all.disable_ipv6=1", joined)
        self.assertNotIn("/automation:/automation:ro", joined)
        self.assertIn("/repo/config/known-failures.txt:/known-failures:ro", joined)
        self.assertIn("RUN_NEXTEST=1", joined)
        self.assertIn("RUN_PERF=0", joined)
        self.assertIn("PERF_TIMEOUT=3600", joined)
        self.assertIn("IMAGE=curvine/curvine-tests@sha256:", joined)
        self.assertIn("RUN_ID=20261207_000000-p1-main", joined)
        self.assertIn("LANE_NAME=main-lane", joined)
        self.assertIn("NEXTEST_PROFILE=ci-no-ufs", joined)
        self.assertIn("NEXTEST_TIMEOUT=7200", joined)
        self.assertIn("KNOWN_FAILURES=/known-failures", joined)
        self.assertIn("HOST_UID=", joined)
        self.assertIn("curvine-main-lane-cargo:/root/.cargo/registry", joined)
        self.assertIn("CARGO_PROFILE_DEV_DEBUG=line-tables-only", joined)
        self.assertIn("CARGO_PROFILE_TEST_DEBUG=line-tables-only", joined)
        self.assertIn("CARGO_INCREMENTAL=0", joined)

    def test_kernel_config_mount_needs_the_release_config(self):
        with mock.patch.object(main_lane.os.path, "isfile", return_value=True):
            self.assertEqual(main_lane.kernel_config_mount(), "/boot")
        with mock.patch.object(main_lane.os.path, "isfile", return_value=False):
            self.assertIsNone(main_lane.kernel_config_mount())

    def test_container_command_mounts_boot_config_when_present(self):
        cfg = dict(
            self.cfg,
            repo="/src",
            cvtest="/checkout",
            lane_timeout=60,
            suite_budget=900,
        )
        args = (
            cfg, "/runs/20261207_000000-p1-main", "a" * 40, "main-deadbee",
            "lane-name", "/lane", "ltp:syscalls-jfs",
        )
        with mock.patch.object(main_lane, "kernel_config_mount", return_value="/boot"):
            joined = " ".join(main_lane.container_command(*args))
        self.assertIn("/boot:/boot:ro", joined)
        with mock.patch.object(main_lane, "kernel_config_mount", return_value=None):
            joined = " ".join(main_lane.container_command(*args))
        self.assertNotIn("/boot:/boot:ro", joined)

    def test_container_command_mounts_host_cgroups_when_present(self):
        cfg = dict(
            self.cfg,
            repo="/src",
            cvtest="/checkout",
            lane_timeout=60,
            suite_budget=900,
        )
        args = (
            cfg, "/runs/20261207_000000-p1-main", "a" * 40, "main-deadbee",
            "lane-name", "/lane", "ltp:syscalls-jfs",
        )
        with mock.patch.object(main_lane, "kernel_config_mount", return_value=None), \
                mock.patch.object(main_lane, "cgroup_mount", return_value="/sys/fs/cgroup"):
            joined = " ".join(main_lane.container_command(*args))
        self.assertIn("--cgroupns host", joined)
        self.assertIn("/sys/fs/cgroup:/sys/fs/cgroup:rw", joined)

    def test_container_command_uses_host_cache_dirs(self):
        cfg = dict(
            self.cfg,
            repo="/src",
            cvtest="/checkout",
            lane_timeout=60,
            cargo_cache="",
            cargo_registry_dir="/cache/cargo",
            rustup_toolchains_dir="/cache/rustup",
        )
        cmd = main_lane.container_command(
            cfg,
            "/runs/20261207_000000-p1-main",
            "a" * 40,
            "main-deadbee",
            "lane-name",
            "/lane",
            "ltp:posix-cv-smoke",
        )
        joined = " ".join(cmd)
        self.assertIn("/cache/cargo:/root/.cargo/registry", joined)
        self.assertIn("/cache/rustup:/root/.rustup", joined)
        self.assertNotIn("curvine-main-lane-cargo", joined)

    def test_disabled_nextest_skips_its_mounts(self):
        cfg = dict(
            self.cfg,
            repo="/src",
            cvtest="/checkout",
            lane_timeout=60,
            run_tests=False,
        )
        cmd = main_lane.container_command(
            cfg,
            "/runs/20261207_000000-p1-main",
            "a" * 40,
            "main-deadbee",
            "lane-name",
            "/lane",
            "ltp:posix-cv-smoke",
        )
        joined = " ".join(cmd)
        self.assertIn("RUN_NEXTEST=0", joined)
        self.assertIn("SUITE=ltp:posix-cv-smoke", joined)
        self.assertNotIn("KNOWN_FAILURES=", joined)
        self.assertNotIn("known-failures.txt:/known-failures", joined)
        self.assertIn("curvine-main-lane-cargo:/root/.cargo/registry", joined)

    def test_perf_does_not_change_the_container_timeout(self):
        cfg = dict(
            self.cfg,
            repo="/src",
            cvtest="/checkout",
            lane_timeout=60,
            run_perf=True,
            perf_timeout=120,
        )
        cmd = main_lane.container_command(
            cfg,
            "/runs/20261207_000000-p1-main",
            "a" * 40,
            "main-deadbee",
            "lane-name",
            "/lane",
            "ltp:posix-cv-smoke",
        )
        joined = " ".join(cmd)
        # suite_budget folded the perf reservation in before this point.
        self.assertEqual(cmd[3], "60")
        self.assertIn("RUN_PERF=1", joined)
        self.assertIn("PERF_TIMEOUT=120", joined)

    def test_kept_cluster_skips_perf(self):
        cfg = dict(
            self.cfg,
            repo="/src",
            cvtest="/checkout",
            lane_timeout=60,
            run_perf=True,
            perf_timeout=120,
            keep_cluster=True,
        )
        cmd = main_lane.container_command(
            cfg,
            "/runs/20261207_000000-p1-main",
            "a" * 40,
            "main-deadbee",
            "lane-name",
            "/lane",
            "ltp:posix-cv-smoke",
        )
        self.assertEqual(cmd[3], "60")
        self.assertIn("RUN_PERF=0", " ".join(cmd))


class EvidenceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _write(self, path, payload):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            if isinstance(payload, str):
                handle.write(payload)
            else:
                json.dump(payload, handle)

    def test_prefers_build_failure_run(self):
        self._write(os.path.join(self.tmp, "build-failure", "run.json"), {"status": "build_failed"})
        self._write(os.path.join(self.tmp, "20261207_000000-p1-main", "run.json"), {"status": "passed"})
        self.assertEqual(
            main_lane.find_run_json(self.tmp),
            os.path.join(self.tmp, "build-failure", "run.json"),
        )

    def test_archives_build_evidence_once(self):
        run_dir = os.path.join(self.tmp, "run")
        run_json = os.path.join(run_dir, "run.json")
        self._write(run_json, {"artifacts": ["logs/deploy.log"]})
        build_log = os.path.join(self.tmp, "work", "build.log")
        build_version = os.path.join(self.tmp, "dist", "build-version")
        self._write(build_log, "build\n")
        self._write(build_version, "package_version=main-dec55ca3\n")

        main_lane.archive_build_evidence(run_json, build_log, build_version)
        main_lane.archive_build_evidence(run_json, build_log, build_version)

        with open(run_json, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        self.assertEqual(
            data["artifacts"], ["logs/deploy.log", "logs/build.log", "build-version"]
        )
        self.assertTrue(os.path.isfile(os.path.join(run_dir, "logs", "build.log")))
        self.assertTrue(os.path.isfile(os.path.join(run_dir, "build-version")))

    def test_result_exit_codes(self):
        self.assertEqual(main_lane.result_exit_code({"status": "passed"}), 0)
        self.assertEqual(main_lane.result_exit_code({"status": "known_failures"}), 0)
        self.assertEqual(main_lane.result_exit_code({"status": "build_failed"}), 1)
        self.assertEqual(
            main_lane.result_exit_code(
                {"status": "deploy_failed", "failure_attribution": {"phase": "preflight"}}
            ),
            2,
        )
        self.assertEqual(
            main_lane.result_exit_code(
                {"status": "aborted", "failure_attribution": {"reason": "suite_aborted"}}
            ),
            2,
        )
        self.assertEqual(
            main_lane.result_exit_code(
                {"status": "failed", "failure_attribution": {"phase": "suite"}}
            ),
            1,
        )


    def test_annotates_lane_identity(self):
        run_json = os.path.join(self.tmp, "20261207_000000-p1-main", "run.json")
        self._write(run_json, {"status": "passed"})
        with mock.patch.dict(os.environ, {"LANE_NAME": ""}):
            os.environ.pop("GITHUB_RUN_ID", None)
            os.environ.pop("WORKFLOW_RUN_ID", None)
            main_lane.annotate_lane(run_json, "20261207_000000-p1-main")
        with open(run_json, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        self.assertEqual(
            data["lane"],
            {"name": "main-lane", "host_run_id": "20261207_000000-p1-main"},
        )

    def test_annotates_the_workflow_run_when_the_runner_supplies_one(self):
        run_json = os.path.join(self.tmp, "20261207_000000-p1-main", "run.json")
        self._write(run_json, {"status": "passed"})
        with mock.patch.dict(
            os.environ, {"LANE_NAME": "", "GITHUB_RUN_ID": "48010256272"}
        ):
            os.environ.pop("WORKFLOW_RUN_ID", None)
            main_lane.annotate_lane(run_json, "20261207_000000-p1-main")
        with open(run_json, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        self.assertEqual(
            data["lane"],
            {
                "name": "main-lane",
                "host_run_id": "20261207_000000-p1-main",
                "workflow_run_id": "48010256272",
            },
        )

    def test_records_the_ltp_plan_for_suites_remaining(self):
        run_json = os.path.join(self.tmp, "20261207_000000-p1-main", "run.json")
        self._write(run_json, {"status": "passed"})
        main_lane.annotate_expected_suites(
            run_json, ["ltp:posix-cv-smoke", "nextest:ci-no-ufs", "ltp:fsx"]
        )
        with open(run_json, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        self.assertEqual(data["suites_expected"], ["ltp:posix-cv-smoke", "ltp:fsx"])

    def test_non_ltp_lane_does_not_claim_remaining_suites(self):
        run_json = os.path.join(self.tmp, "20261207_000000-p1-main", "run.json")
        self._write(run_json, {"status": "passed"})
        main_lane.annotate_expected_suites(run_json, ["nextest:ci-no-ufs"])
        with open(run_json, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        self.assertNotIn("suites_expected", data)


    def test_second_run_is_rejected(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        first = main_lane.acquire_lock(tmp)
        self.addCleanup(first.close)
        with self.assertRaises(main_lane.LaneError) as caught:
            main_lane.acquire_lock(tmp)
        self.assertIn(".main-lane.lock", str(caught.exception))


class ContainerScriptTest(unittest.TestCase):
    def _script(self):
        with open(os.path.join(ROOT, "lanes", "main_lane_container.sh"), encoding="utf-8") as handle:
            return handle.read()

    def test_syntax(self):
        path = os.path.join(ROOT, "lanes", "main_lane_container.sh")
        subprocess.run(["bash", "-n", path], check=True)

    def test_builds_only_core_and_fuse(self):
        self.assertIn("make build ARGS='-p core -p fuse'", self._script())

    def test_trusts_bind_mounted_checkout(self):
        self.assertIn("safe.directory /workspace", self._script())

    def test_refuses_to_leave_tracked_changes(self):
        self.assertIn("git status --porcelain -uno", self._script())

    def test_cvdeploy_uses_host_chosen_run_id(self):
        script = self._script()
        self.assertIn('"${RUN_ID:?}"', script)
        self.assertIn('--run-id "$RUN_ID"', script)
        self.assertIn('"$RUNS_DIR/$RUN_ID/suites/nextest_', script)
        self.assertIn('--run-json "$RUNS_DIR/$RUN_ID/run.json"', script)
        self.assertNotIn('mv -t "$RUNS_DIR"', script)

    def test_provides_loop_devices_and_iproute_to_ltp(self):
        script = self._script()
        self.assertIn("/dev/loop-control", script)
        self.assertIn("mknod", script)
        self.assertIn("install iproute", script)
        # yum/dnf ignore SIGTERM while a repo hangs, so the bound must kill.
        self.assertIn("timeout -k 5 30 dnf -y -q install iproute", script)
        self.assertIn("timeout -k 5 30 yum -y -q install iproute", script)

    def test_runs_nextest_and_merges_into_run_json(self):
        script = self._script()
        self.assertIn("cargo nextest run", script)
        self.assertIn("nextest_junit_to_summary.py", script)
        self.assertIn("/cvtest/tools/known_failures.py", script)
        self.assertIn("python3 /cvtest/lanes/nextest_merge.py", script)
        self.assertNotIn('"tool": "nextest"', script)

    def test_prepares_xfstests_and_its_fuse_mount_helper(self):
        script = self._script()
        self.assertIn('"$SUITE" == xfstests:*', script)
        self.assertIn("/cvtest/tools/xfstests/install-xfstests.sh", script)
        self.assertIn("/sbin/mount.fuse.curvine", script)
        self.assertIn("--mnt-path", script)
        # mount(8) waits for the helper, so execing the FUSE daemon would hang
        # the first test; the helper backgrounds it and polls /proc/mounts.
        self.assertNotIn("exec /workspace/build/dist/lib/curvine-fuse", script)
        self.assertIn('"$log" 2>&1 &', script)
        self.assertIn("/proc/mounts", script)
        # xfstests remounts TEST_DIR that deploy already mounted; a second
        # daemon would stack filesystems.
        self.assertIn('mnt="$2"', script)
        self.assertIn("exit 0", script)
        # A mount whose daemon died still shows in /proc/mounts; clear it, and
        # retry a daemon that exits during the post-deploy readiness window.
        self.assertIn('stat "$2"', script)
        self.assertIn('umount -l "$2"', script)
        self.assertIn("attempt", script)
        # TEST_DIR/SCRATCH_MNT are subdirectories of the deploy mount. xfstests
        # needs each to be a mount point, but a second daemon there would
        # re-alias the trees, so the helper binds the directory onto itself.
        self.assertIn('findmnt -rn -o FSTYPE -T "$2"', script)
        self.assertIn('mount --bind "$2" "$2"', script)

    def test_runs_perf_and_merges_the_fragment(self):
        script = self._script()
        self.assertIn("RUN_PERF", script)
        self.assertIn("perf-benchmark", script)
        self.assertIn("/cvtest/lanes/profile_runner.py", script)
        self.assertIn("/cvtest/lanes/perf_merge.py", script)
        self.assertIn("--perf-dir", script)
        self.assertIn("KEEP_CLUSTER", script)
        self.assertIn("perf_rc", script)
        self.assertNotIn("lane_rc=$perf_rc", script)

    def test_perf_runner_gets_the_manifest_script(self):
        # The profile id and its script differ (perf-benchmark -> perf.sh);
        # without --script the runner looks for perf-benchmark.sh and exits 2.
        self.assertIn("--script /cvtest/lanes/profiles/perf.sh", self._script())


if __name__ == "__main__":
    unittest.main()
