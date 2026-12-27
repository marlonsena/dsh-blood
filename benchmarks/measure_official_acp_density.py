#!/usr/bin/env python3
"""Measure official DSH motor-only density via the `acp` profile.

Spawns N isolated official processes (`node <dsh>/lib/bin.js
--profile acp`, temp HOME/DSH_HOME under /tmp), sends ACP
initialize over stdio, settles, then sums VmRSS and PSS (from
/proc/<pid>/smaps_rollup) over each process tree at checkpoints
N=1,2,3,4,5,6,7,8,9,10. All spawned processes are killed in
`finally` (process groups only; never touches a pre-existing
server). Reproduce:

    python3 benchmarks/measure_official_acp_density.py
"""
import json
import os
import signal
import subprocess
import tempfile
import time
from pathlib import Path

DSH = "/home/marlon/.nvm/versions/node/v26.15.1/lib/node_modules/@deepseek-ai/dsh/lib/bin.js"


def tree_pids(root):
    kids = {}
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():
            continue
        try:
            ppid = int((p / "stat").read_text().rsplit(")", 1)[1].split()[1])
            kids.setdefault(ppid, []).append(int(p.name))
        except Exception:
            pass
    out, stack = [], [root]
    while stack:
        x = stack.pop()
        out.append(x)
        stack.extend(kids.get(x, []))
    return out


def measure(pid):
    vm = pss = 0.0
    for x in tree_pids(pid):
        try:
            for line in Path(f"/proc/{x}/status").read_text().splitlines():
                if line.startswith("VmRSS:"):
                    vm += int(line.split()[1]) / 1024
        except Exception:
            pass
        try:
            for line in Path(f"/proc/{x}/smaps_rollup").read_text().splitlines():
                if line.startswith("Pss:"):
                    pss += int(line.split()[1]) / 1024
        except Exception:
            pass
    return vm, pss


procs = []
try:
    for i in range(1, 11):
        tmp = Path(tempfile.mkdtemp(prefix=f"dsh-acp-density-{i}-", dir="/tmp"))
        env = dict(os.environ)
        env.update({
            "HOME": str(tmp),
            "DSH_HOME": str(tmp / ".dsh"),
            "XDG_CONFIG_HOME": str(tmp / ".config"),
            "XDG_DATA_HOME": str(tmp / ".local" / "share"),
            "XDG_CACHE_HOME": str(tmp / ".cache"),
        })
        p = subprocess.Popen(
            ["node", DSH, "--profile", "acp"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, env=env,
            cwd=str(tmp), start_new_session=True)
        procs.append(p)
        time.sleep(0.5)
        if p.poll() is not None:
            print(f"spawn {i}: EXITED early rc={p.returncode}")
            break
        try:
            p.stdin.write(json.dumps({
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": 1, "clientCapabilities": {}},
            }) + "\n")
            p.stdin.flush()
        except Exception as e:
            print(f"spawn {i}: stdin write err {e}")
        time.sleep(2.5)
        if p.poll() is None:
            tot_vm = sum(measure(x.pid)[0] for x in procs if x.poll() is None)
            tot_pss = sum(measure(x.pid)[1] for x in procs if x.poll() is None)
            print(f"N={len(procs)}: VmRSS sum={tot_vm:.1f}MB PSS sum={tot_pss:.1f}MB")
finally:
    for p in procs:
        try:
            os.killpg(p.pid, signal.SIGTERM)
        except Exception:
            pass
    time.sleep(2)
    for p in procs:
        if p.poll() is None:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except Exception:
                pass
    print("cleaned")
