#!/usr/bin/env python3
"""End-to-end scenarios against three real node processes.

    python test_scenarios.py              # run everything
    python test_scenarios.py conflict     # run scenarios whose name contains "conflict"

Each scenario gets a fresh cluster in a temp folder on ports 7101-7103,
so it does not clash with a cluster started by run.py.
"""
import os
import random
import shutil
import socket
import sys
import tempfile
import time
import traceback

import run

PORTS = (7101, 7102, 7103)


class Cluster:
    def __init__(self):
        self.base = tempfile.mkdtemp(prefix="dfs-test-")
        self.procs = run.start(self.base, PORTS, quiet=os.environ.get("DFS_VERBOSE") is None)
        deadline = time.time() + 60                 # wait until every node is listening
        while not all(self._listening(p) for p in PORTS):
            if time.time() > deadline:
                raise RuntimeError("nodes did not start")
            time.sleep(0.2)

    @staticmethod
    def _listening(port):
        with socket.socket() as s:
            s.settimeout(0.5)
            return s.connect_ex(("127.0.0.1", port)) == 0

    def stop(self):
        run.stop(self.procs)
        shutil.rmtree(self.base, ignore_errors=True)

    def path(self, n, rel=""):
        return os.path.join(self.base, f"node-{n}", "shared", *[p for p in rel.split("/") if p])

    def write(self, n, rel, data):
        p = self.path(n, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(data.encode() if isinstance(data, str) else data)

    def read(self, n, rel):
        try:
            with open(self.path(n, rel), "rb") as f:
                return f.read()
        except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
            return None

    def delete(self, n, rel):
        os.remove(self.path(n, rel))

    def offline(self, *ns):
        for n in ns:
            open(os.path.join(self.base, f"node-{n}", "OFFLINE"), "w").close()

    def online(self, *ns):
        for n in ns:
            try:
                os.remove(os.path.join(self.base, f"node-{n}", "OFFLINE"))
            except FileNotFoundError:
                pass

    def tree(self, n):
        """Everything a person would see: files with contents, plus folders."""
        out, root = {}, self.path(n)
        for dirpath, dirs, files in os.walk(root):
            for d in dirs:
                out[os.path.relpath(os.path.join(dirpath, d), root).replace(os.sep, "/") + "/"] = None
            for f in files:
                rel = os.path.relpath(os.path.join(dirpath, f), root).replace(os.sep, "/")
                out[rel] = self.read(n, rel)
        return out

    def settle(self, seconds=1.5):
        """Give scanners time to record a local change (two scans)."""
        time.sleep(seconds)

    def converge(self, nodes="abc", timeout=30):
        """Wait until the given nodes' folders are identical and stay so for ~2s."""
        deadline, streak, last = time.time() + timeout, 0, None
        while time.time() < deadline:
            trees = [self.tree(n) for n in nodes]
            if all(t == trees[0] for t in trees) and trees[0] == last:
                streak += 1
                if streak >= 4:
                    return trees[0]
            else:
                streak = 0
            last = trees[0] if all(t == trees[0] for t in trees) else None
            time.sleep(0.5)
        raise AssertionError("folders did not converge:\n" + "\n".join(
            f"  {n}: {sorted(self.tree(n))}" for n in nodes))


def conflicts(tree, stem):
    return {k: v for k, v in tree.items() if k.startswith(stem + ".conflict-")}


# ------------------------------------------------------------------ scenarios
def s01_create_propagates(c):
    c.write("a", "hello.txt", "hi")
    t = c.converge()
    assert t["hello.txt"] == b"hi"


def s02_edit_propagates(c):
    c.write("a", "f.txt", "v1")
    c.converge()
    c.write("b", "f.txt", "v2")
    assert c.converge()["f.txt"] == b"v2"


def s03_delete_propagates(c):
    c.write("a", "f.txt", "v1")
    c.converge()
    c.delete("c", "f.txt")
    assert "f.txt" not in c.converge()


def s04_offline_catch_up_both_directions(c):
    c.write("a", "old.txt", "old")
    c.write("a", "gone.txt", "bye")
    c.converge()
    c.offline("b")
    c.write("a", "from-a.txt", "made while B away")
    c.write("c", "old.txt", "edited while B away")
    c.write("b", "from-b.txt", "made offline on B")
    c.delete("b", "gone.txt")
    c.converge("ac")
    c.settle()
    assert c.read("b", "from-a.txt") is None and c.read("a", "from-b.txt") is None, "offline leaked"
    c.online("b")
    t = c.converge()
    assert t["from-a.txt"] == b"made while B away"
    assert t["from-b.txt"] == b"made offline on B"
    assert t["old.txt"] == b"edited while B away"
    assert "gone.txt" not in t


def s05_concurrent_edit_conflict_keeps_both(c):
    c.write("a", "doc.txt", "base")
    c.converge()
    c.offline("b")
    c.write("a", "doc.txt", "A's edit")
    c.settle()
    c.write("b", "doc.txt", "B's later edit")
    c.settle()
    c.online("b")
    t = c.converge()
    assert t["doc.txt"] == b"B's later edit", t["doc.txt"]          # later edit keeps the name
    cf = conflicts(t, "doc")
    assert list(cf.values()) == [b"A's edit"] and list(cf)[0].startswith("doc.conflict-A-"), cf
    for n in "abc":                                                       # everyone is told
        assert os.path.exists(os.path.join(c.base, f"node-{n}", "CONFLICTS.log")), n


def s06_edit_beats_concurrent_delete(c):
    c.write("a", "plan.txt", "v1")
    c.converge()
    c.offline("b")
    c.delete("a", "plan.txt")
    c.write("b", "plan.txt", "B kept working")
    c.settle()
    c.online("b")
    t = c.converge()
    assert t["plan.txt"] == b"B kept working"
    assert not conflicts(t, "plan")


def s07_delete_stays_deleted_when_stale_node_returns(c):
    c.write("a", "y.txt", "data")
    c.converge()
    c.offline("b")
    c.delete("a", "y.txt")
    c.converge("ac")
    c.settle()
    c.online("b")                       # B still has the old, unedited copy
    t = c.converge()
    assert "y.txt" not in t and not conflicts(t, "y")


def s08_one_node_left_offline(c):
    c.write("a", "keep.txt", "v1")
    c.converge()
    c.offline("c")
    before_c = c.tree("c")
    for i in range(5):
        c.write("a", f"a{i}.txt", f"a{i}")
        c.write("b", f"b{i}.txt", f"b{i}")
    c.write("b", "keep.txt", "v2")
    c.delete("a", "a0.txt")
    t = c.converge("ab")
    assert t["keep.txt"] == b"v2" and "a0.txt" not in t and t["b4.txt"] == b"b4"
    assert c.tree("c") == before_c, "offline node changed"


def s09_changes_relay_through_third_node(c):
    c.offline("b")
    c.write("a", "relay.txt", "from A")
    c.converge("ac")
    c.offline("a")
    c.online("b")                       # A is gone; B must get A's file from C
    t = c.converge("bc")
    assert t["relay.txt"] == b"from A"
    c.online("a")
    c.converge()


def s10_three_way_conflict(c):
    c.write("a", "f.txt", "base")
    c.converge()
    c.offline("a", "b", "c")
    for n in "abc":
        c.write(n, "f.txt", f"edit by {n}")
        time.sleep(0.2)
    c.settle()
    c.online("a", "b", "c")
    t = c.converge()
    assert t["f.txt"] == b"edit by c"                                     # latest keeps name
    assert sorted(conflicts(t, "f").values()) == [b"edit by a", b"edit by b"]


def s11_identical_concurrent_creates_no_conflict(c):
    c.offline("b")
    c.write("a", "same.txt", "identical")
    c.write("b", "same.txt", "identical")
    c.settle()
    c.online("b")
    t = c.converge()
    assert t["same.txt"] == b"identical" and not conflicts(t, "same")


def s12_nested_folders_and_cleanup(c):
    c.write("a", "d1/d2/f.txt", "deep")
    t = c.converge()
    assert t["d1/d2/f.txt"] == b"deep"
    c.delete("b", "d1/d2/f.txt")
    t = c.converge()
    assert t == {}, t                                                     # no empty folders left


def s13_binary_file(c):
    blob = os.urandom(200_000)
    c.write("b", "img.bin", blob)
    assert c.converge()["img.bin"] == blob


def s14_file_vs_folder_clash(c):
    c.offline("b")
    c.write("a", "notes", "a file called notes")
    c.write("b", "notes/todo.txt", "a folder called notes")
    c.settle()
    c.online("b")
    t = c.converge()
    assert t["notes/todo.txt"] == b"a folder called notes"
    assert list(conflicts(t, "notes").values()) == [b"a file called notes"], t


def s15_recreate_after_delete(c):
    c.write("a", "r.txt", "first")
    c.converge()
    c.delete("a", "r.txt")
    c.converge()
    c.write("c", "r.txt", "second life")
    assert c.converge()["r.txt"] == b"second life"


def s16_offline_node_edits_then_deletes_while_away(c):
    c.write("a", "x.txt", "v1")
    c.converge()
    c.offline("a")
    c.write("a", "x.txt", "v2 offline")
    c.settle()
    c.delete("a", "x.txt")
    c.settle()
    c.online("a")
    assert "x.txt" not in c.converge()


def s17_chaos(c, seconds=25, seed=None):
    """Random edits/creates/deletes on all nodes while nodes flap offline,
    then everyone online: all three folders must end identical."""
    rnd = random.Random(seed)
    names = [f"k{i}.txt" for i in range(8)] + ["sub/x.txt", "sub/y.txt"]
    end = time.time() + seconds
    while time.time() < end:
        n = rnd.choice("abc")
        if rnd.random() < 0.08:
            (c.online if os.path.exists(os.path.join(c.base, f"node-{n}", "OFFLINE")) else c.offline)(n)
            continue
        rel = rnd.choice(names)
        if rnd.random() < 0.25 and c.read(n, rel) is not None:
            c.delete(n, rel)
        else:
            body = f"{n}:{rel}:{rnd.random()}".encode()
            c.write(n, rel, body)
        time.sleep(rnd.uniform(0.05, 0.4))
    c.online("a", "b", "c")
    t = c.converge(timeout=60)
    print(f"      chaos: {len(t)} entries, {sum('.conflict-' in k for k in t)} conflict copies")


def s18_stop_script_brings_everything_down(c):
    import stop
    c.write("a", "f.txt", "x")
    c.converge()
    stop.main(["--base", c.base])
    for p in c.procs:
        p.wait(timeout=10)                       # every node process has exited
    for n in "abc":
        assert not os.path.exists(os.path.join(c.base, f"node-{n}")), n
    for port in PORTS:
        assert not stop.port_in_use(port), port


SCENARIOS = [v for k, v in sorted(globals().items()) if k.startswith("s") and k[1:3].isdigit()]


def main():
    pick = sys.argv[1:]
    todo = [s for s in SCENARIOS if not pick or any(p in s.__name__ for p in pick)]
    failed = []
    for s in todo:
        c = Cluster()
        t0 = time.time()
        try:
            s(c)
            print(f"PASS  {s.__name__}  ({time.time() - t0:.1f}s)", flush=True)
        except Exception:
            failed.append(s.__name__)
            print(f"FAIL  {s.__name__}\n{traceback.format_exc()}", flush=True)
        finally:
            c.stop()
    print(f"\n{len(todo) - len(failed)}/{len(todo)} passed" + (f"; failed: {failed}" if failed else ""))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
