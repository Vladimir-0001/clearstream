# ruff: noqa: S603, S607, SIM115 - fixed local commands and /proc reads in a sampling loop
"""Server-side conditions during a continuity run, every 5 s: disk, I/O pressure, CPU, encoders, downloads.

    python -I monitor.py OUT.jsonl [SECONDS]
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time


def disk(dev: str = "sda") -> list[int]:
    return [int(x) for x in open(f"/sys/block/{dev}/stat").read().split()]


def cpu_usec(container: str) -> int:
    pid = subprocess.run(["docker", "inspect", "-f", "{{.State.Pid}}", container], capture_output=True, text=True).stdout.strip()
    cg = open(f"/proc/{pid}/cgroup").read().strip().split("::")[-1]
    for line in open(f"/sys/fs/cgroup{cg}/cpu.stat"):
        if line.startswith("usage_usec"):
            return int(line.split()[1])
    return 0


def pressure() -> float:
    line = open("/proc/pressure/io").readline()
    return float(line.split("avg10=")[1].split()[0])


def main() -> None:
    out, limit = sys.argv[1], float(sys.argv[2]) if len(sys.argv) > 2 else 6 * 3600
    t0 = time.time()
    d0, c0, w0 = disk(), cpu_usec("clearstream-app"), time.time()
    with open(out, "a") as f:
        while time.time() - t0 < limit:
            time.sleep(5)
            d1, c1, w1 = disk(), cpu_usec("clearstream-app"), time.time()
            dt = w1 - w0
            ffmpeg = subprocess.run(["pgrep", "-c", "-x", "ffmpeg"], capture_output=True, text=True).stdout.strip()
            row = {
                "t": round(w1, 1),
                "io_pressure": pressure(),
                "sda_busy": round((d1[9] - d0[9]) / (dt * 10), 1),
                "sda_read_mb_s": round((d1[2] - d0[2]) * 512 / dt / 1e6, 2),
                "sda_write_mb_s": round((d1[6] - d0[6]) * 512 / dt / 1e6, 2),
                "app_cpu": round((c1 - c0) / (dt * 1e6) * 100, 1),
                "ffmpeg": int(ffmpeg or 0),
                "load1": os.getloadavg()[0],
            }
            f.write(json.dumps(row) + "\n")
            f.flush()
            d0, c0, w0 = d1, c1, w1


if __name__ == "__main__":
    main()
