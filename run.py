#!/usr/bin/env python3
"""Start all three nodes:  python run.py      (Ctrl+C stops them)

Creates node-a/shared, node-b/shared, node-c/shared next to this file,
on ports 7001, 7002, 7003.  Take node B offline with:  touch node-b/OFFLINE
"""
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
NODES = [("A", "node-a"), ("B", "node-b"), ("C", "node-c")]


def start(base=HERE, ports=(7001, 7002, 7003), quiet=False):
    procs = []
    for (name, folder), port in zip(NODES, ports):
        cmd = [sys.executable, os.path.join(HERE, "node.py"), "--name", name,
               "--root", os.path.join(base, folder), "--port", str(port)]
        for (peer, _), pport in zip(NODES, ports):
            if peer != name:
                cmd += ["--peer", f"{peer}=http://127.0.0.1:{pport}"]
        out = subprocess.DEVNULL if quiet else None
        procs.append(subprocess.Popen(cmd, stdout=out, stderr=out))
    return procs


def stop(procs):
    for p in procs:
        p.terminate()
    for p in procs:
        p.wait()


if __name__ == "__main__":
    procs = start()
    try:
        while all(p.poll() is None for p in procs):
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        stop(procs)
