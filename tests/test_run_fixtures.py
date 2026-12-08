import importlib.util
import json
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIXTURES = os.path.join(ROOT, "tests", "fixtures")


def _load(module, relpath):
    spec = importlib.util.spec_from_file_location(module, os.path.join(ROOT, relpath))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


render = _load("render_run_summary", os.path.join("tools", "render_run_summary.py"))
lane_common = _load("lane_common", os.path.join("lanes", "lane_common.py"))

try:
    import jsonschema
except ImportError:  # CI installs it; the local stdlib-only run skips validation.
    jsonschema = None


def fixture(name):
    with open(os.path.join(FIXTURES, name), "r", encoding="utf-8") as handle:
        return json.load(handle)


class FixtureSchemaTest(unittest.TestCase):
    @unittest.skipUnless(jsonschema, "jsonschema is not installed")
    def test_legacy_v2_run_is_still_valid(self):
        with open(os.path.join(ROOT, "schemas", "run.schema.json"), encoding="utf-8") as handle:
            schema = json.load(handle)
        jsonschema.validate(fixture("run-legacy-v2.json"), schema)

    @unittest.skipUnless(jsonschema, "jsonschema is not installed")
    def test_v3_run_is_valid(self):
        with open(os.path.join(ROOT, "schemas", "run.schema.json"), encoding="utf-8") as handle:
            schema = json.load(handle)
        jsonschema.validate(fixture("run-v3-known-failures.json"), schema)


class FixtureVerdictTest(unittest.TestCase):
    def test_legacy_failed_run_is_red(self):
        data = fixture("run-legacy-v2.json")
        self.assertEqual(data["status"], "failed")
        self.assertEqual(lane_common.result_exit_code(data), 1)

    def test_v3_known_failures_is_green(self):
        data = fixture("run-v3-known-failures.json")
        self.assertEqual(lane_common.result_exit_code(data), 0)


class FixtureRenderTest(unittest.TestCase):
    def test_legacy_run_renders_provenance(self):
        data = fixture("run-legacy-v2.json")
        text = render.render(data)
        self.assertIn(data["build"]["package_version"], text)
        self.assertIn(data["build"]["commit"], text)
        self.assertIn("| nextest |", text)

    def test_v3_run_renders_lane_and_known_verdict(self):
        data = fixture("run-v3-known-failures.json")
        text = render.render(data)
        self.assertIn("## CV container lane: PASSED (known failures)", text)
        self.assertIn(data["lane"]["host_run_id"], text)


if __name__ == "__main__":
    unittest.main()
