#!/usr/bin/env python3
"""Local nightly: build a plan, run the lane, render a sanitized report.

This is the deterministic half of the phase-2 nightly. A systemd user timer (or
any scheduler) invokes it; the agent layer stays out of the execution path. It
never publishes: the report is written next to the evidence for review.

Environment (also accepted as flags):
    REPO_DIR       curvine checkout to build and test (required, must be clean)
    IMAGE          tests image pinned by digest (required)
    SUITES         comma-separated suite ids (empty = the legacy LTP eight)
    RUN_NEXTEST   0/1, default 1
    RUN_PERF      0/1, default 1
    CONCURRENCY    container concurrency, default 1
    RUNS_ROOT      parent dir for the night, default /data/cvtest-nightly-runs

Usage:
    REPO_DIR=/data/curvine-dev IMAGE=<digest> \
    python3 tools/nightly/run.py [--runs <night-dir>] [--no-nextest]
"""

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from lanes import nightly_plan
from orchestrator import modules as registry_mod
from orchestrator import plan as lane_plan


class NightlyError(Exception):
    pass


def git(repo, *args):
    try:
        proc = subprocess.run(["git", "-C", repo] + list(args),
                              capture_output=True, text=True)
    except OSError as exc:
        raise NightlyError("cannot run git: %s" % exc)
    if proc.returncode != 0:
        raise NightlyError("git %s failed: %s"
                           % (" ".join(args), (proc.stderr or proc.stdout).strip()))
    return proc.stdout.strip()


def repo_head(repo):
    if not os.path.isdir(repo):
        raise NightlyError("REPO_DIR does not exist: %s" % repo)
    return git(repo, "rev-parse", "HEAD")


def require_clean(repo):
    dirty = git(repo, "status", "--porcelain", "-uno")
    if dirty:
        raise NightlyError("REPO_DIR has uncommitted changes; the nightly needs "
                           "a clean checkout:\n%s" % dirty)


def plan_env(repo, image, suites, nextest, perf, concurrency):
    return {
        "COMMIT": repo_head(repo),
        "IMAGE": image,
        "SUITES": suites,
        "RUN_NEXTEST": "1" if nextest else "0",
        "RUN_PERF": "1" if perf else "0",
        "CONCURRENCY": str(concurrency),
    }


def lane_command(plan_path, runs):
    return [str(ROOT / "cvtest"), "lane", "run",
            "--plan", str(plan_path), "--runs", str(runs)]


def run_report(runs):
    """Aggregate job evidence and render the public draft; never publish."""
    jobs = runs / "jobs"
    aggregate = runs / "aggregate.json"
    report = runs / "public-report.md"
    meta = runs / "public-report.json"
    for cmd in (
        [sys.executable, str(ROOT / "tools" / "aggregate_runs.py"),
         str(jobs), "--out", str(aggregate)],
        [sys.executable, str(ROOT / "tools" / "render_public_report.py"),
         "--aggregate", str(aggregate), "--out", str(report), "--meta", str(meta)],
        [sys.executable, str(ROOT / "tools" / "render_public_report.py"),
         "--validate", str(report)],
    ):
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            raise NightlyError("%s failed: %s"
                               % (Path(cmd[1]).name,
                                  (proc.stderr or proc.stdout).strip()))
    return report, meta


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", default=os.environ.get("REPO_DIR", ""))
    parser.add_argument("--image", default=os.environ.get("IMAGE", ""))
    parser.add_argument("--suites", default=os.environ.get("SUITES", ""))
    parser.add_argument("--runs", default="")
    parser.add_argument("--concurrency",
                        default=os.environ.get("CONCURRENCY", "1"))
    parser.add_argument("--no-nextest", action="store_true")
    parser.add_argument("--no-perf", action="store_true")
    args = parser.parse_args(argv)

    repo = os.path.abspath(args.repo or ".")
    try:
        if not args.repo:
            raise NightlyError("REPO_DIR is required")
        if not args.image:
            raise NightlyError("IMAGE is required")
        require_clean(repo)
        env = plan_env(repo, args.image, args.suites,
                       not args.no_nextest and nightly_plan.enabled(os.environ, "RUN_NEXTEST"),
                       not args.no_perf and nightly_plan.enabled(os.environ, "RUN_PERF"),
                       args.concurrency)
        registry = registry_mod.load_registry(ROOT)
        data = nightly_plan.build(env, registry)
    except (NightlyError, nightly_plan.PlanError,
            registry_mod.ContractError) as exc:
        print("nightly: %s" % exc, file=sys.stderr)
        return 2

    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    root = Path(args.runs) if args.runs else Path(
        os.environ.get("RUNS_ROOT", "/data/cvtest-nightly-runs")) / stamp
    root.mkdir(parents=True, exist_ok=True)
    plan_path = root / "plan.json"
    plan_path.write_text(lane_plan.dumps(data))
    digest = lane_plan.digest(data)
    print("[nightly] %s commit=%s jobs=%d digest=%s"
          % (root, data["revision"]["commit"], len(data["jobs"]), digest),
          file=sys.stderr)

    lane = subprocess.run(lane_command(plan_path, root), cwd=str(ROOT),
                          env={**os.environ, "REPO_DIR": repo})
    summary = {"runs": str(root), "commit": data["revision"]["commit"],
               "plan_digest": digest, "lane_rc": lane.returncode}
    report_rc = 0
    if (root / "jobs").is_dir():
        try:
            report, meta = run_report(root)
            summary.update({"report": str(report), "meta": str(meta)})
        except NightlyError as exc:
            print("nightly: report: %s" % exc, file=sys.stderr)
            report_rc = 2
    summary["report_rc"] = report_rc
    (root / "nightly.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n")
    return lane.returncode or report_rc


if __name__ == "__main__":
    sys.exit(main())
