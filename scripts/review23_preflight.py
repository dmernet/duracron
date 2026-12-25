"""Read-only Docker restart preflight. The operator still owns host process checks."""

import argparse
import json
import subprocess
from pathlib import PurePosixPath


def inspect(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def verify(previous, running, destination):
    state = previous["State"]
    if state["Running"] or state["Status"] != "exited" or state.get("Pid"):
        raise RuntimeError("Previous container has not stopped")
    mounts = [m for m in previous["Mounts"] if m["Destination"] == destination]
    if len(mounts) != 1 or not mounts[0].get("Source"):
        raise RuntimeError("Unable to identify dedicated volume")
    source = PurePosixPath(mounts[0]["Source"])
    if not source.is_absolute() or source == PurePosixPath("/"):
        raise RuntimeError("Expected dedicated volume")
    for container in running:
        for mount in container["Mounts"]:
            if mount["Type"] not in ("bind", "volume"):
                continue
            other = PurePosixPath(mount["Source"])
            if (
                not other.is_absolute()
                or source.is_relative_to(other)
                or other.is_relative_to(source)
            ):
                raise RuntimeError("Volume overlap or unknown ownership")
    return {
        "previous": previous["Id"],
        "stopped": True,
        "checked_running": len(running),
        "destination": destination,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous")
    parser.add_argument("--destination", default="/app/data")
    parser.add_argument("--host-processes-cleared", action="store_true", required=True)
    args = parser.parse_args()
    previous = json.loads(inspect("container", "inspect", "--", args.previous))[0]
    ids = inspect("ps", "--no-trunc", "--quiet").splitlines()
    running = json.loads(inspect("container", "inspect", *ids)) if ids else []
    if len(running) != len(ids):
        raise RuntimeError("Incomplete running container inventory")
    print(json.dumps(verify(previous, running, args.destination)))


if __name__ == "__main__":
    main()
