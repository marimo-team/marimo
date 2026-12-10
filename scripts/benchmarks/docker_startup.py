# Copyright 2026 Marimo. All rights reserved.
"""Measure fresh-container startup with cached images and an idle network namespace.

    docker pull ghcr.io/marimo-team/marimo-sandbox:latest
    docker pull python:3.12-slim
    python scripts/benchmarks/docker_startup.py ghcr.io/marimo-team/marimo-sandbox:latest

The helper starts its clock immediately before signaling the host to issue
`docker run`. Timings include signal delivery, CLI, create, and start.
A prestarted helper probes the shared container loopback, outside the target's
CPU quota. This avoids false TCP successes from host port-forwarding proxies.
Image pulls and helper setup are excluded. The OS page cache is not flushed.
"""

from __future__ import annotations

# ruff: noqa: T201 -- stdout is the probe protocol and benchmark output.
import argparse
import http.client
import json
import socket
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def probe(path: str | None, deadline: float) -> float | None:
    while time.monotonic() < deadline:
        try:
            if path:
                conn = http.client.HTTPConnection("127.0.0.1", 2718, timeout=1)
                try:
                    conn.request("GET", path)
                    response = conn.getresponse()
                    body = response.read()
                    payload = (
                        json.loads(body) if response.status == 200 else None
                    )
                    if isinstance(payload, dict) and payload.get("status") in (
                        "ok",
                        "healthy",
                    ):
                        return time.monotonic()
                finally:
                    conn.close()
            else:
                with socket.create_connection(("127.0.0.1", 2718), timeout=1):
                    return time.monotonic()
        except (OSError, http.client.HTTPException, ValueError):
            pass
        time.sleep(0.005)
    return None


def run_probe(timeout: float, path: str) -> None:
    start = time.monotonic()
    print("ready", flush=True)
    with ThreadPoolExecutor(2) as pool:
        results = [
            pool.submit(probe, endpoint, start + timeout)
            for endpoint in (None, path)
        ]
        print(
            json.dumps(
                [
                    round((t - start) * 1000, 1) if t is not None else None
                    for t in (r.result() for r in results)
                ]
            )
        )


def measure(args: argparse.Namespace, image_id: str) -> dict[str, object]:
    name = f"marimo-bench-{uuid.uuid4().hex}"
    helper = name + "-probe"
    try:
        with subprocess.Popen(
            [
                "docker",
                "run",
                "--pull=never",
                "--rm",
                "--name",
                helper,
                "python:3.12-slim",
                "python",
                "-c",
                Path(__file__).read_text(encoding="utf-8"),
                "--probe",
                str(args.timeout),
                args.health_path,
            ],
            stdout=subprocess.PIPE,
            text=True,
        ) as proc:
            assert proc.stdout
            if proc.stdout.readline().strip() != "ready":
                raise RuntimeError("probe failed to start")
            subprocess.run(
                [
                    "docker",
                    "run",
                    "--pull=never",
                    "-d",
                    "--name",
                    name,
                    "--network",
                    f"container:{helper}",
                    "--cpus",
                    args.cpus,
                    "--memory",
                    args.memory,
                    "--memory-swap",
                    args.memory,
                    *(arg for env in args.env for arg in ("-e", env)),
                    image_id,
                    *args.command,
                ],
                stdout=subprocess.DEVNULL,
                check=True,
            )
            output = proc.stdout.read()
            if proc.wait() != 0:
                subprocess.run(
                    ["docker", "logs", "--tail", "20", name], check=False
                )
                raise RuntimeError("readiness probe failed")
        tcp, health = json.loads(output)
        if tcp is None or health is None:
            subprocess.run(
                ["docker", "logs", "--tail", "20", name],
                stdout=sys.stderr,
                check=False,
            )
        return {
            "image": image_id,
            "image_ref": args.image,
            "cpus": args.cpus,
            "memory": args.memory,
            "health_path": args.health_path,
            "tcp_ms": tcp,
            "health_ms": health,
        }
    finally:
        subprocess.run(
            ["docker", "rm", "-fv", name, helper],
            capture_output=True,
            check=False,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--cpus", default="1")
    parser.add_argument("--memory", default="512m")
    parser.add_argument("--timeout", type=float, default=60)
    parser.add_argument("-e", "--env", action="append", default=[])
    parser.add_argument("--health-path", default="/health")
    parser.add_argument("image")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.runs < 1 or args.timeout <= 0:
        parser.error("--runs and --timeout must be positive")
    image_id = subprocess.check_output(
        ["docker", "image", "inspect", "--format", "{{.Id}}", args.image],
        text=True,
    ).strip()
    for run in range(1, args.runs + 1):
        result = measure(args, image_id)
        print(json.dumps({"run": run, **result}), flush=True)
        if result["tcp_ms"] is None or result["health_ms"] is None:
            raise SystemExit(1)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--probe"]:
        run_probe(float(sys.argv[2]), sys.argv[3])
    else:
        main()
