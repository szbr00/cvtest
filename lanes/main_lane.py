#!/usr/bin/env python3
"""Container lane: build a pinned checkout in the test image, deploy build/dist, run one or more suites.

Runs wherever Docker is available (a CI runner or a workstation) and writes all
evidence under RUNS_DIR. GitHub Actions entry point:
.github/workflows/container-nightly.yml.
"""

import argparse
import datetime
import fcntl
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lane_common import find_run_json, result_exit_code  # noqa: E402

IMAGE_RE = re.compile(r"^(?:[^@\s]+@sha256:[0-9a-f]{64}|sha256:[0-9a-f]{64})$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
SHORT_COMMIT_RE = re.compile(r"^[0-9a-f]{7,40}$")
SANITIZE_RE = re.compile(r"[^A-Za-z0-9._-]+")
VOLUME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,254}$")
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class LaneError(Exception):
    def __init__(self, message, code=2):
        super().__init__(message)
        self.code = code


def _run(args, env=None):
    proc = subprocess.run(
        args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise LaneError("%s failed (%d): %s" % (" ".join(args[:3]), proc.returncode, detail))
    return proc.stdout


def _git(repo, *args, env=None):
    return _run(["git", "-C", repo] + list(args), env=env).strip()


def restore_loose_tag_refs(repo, base_dir=None):
    """Recreate loose tag refs so curvine-sys does not rebuild every run."""
    script = os.path.join(base_dir or BASE_DIR, "tools", "ensure-loose-tag-refs.sh")
    if not os.path.isfile(script):
        raise LaneError("tools/ensure-loose-tag-refs.sh is missing from the cvtest checkout")
    output = _run(["bash", script, repo]).strip()
    restored = output.splitlines()[-1] if output else "0"
    print("lane: restored %s loose tag refs" % restored)


def _env_bool(env, name, default):
    value = env.get(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _required(env, name):
    value = env.get(name, "").strip()
    if not value:
        raise LaneError("%s is required" % name)
    return value


def _env_int(env, name, default):
    value = env.get(name, str(default))
    try:
        return int(value)
    except ValueError:
        raise LaneError("%s must be an integer, got %r" % (name, value))


# The fast gate first, then the seven-suite LTP campaign the historical
# full-chain report printed.
DEFAULT_SUITES = ",".join(
    (
        "ltp:posix-cv-smoke",
        "ltp:fs_perms_simple",
        "ltp:fsx",
        "ltp:fs_bind",
        "ltp:smoketest",
        "ltp:io",
        "ltp:fs-jfs",
        "ltp:syscalls-jfs",
    )
)
SUITE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}:[a-z0-9][a-z0-9._-]{0,63}$")
# Per-suite container caps. syscalls-jfs carries 1252 tests, so an equal share
# of the night would starve it and hand the leftover to suites that never need
# it; an unknown id gets a neutral cap. SUITE_TIMEOUTS overrides entries.
DEFAULT_SUITE_TIMEOUT = 1800
# A cap covers the whole container: scoped build, deploy, the suite and
# teardown. The first suite carries the only cold build of the night, and each
# later container still re-runs the incremental build and one deploy.
SUITE_TIMEOUTS = {
    "ltp:posix-cv-smoke": 1800,
    "ltp:fs_perms_simple": 600,
    "ltp:fsx": 900,
    "ltp:fs_bind": 600,
    "ltp:smoketest": 600,
    "ltp:io": 1500,
    "ltp:fs-jfs": 1500,
    "ltp:env-probe": 600,
    "ltp:syscalls-jfs": 4200,
}


def suite_list(env):
    """Ordered, de-duplicated suite ids. SUITES takes one id per lane run."""
    raw = (env.get("SUITES") or env.get("SUITE") or DEFAULT_SUITES).strip()
    suites = []
    for item in raw.split(","):
        suite = item.strip()
        if not suite:
            continue
        if not SUITE_ID_RE.match(suite):
            raise LaneError("suite must look like tool:name, got %r" % suite)
        if suite not in suites:
            suites.append(suite)
    if not suites:
        raise LaneError("SUITES resolved to an empty list")
    return suites


def suite_timeouts(env):
    """Per-suite caps, defaulting to the LTP campaign table.

    SUITE_TIMEOUTS takes comma-separated id=seconds pairs and overrides only the
    ids it names, so a night can stretch syscalls-jfs without touching the rest.
    """
    timeouts = dict(SUITE_TIMEOUTS)
    raw = (env.get("SUITE_TIMEOUTS") or "").strip()
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        name, sep, value = item.partition("=")
        name = name.strip()
        if not sep or not SUITE_ID_RE.match(name):
            raise LaneError("SUITE_TIMEOUTS entries must look like tool:name=seconds, got %r" % item)
        try:
            seconds = int(value)
        except ValueError:
            raise LaneError("SUITE_TIMEOUTS seconds must be an integer, got %r" % value)
        if seconds <= 0:
            raise LaneError("SUITE_TIMEOUTS seconds must be positive, got %r" % value)
        timeouts[name] = seconds
    return timeouts


def load_config(env=None):
    env = os.environ if env is None else env
    image = _required(env, "IMAGE")
    if not IMAGE_RE.match(image):
        raise LaneError("IMAGE must be <ref>@sha256:<64 hex> or a local sha256:<64 hex> image id")
    instance = env.get("INSTANCE_ID", "p1-main").strip() or "p1-main"
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$", instance):
        raise LaneError("INSTANCE_ID must match [A-Za-z0-9][A-Za-z0-9._-]{0,63}")
    base_dir = BASE_DIR
    cargo_cache = env.get("CARGO_CACHE_VOLUME", "curvine-main-lane-cargo").strip()
    if cargo_cache and not VOLUME_RE.match(cargo_cache):
        raise LaneError(
            "CARGO_CACHE_VOLUME must be a docker volume name, got %r" % cargo_cache
        )
    cargo_registry_dir = env.get("CARGO_REGISTRY_DIR", "").strip()
    rustup_toolchains_dir = env.get("RUSTUP_TOOLCHAINS_DIR", "").strip()
    if cargo_registry_dir:
        cargo_cache = ""
    return {
        "repo": _required(env, "REPO_DIR"),
        "cvtest": _required(env, "CVTEST_DIR"),
        "runs": _required(env, "RUNS_DIR"),
        "image": image,
        "instance": instance,
        "suites": suite_list(env),
        "remote": env.get("MAIN_REMOTE", "origin").strip() or "origin",
        "branch": env.get("MAIN_BRANCH", "main").strip() or "main",
        "fetch": _env_bool(env, "FETCH", True),
        "update": _env_bool(env, "UPDATE", True),
        "pull_image": _env_bool(env, "PULL_IMAGE", True),
        "cargo_jobs": _env_int(env, "CARGO_BUILD_JOBS", 4),
        # The whole night, suites plus the nextest and perf passes. The CI job
        # is capped at 360 minutes, so this leaves room for checkout and upload.
        "lane_timeout": _env_int(env, "LANE_TIMEOUT", 18000),
        "suite_timeouts": suite_timeouts(env),
        "keep_cluster": _env_bool(env, "KEEP_CLUSTER", False),
        "base_dir": base_dir,
        "cargo_cache": cargo_cache,
        "cargo_registry_dir": cargo_registry_dir,
        "rustup_toolchains_dir": rustup_toolchains_dir,
        "profile_debug": env.get("PROFILE_DEBUG", "line-tables-only").strip(),
        "run_tests": _env_bool(env, "RUN_NEXTEST", True),
        "run_perf": _env_bool(env, "RUN_PERF", False),
        "perf_timeout": _env_int(env, "PERF_TIMEOUT", 2700),
        "nextest_profile": env.get("NEXTEST_PROFILE", "ci-no-ufs").strip() or "ci-no-ufs",
        "nextest_features": env.get("NEXTEST_FEATURES", "curvine-server/fault-injection").strip(),
        "nextest_timeout": _env_int(env, "NEXTEST_TIMEOUT", 4800),
        "known_failures": env.get(
            "KNOWN_FAILURES", os.path.join(base_dir, "config", "known-failures.txt")
        ).strip(),
    }


def sanitize_component(value):
    cleaned = SANITIZE_RE.sub("-", value).strip("-")
    return re.sub(r"-{2,}", "-", cleaned)


def _is_dirty(repo):
    described = _git(repo, "describe", "--tags", "--always", "--dirty")
    return described.endswith("-dirty")


def predict_version(repo):
    short = _git(repo, "rev-parse", "--short", "HEAD")
    if not SHORT_COMMIT_RE.match(short):
        raise LaneError("unexpected short commit: %s" % short)
    try:
        tag = _git(repo, "describe", "--tags", "--exact-match", "HEAD")
    except LaneError:
        tag = ""
    if tag:
        base = sanitize_component(tag[1:] if tag.startswith("v") else tag)
    else:
        branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD")
        if not branch or branch == "HEAD":
            raise LaneError("main lane requires a branch checkout, not a detached HEAD")
        base = sanitize_component(branch)
    if not base:
        raise LaneError("cannot derive a package version from git")
    version = "%s-%s" % (base, short)
    if _is_dirty(repo):
        version += "-dirty"
    return version


def ensure_checkout(cfg):
    repo = cfg["repo"]
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    branch = cfg["branch"]
    remote = cfg["remote"]
    current = _git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    if current != branch:
        raise LaneError("expected branch %s, found %s" % (branch, current))
    if cfg["fetch"]:
        _git(repo, "fetch", "--prune", remote, branch, env=env)
    if cfg["update"]:
        _git(repo, "merge", "--ff-only", "%s/%s" % (remote, branch), env=env)
    head = _git(repo, "rev-parse", "HEAD")
    if not COMMIT_RE.match(head):
        raise LaneError("unexpected HEAD commit: %s" % head)
    upstream = _git(repo, "rev-parse", "%s/%s" % (remote, branch))
    if head != upstream:
        raise LaneError(
            "HEAD %s is not %s/%s (%s); set UPDATE=1 to fast-forward"
            % (head[:12], remote, branch, upstream[:12])
        )
    status = _git(repo, "status", "--porcelain")
    if status:
        raise LaneError("working tree is not clean:\n%s" % status)
    restore_loose_tag_refs(repo, cfg.get("base_dir"))
    return head


def ensure_image(image, pull):
    proc = subprocess.run(
        ["docker", "image", "inspect", image],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if proc.returncode == 0:
        return
    if not pull:
        raise LaneError("image not present locally: %s" % image)
    _run(["docker", "pull", image])


def container_toolchain(image):
    try:
        output = _run(["docker", "run", "--rm", "--entrypoint", "rustc", image, "-Vv"])
    except LaneError:
        return "unknown"
    for line in output.splitlines():
        if line.strip():
            return line.strip()
    return "unknown"


def build_manifest(cfg, head, version, toolchain):
    if platform.machine() != "x86_64":
        raise LaneError("build_dir lane requires x86_64, found %s" % platform.machine())
    work = "/var/lib/curvine-cvtest/%s" % cfg["instance"]
    return {
        "schema_version": 1,
        "instance": {
            "id": cfg["instance"],
            "work_dir": work,
            "mount_path": "/mnt/curvine-main",
            "worker_count": 1,
            "reset_policy": "clean",
        },
        "artifact": {
            "source": "build_dir",
            "version": version,
            "path": "/workspace/build/dist",
            "arch": "x86_64",
        },
        "build": {
            "commit": head,
            "image": cfg["image"],
            "toolchain": toolchain,
            "dirty": False,
        },
        "ports": {"master_rpc": 18995, "worker_rpc": 18997, "web": 19001},
        "dirs": {
            "meta": os.path.join(work, "meta"),
            "journal": os.path.join(work, "journal"),
            "worker_data": [os.path.join(work, "data")],
            "logs": os.path.join(work, "logs"),
        },
        "fuse": {"enabled": True, "mount_options": []},
        "timeouts": {"startup": 180, "readiness": 120, "teardown": 60},
        "env": {"RUST_LOG": "info"},
    }


def acquire_lock(runs_dir):
    os.makedirs(runs_dir, exist_ok=True)
    path = os.path.join(runs_dir, ".main-lane.lock")
    handle = open(path, "w", encoding="utf-8")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise LaneError("another main lane run holds %s" % path)
    handle.write(str(os.getpid()))
    handle.flush()
    return handle


MIN_SUITE_TIMEOUT = 1800


def nextest_budget(cfg):
    """The nextest pass gets its own timeout; the outer container enforces it."""
    return int(cfg["nextest_timeout"])


def perf_enabled(cfg):
    """The perf cluster would collide with a kept lane cluster on fixed ports."""
    return bool(cfg.get("run_perf")) and not cfg.get("keep_cluster")


def suite_budget(cfg, started, suite, extras=False):
    """Container timeout for one suite, in seconds.

    LANE_TIMEOUT bounds the night: suites, nextest and perf all spend from it.
    Each suite gets the cap from SUITE_TIMEOUTS (or a neutral default), trimmed
    by the wall clock still left; a suite that finished early does not hand its
    unused cap to the next one. The first container also carries the nextest and
    perf passes, which are added on top because they are reserved for it.
    MIN_SUITE_TIMEOUT keeps a real attempt possible after an overrun.
    """
    elapsed = time.monotonic() - started
    seconds_left = int(round(cfg["lane_timeout"] - elapsed))
    cap = cfg.get("suite_timeouts", {}).get(suite, DEFAULT_SUITE_TIMEOUT)
    if seconds_left < MIN_SUITE_TIMEOUT:
        budget = MIN_SUITE_TIMEOUT
    else:
        budget = min(cap, seconds_left)
    if extras:
        if cfg.get("run_tests"):
            budget += nextest_budget(cfg)
        if perf_enabled(cfg):
            budget += int(cfg["perf_timeout"])
    return budget


def make_run_root(runs_dir, instance):
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    base = os.path.join(runs_dir, "%s-%s" % (stamp, instance))
    path = base
    suffix = 1
    while os.path.exists(path):
        path = "%s-%d" % (base, suffix)
        suffix += 1
    os.makedirs(os.path.join(path, "work"))
    return path


def kernel_config_mount():
    """Host /boot when it carries config-<release>, else None.

    tst_kconfig reads /proc/config.gz and then /boot/config-$(uname -r).
    Containers share the host kernel, so a read-only /boot mount lets the
    config-gated LTP cases run instead of TBROK.
    """
    if os.path.isfile(os.path.join("/boot", "config-" + platform.release())):
        return "/boot"
    return None


def cgroup_mount():
    """Host cgroup tree for the LTP cases that create their own cgroups."""
    if os.path.isdir("/sys/fs/cgroup"):
        return "/sys/fs/cgroup"
    return None


def container_command(cfg, run_root, head, version, name, lanes_dir, suite):
    run_perf = perf_enabled(cfg)
    # suite_budget already folded the nextest and perf reservations in.
    timeout = int(cfg["lane_timeout"])
    cmd = [
        "timeout",
        "--signal=TERM",
        "--kill-after=30s",
        str(timeout),
        "docker",
        "run",
        "--name",
        name,
        "--label",
        "curvine-lane=main",
        "--privileged",
        "--device",
        "/dev/fuse",
        # Inside the image localhost resolves to ::1 (RFC 6724), so the server
        # binds IPv6 loopback while every client probes 127.0.0.1. Disabling
        # container IPv6 reproduces the Ubuntu host where the lane was proven.
        "--sysctl",
        "net.ipv6.conf.all.disable_ipv6=1",
        "--sysctl",
        "net.ipv6.conf.default.disable_ipv6=1",
        "--sysctl",
        "net.ipv6.conf.lo.disable_ipv6=1",
        "-v",
        "%s:/workspace" % cfg["repo"],
        "-v",
        "%s:/cvtest:ro" % cfg["cvtest"],
        "-v",
        "%s:/lane:ro" % lanes_dir,
        "-v",
        "%s:/runs" % run_root,
    ]
    boot = kernel_config_mount()
    if boot:
        cmd.extend(["-v", "%s:/boot:ro" % boot])
    # LTP's mmap22 and madvise06 create their own cgroups; the default
    # container mount is read-only, so share the host tree when there is one.
    cgroup = cgroup_mount()
    if cgroup:
        cmd.extend(["--cgroupns", "host", "-v", "%s:/sys/fs/cgroup:rw" % cgroup])
    # A host directory keeps caches reusable from actions/cache; the named
    # volume path is for long-lived hosts where docker seeds it from the image.
    if cfg["cargo_registry_dir"]:
        cmd.extend(["-v", "%s:/root/.cargo/registry" % cfg["cargo_registry_dir"]])
    elif cfg["cargo_cache"]:
        cmd.extend(["-v", "%s:/root/.cargo/registry" % cfg["cargo_cache"]])
    # rustup renames downloads from .rustup/tmp into .rustup/toolchains, so the
    # whole home must be one mount; a toolchains-only mount hits EXDEV when the
    # cache lives on another filesystem.
    if cfg["rustup_toolchains_dir"]:
        cmd.extend(["-v", "%s:/root/.rustup" % cfg["rustup_toolchains_dir"]])
    if cfg["run_tests"]:
        cmd.extend(["-v", "%s:/known-failures:ro" % cfg["known_failures"]])
    cmd.extend(
        [
            "-e",
            "MANIFEST=/runs/work/manifest.json",
            "-e",
            "RUNS_DIR=/runs",
            "-e",
            "RUN_ID=%s" % os.path.basename(run_root),
            "-e",
            "LANE_NAME=main-lane",
            "-e",
            "SUITE=%s" % suite,
            # The runltp deadline is derived inside the container from this
            # suite-only budget (nextest and perf are not part of it).
            "-e",
            "SUITE_BUDGET=%d" % int(cfg.get("suite_budget", cfg["lane_timeout"])),
            # The whole container window, including the extras; the container
            # never lets runltp outlive it.
            "-e",
            "CONTAINER_BUDGET=%d" % int(cfg["lane_timeout"]),
            "-e",
            "EXPECTED_COMMIT=%s" % head,
            "-e",
            "EXPECTED_VERSION=%s" % version,
            "-e",
            "CARGO_BUILD_JOBS=%d" % cfg["cargo_jobs"],
            # Keep the debug/test target small enough for CI runner disks.
            "-e",
            "CARGO_PROFILE_DEV_DEBUG=%s" % cfg["profile_debug"],
            "-e",
            "CARGO_PROFILE_TEST_DEBUG=%s" % cfg["profile_debug"],
            "-e",
            "CARGO_INCREMENTAL=0",
            "-e",
            "KEEP_CLUSTER=%d" % (1 if cfg["keep_cluster"] else 0),
            "-e",
            "RUN_NEXTEST=%d" % (1 if cfg["run_tests"] else 0),
            "-e",
            "RUN_PERF=%d" % (1 if run_perf else 0),
            "-e",
            "PERF_TIMEOUT=%d" % cfg["perf_timeout"],
            "-e",
            "IMAGE=%s" % cfg["image"],
        ]
    )
    if cfg["run_tests"]:
        cmd.extend(
            [
                "-e",
                "NEXTEST_PROFILE=%s" % cfg["nextest_profile"],
                "-e",
                "NEXTEST_FEATURES=%s" % cfg["nextest_features"],
                "-e",
                "NEXTEST_TIMEOUT=%d" % nextest_budget(cfg),
                "-e",
                "NEXTEST_CONFIG=/workspace/curvine-tests/regression/nextest.toml",
                "-e",
                "KNOWN_FAILURES=/known-failures",
            ]
        )
    if os.environ.get("GITHUB_RUN_ID"):
        cmd.extend(["-e", "WORKFLOW_RUN_ID=%s" % os.environ["GITHUB_RUN_ID"]])
    # The image pins the CN rsproxy mirror; a hosted runner usually needs the
    # official dist server instead, and this is how the workflow overrides it.
    for name in ("RUSTUP_DIST_SERVER", "RUSTUP_UPDATE_ROOT"):
        if os.environ.get(name):
            cmd.extend(["-e", "%s=%s" % (name, os.environ[name])])
    cmd.extend(
        [
            "-e",
            "HOST_UID=%d" % os.getuid(),
            "-e",
            "HOST_GID=%d" % os.getgid(),
            "-w",
            "/workspace",
            cfg["image"],
            "bash",
            "/lane/main_lane_container.sh",
        ]
    )
    return cmd


def run_container(cmd, log_path, name):
    code = None
    timed_out = False
    oom = False
    container_exit = None
    try:
        with open(log_path, "w", encoding="utf-8") as log:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            try:
                assert proc.stdout is not None
                for line in proc.stdout:
                    sys.stdout.write(line)
                    sys.stdout.flush()
                    log.write(line)
                    log.flush()
                code = proc.wait()
            except BaseException:
                proc.kill()
                proc.wait()
                raise
        timed_out = code in (124, 137)
        state = _run(
            ["docker", "inspect", "--format", "{{.State.OOMKilled}} {{.State.ExitCode}}", name]
        ).split()
        if len(state) == 2:
            oom = state[0] == "true"
            container_exit = int(state[1])
    except LaneError:
        pass
    finally:
        subprocess.run(
            ["docker", "rm", "-f", name],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    return code, timed_out, oom, container_exit


def _atomic_write(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
        handle.write("\n")
    os.replace(tmp, path)


def archive_build_evidence(run_json, build_log, build_version):
    with open(run_json, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    run_dir = os.path.dirname(run_json)
    artifacts = list(data.get("artifacts") or [])
    changed = False
    for source, rel in ((build_log, os.path.join("logs", "build.log")), (build_version, "build-version")):
        if not source or not os.path.isfile(source):
            continue
        target = os.path.join(run_dir, rel)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        if os.path.realpath(source) != os.path.realpath(target):
            shutil.copy2(source, target)
            changed = True
        if rel not in artifacts:
            artifacts.append(rel)
            changed = True
    if changed:
        data["artifacts"] = artifacts
        _atomic_write(run_json, data)


def annotate_lane(run_json, host_run_id):
    """Record the lane identity in run.json; the public report never copies it."""
    with open(run_json, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    lane = {
        "name": os.environ.get("LANE_NAME", "").strip() or "main-lane",
        "host_run_id": host_run_id,
    }
    workflow_run = os.environ.get("GITHUB_RUN_ID") or os.environ.get("WORKFLOW_RUN_ID")
    if workflow_run:
        lane["workflow_run_id"] = workflow_run
    if data.get("lane") == lane:
        return
    data["lane"] = lane
    _atomic_write(run_json, data)


def annotate_expected_suites(run_json, suites):
    """The LTP part of the night's plan powers the report's Suites remaining.

    The historical LTP block counted planned runtest suites, so only ltp: ids
    belong here; a nextest pass is not an outstanding LTP suite.
    """
    expected = [suite for suite in suites if suite.startswith("ltp:")]
    if not expected:
        return
    with open(run_json, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    if data.get("suites_expected") == expected:
        return
    data["suites_expected"] = expected
    _atomic_write(run_json, data)


def check_host(cfg, dry_run):
    for name in ("git", "python3"):
        if not shutil.which(name):
            raise LaneError("%s is required" % name)
    if not os.path.isdir(cfg["repo"]):
        raise LaneError("REPO_DIR does not exist: %s" % cfg["repo"])
    try:
        _git(cfg["repo"], "rev-parse", "--git-dir")
    except LaneError:
        raise LaneError("REPO_DIR is not a git checkout: %s" % cfg["repo"])
    if not os.path.isfile(os.path.join(cfg["cvtest"], "cvdeploy", "__main__.py")):
        raise LaneError("CVTEST_DIR does not contain cvdeploy: %s" % cfg["cvtest"])
    if not os.path.isfile(os.path.join(cfg["base_dir"], "tools", "ensure-loose-tag-refs.sh")):
        raise LaneError("tools/ensure-loose-tag-refs.sh is missing from the cvtest checkout")
    if not os.path.isfile(os.path.join(cfg["cvtest"], "tools", "known_failures.py")):
        raise LaneError("CVTEST_DIR does not contain tools/known_failures.py")
    if not os.path.isfile(os.path.join(cfg["cvtest"], "cvtest")):
        raise LaneError("CVTEST_DIR does not contain the cvtest CLI")
    if cfg["run_tests"]:
        if not os.path.isfile(cfg["known_failures"]):
            raise LaneError("KNOWN_FAILURES does not exist: %s" % cfg["known_failures"])
        nextest_config = os.path.join(cfg["repo"], "curvine-tests", "regression", "nextest.toml")
        if not os.path.isfile(nextest_config):
            raise LaneError("REPO_DIR does not contain curvine-tests/regression/nextest.toml")
    if os.path.realpath(cfg["repo"]) == os.path.realpath(cfg["cvtest"]):
        raise LaneError("REPO_DIR and CVTEST_DIR must be different checkouts")
    os.makedirs(cfg["runs"], exist_ok=True)
    lanes_dir = os.path.dirname(os.path.abspath(__file__))
    if not os.path.isfile(os.path.join(lanes_dir, "main_lane_container.sh")):
        raise LaneError("main_lane_container.sh is missing next to this script")
    if dry_run:
        return
    if not shutil.which("docker"):
        raise LaneError("docker is required")
    if not shutil.which("timeout"):
        raise LaneError("coreutils timeout is required")
    _run(["docker", "version", "--format", "{{.Server.Version}}"])
    ensure_image(cfg["image"], cfg["pull_image"])


def run_suite(cfg, head, version, toolchain, suite, dry_run):
    """One host-named run for one suite. Returns the run exit code."""
    run_root = make_run_root(cfg["runs"], cfg["instance"])
    # The container records build failures as root; owning the directory here
    # keeps run.json annotatable by the unprivileged host process.
    os.makedirs(os.path.join(run_root, "build-failure"), exist_ok=True)
    manifest_path = os.path.join(run_root, "work", "manifest.json")
    _atomic_write(manifest_path, build_manifest(cfg, head, version, toolchain))
    name = "curvine-main-lane-%s" % os.path.basename(run_root).replace("_", "")
    cmd = container_command(
        cfg, run_root, head, version, name,
        os.path.dirname(os.path.abspath(__file__)), suite,
    )
    print("lane: suite=%s manifest=%s" % (suite, manifest_path))
    if dry_run:
        print("lane: %s" % " ".join(cmd))
        return 0
    log_path = os.path.join(run_root, "work", "lane.log")
    code, timed_out, oom, container_exit = run_container(cmd, log_path, name)
    run_json = find_run_json(run_root)
    build_log = os.path.join(run_root, "work", "build.log")
    build_version = os.path.join(cfg["repo"], "build", "dist", "build-version")
    if run_json is None and container_exit is None and not os.path.isfile(build_log):
        print("lane: docker did not start the container (exit %s)" % code, file=sys.stderr)
        return 2
    if run_json is None:
        # The container owns failure evidence (record-build-failure); the
        # host must not invent a run.json it cannot attribute.
        message = "lane container exited %s without run.json" % code
        if timed_out:
            message = "lane container timed out after %ds without run.json" % cfg["lane_timeout"]
        if oom:
            message += "; container was OOMKilled"
        if container_exit is not None:
            message += "; container exit_code=%d" % container_exit
        print("lane: %s (log: %s)" % (message, log_path), file=sys.stderr)
        return 2
    annotate_lane(run_json, os.path.basename(run_root))
    annotate_expected_suites(run_json, cfg["suites"])
    archive_build_evidence(run_json, build_log, build_version)
    with open(run_json, "r", encoding="utf-8") as handle:
        result = json.load(handle)
    print("lane: run=%s" % run_json)
    print("lane: status=%s" % result.get("status"))
    return result_exit_code(result)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="check out, write the manifest, print the command")
    args = parser.parse_args(argv)
    try:
        cfg = load_config()
        check_host(cfg, args.dry_run)
        # Held for the process lifetime so concurrent runs cannot share build/dist.
        _lock = None if args.dry_run else acquire_lock(cfg["runs"])
        head = ensure_checkout(cfg)
        version = predict_version(cfg["repo"])
        toolchain = "unknown" if args.dry_run else container_toolchain(cfg["image"])
        print("lane: commit=%s version=%s" % (head, version))
        codes = []
        started = time.monotonic()
        for index, suite in enumerate(cfg["suites"]):
            suite_cfg = dict(cfg)
            # The cargo nextest pass rebuilds the whole workspace and is not
            # tied to a suite, so it runs with the first profile only. The
            # performance campaign is one more night-level measurement and
            # lands in that same first run.
            suite_cfg["run_tests"] = cfg["run_tests"] and index == 0
            suite_cfg["run_perf"] = cfg["run_perf"] and index == 0
            # The suite's own budget excludes nextest/perf, which the container
            # spends after cvdeploy; the inner runltp deadline must leave room
            # to write run.json before the outer container kill.
            suite_cfg["suite_budget"] = suite_budget(
                suite_cfg, started, suite, extras=False
            )
            suite_cfg["lane_timeout"] = suite_budget(
                suite_cfg, started, suite, extras=index == 0
            )
            codes.append(run_suite(suite_cfg, head, version, toolchain, suite, args.dry_run))
        return max(codes)
    except LaneError as exc:
        print("lane: %s" % exc, file=sys.stderr)
        return exc.code
    except (json.JSONDecodeError, OSError) as exc:
        print("lane: harness error: %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
