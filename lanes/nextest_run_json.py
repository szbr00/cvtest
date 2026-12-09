#!/usr/bin/env python3
"""Seed run.json v3 for the nextest module.

nextest needs no cluster, so cvdeploy never writes run.json for it. The lane
still aggregates run.json files, and nextest_merge.py updates the same v3
shape, so this seeds the empty shell (suite list, cleanup, host) first.
"""

import argparse
import json
import os
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from cvdeploy.result import now_iso  # noqa: E402
from cvdeploy.runner import host_info  # noqa: E402


def build(run_id, commit, image, version, started=None):
    started = started or now_iso()
    return {
        "schema_version": 3,
        "run_id": run_id,
        "started_at": started,
        "finished_at": started,
        "status": "passed",
        "host": host_info(os.path.join(REPO_ROOT, "cvtest")),
        "build": {
            "commit": commit,
            "image": image,
            "image_kind": "local" if image.startswith("sha256:") else "digest",
            "toolchain": "prebuilt",
            "package_version": version,
        },
        "deploy": [],
        "suites": [],
        "failure_attribution": None,
        "cleanup": {
            "processes_left": 0,
            "mounts_left": 0,
            "state_removed": False,
            "verified_at": started,
        },
        "artifacts": [],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    env = os.environ
    for name in ("RUN_ID", "EXPECTED_COMMIT", "EXPECTED_VERSION"):
        if not env.get(name):
            print("nextest_run_json: %s is required" % name, file=sys.stderr)
            return 2
    data = build(env["RUN_ID"], env["EXPECTED_COMMIT"],
                 env.get("IMAGE", ""), env["EXPECTED_VERSION"])
    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
        handle.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
