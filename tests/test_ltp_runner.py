import importlib.util
import os
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ltp = load("ltp_runner", os.path.join(ROOT, "lanes", "profiles", "ltp_runner.py"))


class ParseTest(unittest.TestCase):
    def parse(self, text, return_code=0):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "run.log"
            log.write_text(text, encoding="utf-8")
            return ltp._parse_log(log, return_code)

    def test_tconf_is_skipped_and_tbrok_is_failed(self):
        cases = self.parse(
            "startup='now'\n"
            "tag=a stime=1 stat=0 core=no\n"
            "tag=b stime=1 stat=32 core=no\n"
            "tag=c stime=1 stat=2 core=no\n"
            "tag=d stime=1 stat=4 core=no\n"
        )
        self.assertEqual(cases["a"][0], "PASSED")
        self.assertEqual(cases["b"][0], "SKIPPED")
        self.assertEqual(cases["c"][0], "FAILED")
        self.assertEqual(cases["d"][0], "FAILED")

    def test_last_run_wins(self):
        cases = self.parse(
            "startup='old'\ntag=a stime=1 stat=1 core=no\n"
            "startup='new'\ntag=a stime=2 stat=0 core=no\n"
        )
        self.assertEqual(cases["a"][0], "PASSED")

    def test_empty_log_falls_back_to_return_code(self):
        self.assertEqual(self.parse("", 0)["suite"][0], "PASSED")
        self.assertEqual(self.parse("", 1)["suite"][0], "FAILED")


class CuratedSuiteTest(unittest.TestCase):
    """LTP dropped runtest/fsx and runtest/io after 20230929; the repo restores both."""

    def entries(self, name):
        path = Path(ROOT) / "suites" / "ltp" / "runtest" / name
        lines = []
        for raw in path.read_text(encoding="utf-8").splitlines():
            stripped = raw.strip()
            if not stripped or stripped.startswith("#"):
                continue
            tag, _, command = stripped.partition(" ")
            lines.append((tag, command.strip()))
        return lines

    def test_io_restores_the_legacy_two_case_definition(self):
        self.assertEqual([tag for tag, _ in self.entries("io")], ["aio01", "aio02"])

    def test_fsx_uses_the_aiodio_case_the_image_still_ships(self):
        self.assertEqual(
            self.entries("fsx"),
            [("fsx01", "fsx-linux -l 500000 -r 4096 -t 4096 -w 4096 -N 10000")],
        )


class StatusTest(unittest.TestCase):
    def test_skip_only_suite_passes_on_nonzero_exit(self):
        self.assertEqual(ltp._suite_status(0, 5, 1), "passed")

    def test_real_failure_fails(self):
        self.assertEqual(ltp._suite_status(1, 5, 1), "failed")

    def test_nonzero_without_skips_fails(self):
        self.assertEqual(ltp._suite_status(0, 0, 1), "failed")


class MissingSuiteTest(unittest.TestCase):
    def test_missing_definition_is_an_attributed_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = SimpleNamespace(cvtest=tmp, ltp=tmp, mount=tmp)
            suite, failures = ltp.run_suite("fs-jfs", args, Path(tmp))
        self.assertEqual(suite["status"], "failed")
        self.assertEqual(failures[0]["error"], "missing suite definition")
        self.assertEqual(failures[0]["group"], "g-ltp-missing-suite-definition")


if __name__ == "__main__":
    unittest.main()
