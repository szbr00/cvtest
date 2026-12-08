#!/usr/bin/env bash
# Container half of the main lane: build build/dist, validate its provenance,
# then deploy and run one suite through cvdeploy.
set -Eeuo pipefail

: "${MANIFEST:?}" "${RUNS_DIR:?}" "${SUITE:?}" "${EXPECTED_COMMIT:?}" "${EXPECTED_VERSION:?}"

cd /workspace
git config --global --add safe.directory /workspace

work="$RUNS_DIR/work"
build_version="/workspace/build/dist/build-version"
mkdir -p "$work"
started=$(date -u +%Y-%m-%dT%H:%M:%SZ)

record_failure() {
  local reason=$1
  local message=$2
  local code=$3
  local args=(
    --manifest "$MANIFEST"
    --run-dir "$RUNS_DIR/build-failure"
    --reason "$reason"
    --message "$message"
    --build-exit-code "$code"
    --started-at "$started"
    --finished-at "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    --cvtest-bin /cvtest/cvtest
  )
  if [[ -f "$work/build.log" ]]; then
    args+=(--build-log "$work/build.log")
  fi
  if [[ -f "$build_version" ]]; then
    args+=(--build-version "$build_version")
  fi
  PYTHONPATH=/cvtest python3 -m cvdeploy record-build-failure "${args[@]}" || true
}

if [[ -n "${BUILD_VERSION:-}" ]]; then
  record_failure build_failed "BUILD_VERSION must be unset; the git identity must drive package_version" 1
  exit 1
fi

# Build only what deploy and the FUSE suite need. Full `make build` runs
# `npm install` in curvine-web/webui, rewriting package-lock.json and leaving
# the checkout dirty for the next run.
set +e
make build ARGS='-p core -p fuse' 2>&1 | tee "$work/build.log"
build_rc=${PIPESTATUS[0]}
set -e
if [[ "$build_rc" -ne 0 ]]; then
  record_failure build_failed "make build exited $build_rc" "$build_rc"
  exit 1
fi

if [[ -n "$(git status --porcelain -uno)" ]]; then
  record_failure build_failed "make build modified tracked files" 0
  exit 1
fi

if [[ ! -f "$build_version" ]]; then
  record_failure build_dir_missing "missing $build_version after make build" 0
  exit 1
fi

package_version=$(sed -n 's/^package_version=//p' "$build_version" | head -n 1)
commit=$(sed -n 's/^commit=//p' "$build_version" | head -n 1)
if [[ "$package_version" != "$EXPECTED_VERSION" ]]; then
  record_failure build_version_unreadable \
    "package_version ${package_version:-<empty>} != expected $EXPECTED_VERSION" 0
  exit 1
fi
if [[ ! "$commit" =~ ^[0-9a-f]{7,40}$ ]]; then
  record_failure build_version_unreadable "build-version commit is invalid: ${commit:-<empty>}" 0
  exit 1
fi
case "$EXPECTED_COMMIT" in
  "$commit"*) ;;
  *)
    record_failure build_version_unreadable \
      "build-version commit $commit is not a prefix of $EXPECTED_COMMIT" 0
    exit 1
    ;;
esac

python3 - "$MANIFEST" <<'PY'
import json
import subprocess
import sys

path = sys.argv[1]
toolchain = subprocess.run(
    ["rustc", "-Vv"], stdout=subprocess.PIPE, text=True, check=False
).stdout.splitlines()
with open(path, "r", encoding="utf-8") as handle:
    manifest = json.load(handle)
manifest["build"]["toolchain"] = toolchain[0].strip() if toolchain else "unknown"
with open(path, "w", encoding="utf-8") as handle:
    json.dump(manifest, handle, indent=2)
    handle.write("\n")
PY

set +e
if [[ "${KEEP_CLUSTER:-0}" == "1" ]]; then
  PYTHONPATH=/cvtest python3 -m cvdeploy run \
    --manifest "$MANIFEST" \
    --suite "$SUITE" \
    --cvtest-bin /cvtest/cvtest \
    --runs-dir "$RUNS_DIR" \
    --keep-cluster
else
  PYTHONPATH=/cvtest python3 -m cvdeploy run \
    --manifest "$MANIFEST" \
    --suite "$SUITE" \
    --cvtest-bin /cvtest/cvtest \
    --runs-dir "$RUNS_DIR"
fi
rc=$?
set -e
lane_rc="$rc"

# cvdeploy always appends its own <timestamp>-<instance> directory. The host
# wrapper already named the run root that way, so hoist the evidence one level
# to keep the success layout identical to record-build-failure's.
while IFS= read -r child; do
  find "$child" -mindepth 1 -maxdepth 1 -exec mv -t "$RUNS_DIR" {} +
  rmdir "$child"
done < <(find "$RUNS_DIR" -mindepth 1 -maxdepth 1 -type d -name '*-*' ! -name 'build-failure')

# Source-level suite. It runs after deploy/teardown so cluster resources are
# already released, and a failure here does not erase the deploy evidence.
nextest_failed=0
if [[ "${RUN_NEXTEST:-1}" == "1" ]]; then
  nextest_dir="$RUNS_DIR/suites/nextest_${NEXTEST_PROFILE}"
  mkdir -p "$nextest_dir"
  junit_src="/workspace/target/nextest/$NEXTEST_PROFILE/junit.xml"
  # A stale JUnit must not stand in for this run's result.
  rm -f "$junit_src"
  features_args=()
  if [[ -n "${NEXTEST_FEATURES:-}" ]]; then
    features_args=(--features "$NEXTEST_FEATURES")
  fi
  started_ms=$(date +%s%3N)
  set +e
  timeout --signal=INT --kill-after=60s "${NEXTEST_TIMEOUT:-7200}" \
    cargo nextest run \
      --config-file "$NEXTEST_CONFIG" \
      --workspace \
      --profile "$NEXTEST_PROFILE" \
      "${features_args[@]}" \
      --no-fail-fast \
      --final-status-level=skip \
    2>&1 | tee "$nextest_dir/run.log"
  test_rc=${PIPESTATUS[0]}
  set -e
  duration_ms=$(( $(date +%s%3N) - started_ms ))
  if [[ -f "$junit_src" ]]; then
    cp "$junit_src" "$nextest_dir/junit.xml"
    python3 /workspace/curvine-tests/regression/nextest_junit_to_summary.py \
      "$nextest_dir" --junit "$nextest_dir/junit.xml" \
      >>"$nextest_dir/convert.log" 2>&1 || true
  fi
  if [[ -f "$nextest_dir/test_summary.json" ]]; then
    python3 /cvtest/tools/known_failures.py \
      --summary "$nextest_dir/test_summary.json" \
      --baseline "$KNOWN_FAILURES" \
      --output "$nextest_dir/known_failures.json" \
      >>"$nextest_dir/classify.log" 2>&1 || true
  fi
  python3 - "$nextest_dir" "$duration_ms" "$test_rc" "$RUNS_DIR/run.json" <<'PY'
import json
import os
import sys

nextest_dir, duration_ms, test_rc, run_json = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
suite = "nextest:" + os.environ["NEXTEST_PROFILE"]
result_path = os.path.join(nextest_dir, "result.json")
summary_path = os.path.join(nextest_dir, "test_summary.json")
known_path = os.path.join(nextest_dir, "known_failures.json")

summary = {}
try:
    with open(summary_path, "r", encoding="utf-8") as handle:
        summary = json.load(handle)
except (OSError, ValueError):
    pass
failed = int(summary.get("failed_tests", 0))
known = 0
new_failures = failed
try:
    with open(known_path, "r", encoding="utf-8") as handle:
        classified = json.load(handle)
    known = int(classified.get("known", 0))
    new_failures = int(classified.get("new", failed))
except (OSError, ValueError):
    pass

status = "passed"
if test_rc != 0 or not summary or new_failures > 0:
    status = "failed"
rate = float(summary.get("success_rate", 0)) if summary else 0.0
if rate > 1:
    rate = rate / 100.0
rate = min(max(rate, 0.0), 1.0)
result = {
    "status": status,
    "counts": {
        "total": int(summary.get("total_tests", 0)),
        "passed": int(summary.get("passed_tests", 0)),
        "failed": failed,
        "skipped": int(summary.get("skipped_tests", 0)),
    },
    "success_rate": rate,
    "duration_ms": duration_ms,
    "exit_code": test_rc,
    "known_failures": known,
    "new_failures": new_failures,
}
with open(result_path + ".tmp", "w", encoding="utf-8") as handle:
    json.dump(result, handle, indent=2)
    handle.write("\n")
os.replace(result_path + ".tmp", result_path)

if not os.path.isfile(run_json):
    print("nextest: run.json is missing; leaving suite evidence on disk", file=sys.stderr)
    sys.exit(0)
with open(run_json, "r", encoding="utf-8") as handle:
    data = json.load(handle)
entry = {
    "tool": "nextest",
    "suite": suite,
    "status": status,
    "json_path": os.path.relpath(result_path, os.path.dirname(run_json)),
    "log_path": os.path.relpath(os.path.join(nextest_dir, "run.log"), os.path.dirname(run_json)),
    "counts": result["counts"],
    "success_rate": rate,
    "duration_ms": duration_ms,
}
data.setdefault("suites", []).append(entry)
artifacts = data.setdefault("artifacts", [])
for name in ("result.json", "run.log", "junit.xml", "test_summary.json", "known_failures.json"):
    path = os.path.join(nextest_dir, name)
    if not os.path.isfile(path):
        continue
    rel = os.path.relpath(path, os.path.dirname(run_json))
    if rel not in artifacts:
        artifacts.append(rel)
# Keep deploy failures as the top-level attribution; a source-test failure only
# turns a passed run red, and the suite entry carries the detail in both cases.
if status == "failed" and data.get("status") == "passed":
    data["status"] = "failed"
with open(run_json + ".tmp", "w", encoding="utf-8") as handle:
    json.dump(data, handle, indent=2)
    handle.write("\n")
os.replace(run_json + ".tmp", run_json)
print("nextest: status=%s known=%d new=%d" % (status, known, new_failures))
PY
  if ! grep -q '"status": "passed"' "$nextest_dir/result.json"; then
    nextest_failed=1
  fi
  if [[ "$lane_rc" -eq 0 && "$nextest_failed" -eq 1 ]]; then
    lane_rc=1
  fi
fi

# cvdeploy runs as root, so the host wrapper could not archive build evidence
# into the run dir. Hand the evidence tree back to the invoking user.
if [[ -n "${HOST_UID:-}" ]]; then
  chown -R "$HOST_UID:${HOST_GID:-$HOST_UID}" "$RUNS_DIR" 2>/dev/null || true
fi
exit "$lane_rc"
