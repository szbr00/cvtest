#!/usr/bin/env python3
"""Write a cvdeploy manifest for one full-chain profile.

The full-chain matrix runs each profile in its own container, so each profile
gets its own instance id and work directory. Paths stay inside the container;
the public report never reads this file.
"""

import argparse
import json
import os
import platform
import subprocess
import sys


def _git(repo, *args):
    proc = subprocess.run(
        ["git", "-C", repo] + list(args),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    if proc.returncode != 0:
        raise SystemExit("git %s failed: %s" % (" ".join(args), proc.stderr.strip()))
    return proc.stdout.strip()


def _toolchain():
    proc = subprocess.run(["rustc", "-Vv"], stdout=subprocess.PIPE, text=True, check=False)
    for line in proc.stdout.splitlines():
        if line.strip():
            return line.strip()
    return "unknown"


def _version(repo):
    path = os.path.join(repo, "build", "dist", "build-version")
    if os.path.isfile(path):
        with open(path, "r", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("package_version="):
                    value = line.split("=", 1)[1].strip()
                    if value:
                        return value
    return _git(repo, "describe", "--tags", "--always", "--dirty")


def build(repo, image, instance, mount_path):
    if platform.machine() != "x86_64":
        raise SystemExit("profile manifests require x86_64")
    head = _git(repo, "rev-parse", "HEAD")
    work = "/var/lib/curvine-cvtest/%s" % instance
    return {
        "schema_version": 1,
        "instance": {
            "id": instance,
            "work_dir": work,
            "mount_path": mount_path,
            "worker_count": 1,
            "reset_policy": "clean",
        },
        "artifact": {
            "source": "build_dir",
            "version": _version(repo),
            "path": "/workspace/build/dist",
            "arch": "x86_64",
        },
        "build": {
            "commit": head,
            "image": image,
            "toolchain": _toolchain(),
            "dirty": bool(_git(repo, "status", "--porcelain")),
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


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default="/workspace")
    parser.add_argument("--image", required=True)
    parser.add_argument("--instance", default="p1-fullchain")
    parser.add_argument("--mount", default="/curvine-fuse")
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    data = build(args.repo, args.image, args.instance, args.mount)
    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
        handle.write("\n")
    print(args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
