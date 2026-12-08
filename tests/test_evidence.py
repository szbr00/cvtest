import importlib.util
import os
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location(
    "evidence", os.path.join(ROOT, "cvdeploy", "evidence.py")
)
evidence = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(evidence)


class SafeTextTest(unittest.TestCase):
    def test_operators_become_spaces(self):
        self.assertEqual(evidence.safe_text("errno=5 during open"), "errno 5 during open")

    def test_paths_urls_addresses_and_hashes_are_dropped(self):
        for raw in (
            "open /workspace/target/x failed",
            "see https://example.invalid/run",
            "peer 10.0.0.7 reset",
            "sha256:abcd",
            "commit deadbeef1",
        ):
            self.assertEqual(evidence.safe_text(raw), "", raw)

    def test_long_text_is_truncated_at_a_word(self):
        text = evidence.safe_text("alpha beta " * 20, 40)
        self.assertLessEqual(len(text), 40)
        self.assertFalse(text.endswith(" "))

    def test_empty_input_is_empty(self):
        self.assertEqual(evidence.safe_text(None), "")
        self.assertEqual(evidence.safe_text("   "), "")


class LtpParseTest(unittest.TestCase):
    def parse(self, text, return_code=0):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "run.log")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text)
            return evidence.parse_ltp_cases(path, return_code, "suite")

    def test_stat_codes(self):
        cases = self.parse(
            "startup='now'\n"
            "tag=a stat=0 core=no\n"
            "tag=b stat=32 core=no\n"
            "tag=c stat=2 core=no\n"
        )
        self.assertEqual(cases["a"][0], "PASSED")
        self.assertEqual(cases["b"][0], "SKIPPED")
        self.assertEqual(cases["c"][0], "FAILED")

    def test_last_startup_block_wins(self):
        cases = self.parse(
            "startup='old'\ntag=a stat=1 core=no\n"
            "startup='new'\ntag=a stat=0 core=no\n"
        )
        self.assertEqual(cases["a"][0], "PASSED")

    def test_empty_log_uses_return_code(self):
        self.assertEqual(self.parse("", 0)["suite"][0], "PASSED")
        self.assertEqual(self.parse("", 1)["suite"][0], "FAILED")


class ExclusionsTest(unittest.TestCase):
    def test_repo_exclusions_are_tag_sets(self):
        tags = evidence.ltp_exclusions(ROOT)
        self.assertIn("gf01", tags)
        self.assertNotIn("#", "".join(tags))


if __name__ == "__main__":
    unittest.main()
