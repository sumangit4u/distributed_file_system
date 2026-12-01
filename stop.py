#!/usr/bin/env python3
"""Stop all three nodes and delete their folders (shared/, .sync/, logs).

    python stop.py                 # stop nodes, delete node-a, node-b, node-c
    python stop.py --keep-folders  # only stop the nodes
"""
import argparse
import json
import os
import shutil
import signal
import socket
import time

HERE = os.path.dirname(os.path.abspath(__file__))
FOLDERS = ("node-a", "node-b", "node-c")


def port_in_use(port):
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def stop_node(root):
    """Kill the node recorded in <root>/node.pid, if it is still listening on its port."""
    pid_file = os.path.join(root, "node.pid")
    try:
        with open(pid_file) as f:
            info = json.load(f)
    except (FileNotFoundError, ValueError):
        return False
    if not port_in_use(info["port"]):          # stale pid file: never kill an unrelated process
        return False
    try:
        os.kill(info["pid"], signal.SIGTERM)   # on Windows this terminates the process
    except OSError:
        return False
    for _ in range(50):                        # wait for the port to be released
        if not port_in_use(info["port"]):
            break
        time.sleep(0.1)
    return True


def remove(root):
    for _ in range(20):                        # Windows may hold files briefly after exit
        try:
            shutil.rmtree(root)
            return True
        except FileNotFoundError:
            return False
        except OSError:
            time.sleep(0.25)
    print(f"could not delete {root}; close any program using it and retry")
    return False


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep-folders", action="store_true", help="stop the nodes but keep their folders")
    ap.add_argument("--base", default=HERE, help=argparse.SUPPRESS)   # used by the tests
    a = ap.parse_args(argv)
    for folder in FOLDERS:
        root = os.path.join(a.base, folder)
        stopped = stop_node(root)
        removed = False if a.keep_folders else remove(root)
        print(f"{folder}: {'stopped' if stopped else 'not running'}"
              + ("" if a.keep_folders else f", {'folder deleted' if removed else 'no folder'}"))


if __name__ == "__main__":
    main()
