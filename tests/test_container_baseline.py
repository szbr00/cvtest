"""The frozen container performance baseline and its provenance.

The baseline is graded against every container-lane perf row, so the file must
stay environment-scoped, cover every table item, and keep the per-run values
that produced each median once the nightly run directories are pruned.
"""

import importlib.util
import json
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASELINE = os.path.join(ROOT, "config", "container-perf-baseline.json")

SPEC = importlib.util.spec_from_file_location(
    "render_public_report", os.path.join(ROOT, "tools", "render_public_report.py")
)
rpr = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(rpr)

METADATA_ITEMS = ["Create file", "Stat file", "Open file", "Rename file", "Delete file"]
FIO_ITEMS = [
    "%s %s %s" % (order, operation, size)
    for size in ("64KB", "256KB", "1MB")
    for order, operation in (("Sequential", "write"), ("Sequential", "read"),
                             ("Random", "write"), ("Random", "read"))
]


def load():
    with open(BASELINE, encoding="utf-8") as handle:
        return json.load(handle)


class ContainerBaselineTest(unittest.TestCase):
    def test_the_renderer_defaults_to_the_container_baseline(self):
        self.assertEqual(rpr.BASELINE_PATH, BASELINE)
        self.assertEqual(rpr.load_baseline().get("environment"), "cloud-container")

    def test_the_environment_is_recorded_for_traceability(self):
        data = load()
        self.assertEqual(data["schema_version"], 2)
        self.assertEqual(data["gate_mode"], "report_only")
        self.assertRegex(data["collected_at"], r"^\d{4}-\d{2}-\d{2}$")
        host = data["host"]
        self.assertEqual(host["kernel"], "6.8.0-88-generic")
        self.assertEqual(host["cpus"], 16)
        self.assertTrue(host["disks"])
        self.assertTrue(host["docker_data_root"])
        container = data["container"]
        self.assertRegex(container["harness_image"], r"^sha256:[0-9a-f]{64}$")
        workload = data["workload"]
        self.assertEqual(workload["threads"], 16)
        self.assertEqual(workload["mount"], "fuse")
        self.assertEqual(workload["fs_type"], "curvine")

    def test_every_run_behind_the_medians_is_listed(self):
        data = load()
        run_ids = [run["run_id"] for run in data["runs"]]
        self.assertGreaterEqual(len(run_ids), 3)
        for run in data["runs"]:
            self.assertRegex(run["commit"], r"^[0-9a-f]{40}$")
            self.assertRegex(run["image"], r"^sha256:[0-9a-f]{64}$")
        for table in ("metadata", "fio"):
            for row in data[table]:
                self.assertEqual(sorted(row["observed"]), sorted(run_ids), row["item"])

    def test_both_tables_keep_the_canonical_items(self):
        data = load()
        self.assertEqual([row["item"] for row in data["metadata"]], METADATA_ITEMS)
        self.assertEqual([row["item"] for row in data["fio"]], FIO_ITEMS)

    def test_baselined_rows_get_a_verdict(self):
        data = load()
        for table, key in (("metadata", "value"), ("fio", "speed_gib_s")):
            for row in data[table]:
                base = {"value": row[key], "p99_ms": row["p99_ms"]} \
                    if table == "metadata" else \
                    {"speed_gib_s": row[key], "p99_ms": row["p99_ms"]}
                self.assertEqual(rpr._perf_status(row[key], row["p99_ms"], base),
                                 "pass", row["item"])


if __name__ == "__main__":
    unittest.main()
