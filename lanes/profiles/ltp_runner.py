#!/usr/bin/env python3
"""Run the manifest LTP suites and write the ltp profile fragment.

Each suite runs through cvtest, but the profile decides pass/skip/fail from the
runltp log so TCONF entries are reported as skipped instead of failed.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

STAT_RE = re.compile(r"tag=([^\s]+).*?stat=(\d+)")
PASS_STAT = 0
# LTP exit codes: 1 TFAIL, 2 TBROK, 4 TWARN, 32 TCONF. Only TCONF is a skip;
# runltp writes the test's own exit code into stat, so 2 and 4 stay failures.
SKIP_STATS = {32}


def _write(path, data):
    tmp = str(path) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
        handle.write("\n")
    os.replace(tmp, path)


def _manifest_suites(manifest_path):
    with open(manifest_path, "r", encoding="utf-8") as handle:
        manifest = json.load(handle)
    for profile in manifest.get("profiles") or []:
        if profile.get("id") == "ltp":
            return list(profile.get("suites") or [])
    raise SystemExit("manifest has no ltp profile")


def _suite_available(name, cvtest_root, ltp_root):
    curated = Path(cvtest_root) / "suites" / "ltp" / "runtest" / name
    installed = Path(ltp_root) / "runtest" / name
    return curated.is_file() or installed.is_file()


def _parse_log(log_path, return_code):
    cases = {}
    if log_path.is_file():
        lines = log_path.read_text(errors="ignore").splitlines()
        start = 0
        for index in range(len(lines) - 1, -1, -1):
            if lines[index].strip().startswith("startup="):
                start = index + 1
                break
        for line in lines[start:]:
            match = STAT_RE.search(line)
            if not match:
                continue
            name, stat = match.group(1), int(match.group(2))
            if stat == PASS_STAT:
                status = "PASSED"
            elif stat in SKIP_STATS:
                status = "SKIPPED"
            else:
                status = "FAILED"
            cases[name] = (status, line.strip())
    if not cases:
        status = "PASSED" if return_code == 0 else "FAILED"
        cases["suite"] = (status, "no test cases in log")
    return cases


def _suite_status(failed, skipped, return_code):
    # runltp exits non-zero when TCONF cases are present, so a skip-only suite
    # is still a pass; an infrastructure failure leaves no parsed cases.
    return "passed" if failed == 0 and (return_code == 0 or skipped > 0) else "failed"


def run_suite(name, args, out_dir):
    curated = _suite_available(name, args.cvtest, args.ltp)
    if not curated:
        return {
            "tool": "ltp",
            "suite": "ltp:%s" % name,
            "status": "failed",
            "counts": {"total": 0, "passed": 0, "failed": 0, "skipped": 0},
            "duration_ms": 0,
            "json_path": None,
            "log_path": None,
        }, [{
            "case": name,
            "suite": "ltp:%s" % name,
            "status": "FAIL",
            "error": "missing suite definition",
            "group": "g-ltp-missing-suite-definition",
        }]

    json_path = out_dir / ("ltp-%s.json" % name)
    log_path = out_dir / ("ltp-%s.log" % name)
    cmd = [
        sys.executable, str(Path(args.cvtest) / "cvtest"), "run",
        "--suite", "ltp:%s" % name,
        "--mount", args.mount,
        "--ltp", args.ltp,
        "--json", str(json_path),
        "--log", str(log_path),
    ]
    started = time.monotonic()
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    duration_ms = int((time.monotonic() - started) * 1000)
    sys.stdout.write(proc.stdout or "")
    sys.stdout.flush()

    cases = _parse_log(log_path, proc.returncode)
    passed = sum(1 for status, _ in cases.values() if status == "PASSED")
    skipped = sum(1 for status, _ in cases.values() if status == "SKIPPED")
    failed = sum(1 for status, _ in cases.values() if status == "FAILED")
    # runltp exits non-zero when TCONF cases are present, so a skip-only suite
    # is still a pass; an infrastructure failure leaves no parsed cases.
    status = _suite_status(failed, skipped, proc.returncode)
    suite = {
        "tool": "ltp",
        "suite": "ltp:%s" % name,
        "status": status,
        "counts": {
            "total": passed + failed + skipped,
            "passed": passed,
            "failed": failed,
            "skipped": skipped,
        },
        "duration_ms": duration_ms,
        "json_path": str(json_path),
        "log_path": str(log_path),
    }
    failures = []
    for case, (case_status, detail) in sorted(cases.items()):
        if case_status != "FAILED":
            continue
        failures.append({
            "case": case,
            "suite": "ltp:%s" % name,
            "status": "FAIL",
            "error": detail[:500],
            "group": "",
        })
    return suite, failures


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mount", required=True)
    parser.add_argument("--ltp", default="/opt/ltp")
    parser.add_argument("--cvtest", default=os.environ.get("CVTEST_ROOT", "/cvtest"))
    parser.add_argument("--manifest", default=None)
    parser.add_argument("--out", required=True)
    parser.add_argument("--suites", default=None,
                        help="comma-separated profile suite names; defaults to the manifest")
    args = parser.parse_args(argv)

    if args.suites:
        suites = [item.strip() for item in args.suites.split(",") if item.strip()]
    else:
        manifest = args.manifest or os.path.join(args.cvtest, "manifests", "full-chain-profiles.json")
        suites = [item.split(":", 1)[-1] for item in _manifest_suites(manifest)]

    out_dir = Path(args.out).parent
    out_dir.mkdir(parents=True, exist_ok=True)
    fragment = {
        "profile": "ltp",
        "suites": [],
        "cases": [],
        "groups": [],
        "cleanup": "not_recorded",
    }
    exit_code = 0
    for suite_name in suites:
        suite, failures = run_suite(suite_name, args, out_dir)
        fragment["suites"].append(suite)
        fragment["cases"].extend(failures)
        if suite["status"] == "failed":
            exit_code = 1

    if not shutil.which("runltp") and not Path(args.ltp, "runltp").is_file():
        fragment["preflight"] = "failed"
        exit_code = 1

    _write(args.out, fragment)
    print("[ltp] wrote %s (%d suites, %d failed cases)"
          % (args.out, len(fragment["suites"]), len(fragment["cases"])))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
