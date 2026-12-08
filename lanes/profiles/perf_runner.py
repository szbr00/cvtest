#!/usr/bin/env python3
"""Run the metadata and FIO benchmark suites and write the perf fragment.

The historical full-chain performance tables are reproduced from two sources:
curvine-cli bench --json for metadata and build/tests/fio-bench.py --json for
FIO. The gate stays report-only; status labels only mark rows for humans.
"""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

FAIL_VALUE_DELTA = -20.0
DEGRADED_VALUE_DELTA = -10.0
FAIL_P99_DELTA = 50.0
DEGRADED_P99_DELTA = 15.0


def _write(path, data):
    tmp = str(path) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
        handle.write("\n")
    os.replace(tmp, path)


def _read_json(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def _delta(value, base):
    if not isinstance(value, (int, float)) or not isinstance(base, (int, float)) or not base:
        return None
    return (float(value) / float(base) - 1.0) * 100.0


def _rate(value, base, fail_delta, degraded_delta):
    delta = _delta(value, base)
    if delta is None:
        return "unknown"
    if fail_delta is not None and delta <= fail_delta:
        return "fail"
    if degraded_delta is not None and delta <= degraded_delta:
        return "degraded"
    return "pass"


def _row_status(value, p99, base):
    if not base:
        return "unknown"
    value_status = _rate(value, base.get("value") or base.get("speed_gib_s"),
                         FAIL_VALUE_DELTA, DEGRADED_VALUE_DELTA)
    p99_delta = _delta(p99, base.get("p99_ms"))
    if p99_delta is None:
        return value_status
    if p99_delta >= FAIL_P99_DELTA:
        return "fail"
    if p99_delta >= DEGRADED_P99_DELTA and value_status == "pass":
        return "degraded"
    return value_status


def _metadata_rows(payload, baseline):
    base = {item.get("item"): item for item in baseline.get("metadata") or [] if isinstance(item, dict)}
    rows = []
    for result in payload.get("results") or []:
        if not isinstance(result, dict):
            continue
        item = result.get("item")
        rows.append({
            "item": item,
            "value": result.get("value"),
            "value_unit": result.get("value_unit"),
            "avg_cost": result.get("cost"),
            "cost_unit": result.get("cost_unit"),
            "p50_ms": result.get("latency_p50_ms"),
            "p95_ms": result.get("latency_p95_ms"),
            "p99_ms": result.get("latency_p99_ms"),
            "max_ms": result.get("latency_max_ms"),
            "samples": result.get("latency_samples"),
            "errors": result.get("errors"),
            "status": _row_status(result.get("value"), result.get("latency_p99_ms"), base.get(item)),
        })
    return rows


def _block_label(size):
    size = int(size)
    if size % (1024 ** 2) == 0:
        return "%dMB" % (size // (1024 ** 2))
    if size % 1024 == 0:
        return "%dKB" % (size // 1024)
    return "%dB" % size


def _fio_rows(payload, baseline):
    base = {item.get("item"): item for item in baseline.get("fio") or [] if isinstance(item, dict)}
    rows = []
    for result in payload.get("tests") or []:
        if not isinstance(result, dict):
            continue
        name = "%s %s" % (result.get("item"), _block_label(result.get("block_size") or 0))
        rows.append({
            "item": name,
            "speed_gib_s": result.get("speed_gib_s"),
            "iops": result.get("iops"),
            "avg_cost_ms": result.get("avg_cost_ms"),
            "p50_ms": result.get("p50_ms"),
            "p95_ms": result.get("p95_ms"),
            "p99_ms": result.get("p99_ms"),
            "max_ms": result.get("max_ms"),
            "samples": result.get("samples"),
            "errors": result.get("errors"),
            "status": _row_status(result.get("speed_gib_s"), result.get("p99_ms"), base.get(name)),
        })
    return rows


def _run(cmd, log_path):
    with open(log_path, "w", encoding="utf-8") as log:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        log.write(proc.stdout or "")
    print("[perf] %s -> rc=%d" % (cmd[0], proc.returncode))
    return proc.returncode, proc.stdout or ""


def _overall(rows):
    statuses = {row.get("status") for row in rows}
    if "fail" in statuses:
        return "failed"
    if "degraded" in statuses:
        return "degraded"
    return "passed"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=os.environ.get("REPO_ROOT", "/workspace"))
    parser.add_argument("--mount", required=True)
    parser.add_argument("--baseline", default=None)
    parser.add_argument("--out", required=True)
    parser.add_argument("--small-file-count", type=int, default=200000)
    parser.add_argument("--threads", type=int, default=16)
    args = parser.parse_args(argv)

    out_dir = Path(args.out).parent
    out_dir.mkdir(parents=True, exist_ok=True)
    repo = Path(args.repo)
    cli = repo / "build" / "dist" / "bin" / "curvine-cli"
    fio_script = repo / "build" / "dist" / "tests" / "fio-bench.py"
    baseline = _read_json(args.baseline) if args.baseline else {}

    meta_cmd = [
        str(cli), "bench",
        "--path", "file://%s/bench-meta" % args.mount,
        "--workload", "metadata",
        "--small-file-count", str(args.small_file_count),
        "--threads", str(args.threads),
        "--json",
    ]
    meta_rc, meta_out = _run(meta_cmd, out_dir / "perf-metadata.log")
    meta_payload = None
    if meta_rc == 0:
        try:
            meta_payload = json.loads(meta_out)
        except ValueError:
            meta_payload = None
    if meta_payload is not None:
        (out_dir / "perf-metadata.json").write_text(json.dumps(meta_payload, indent=2) + "\n")

    fio_cmd = [
        sys.executable, str(fio_script),
        "--directory", "%s/fio-bench" % args.mount,
        "--bs-list", "64K,256K,1M",
        "--threads", str(args.threads),
        "--json",
    ]
    fio_rc, fio_out = _run(fio_cmd, out_dir / "perf-fio.log")
    fio_payload = None
    if fio_rc == 0:
        try:
            fio_payload = json.loads(fio_out)
        except ValueError:
            fio_payload = None
    if fio_payload is not None:
        (out_dir / "perf-fio.json").write_text(json.dumps(fio_payload, indent=2) + "\n")

    metadata = _metadata_rows(meta_payload, baseline) if meta_payload else []
    fio = _fio_rows(fio_payload, baseline) if fio_payload else []
    status = _overall(metadata + fio)
    if meta_payload is None or fio_payload is None:
        status = "failed"

    fragment = {
        "profile": "perf-benchmark",
        "suites": [],
        "cases": [],
        "groups": [],
        "cleanup": "not_recorded",
        "performance": {
            "status": status,
            "gate_mode": "report_only",
            "metadata": metadata,
            "fio": fio,
        },
    }
    _write(args.out, fragment)
    print("[perf] status=%s, metadata=%d rows, fio=%d rows"
          % (status, len(metadata), len(fio)))
    return 0 if status == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
