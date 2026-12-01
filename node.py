#!/usr/bin/env python3
"""One peer of a serverless 3-way folder sync.  Standard library only.

    python node.py --name A --root node-a --port 7001 \
        --peer B=http://127.0.0.1:7002 --peer C=http://127.0.0.1:7003

Layout per node:
    <root>/shared/            the synced folder (plain files only)
    <root>/.sync/index.json   bookkeeping: one version record per path
    <root>/CONFLICTS.log      human-readable record of every conflict
    <root>/OFFLINE            if present: send nothing, accept nothing

The rule set is described in NOTE.md.
"""
import argparse
import hashlib
import json
import os
import posixpath
import socketserver
import threading
import time
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SCAN_INTERVAL = 0.5     # seconds between local folder scans
SYNC_INTERVAL = 1.0     # seconds between pulls from peers
HTTP_TIMEOUT = 3

# Editor / OS scratch files that should never be synced.
IGNORE_NAMES = {".DS_Store", "Thumbs.db", "desktop.ini", "4913"}
IGNORE_PREFIXES = ("~$", ".#", ".~lock")
IGNORE_SUFFIXES = ("~", ".swp", ".swx", ".swo", ".tmp", ".part", ".crdownload")

# Talk to peers directly, never through an HTTP proxy from the environment.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def ignored(rel):
    return any(p in IGNORE_NAMES or p.startswith(IGNORE_PREFIXES) or p.endswith(IGNORE_SUFFIXES)
               for p in rel.split("/"))


def sha(data):
    return hashlib.sha256(data).hexdigest()


def dominates(a, b):
    """True if vector a has seen everything vector b has (a >= b in every slot)."""
    return all(a.get(k, 0) >= v for k, v in b.items())


def vmax(a, b):
    return {k: max(a.get(k, 0), b.get(k, 0)) for k in set(a) | set(b)}


def rank(e):
    """Total order used only between CONCURRENT versions:
    a live file beats a deletion, then later editedAt, then node name, then hash."""
    return (not e["deleted"], e["editedAt"], e["editedBy"], e["hash"] or "")


def conflict_name(rel, e):
    d, base = posixpath.split(rel)
    stem, ext = posixpath.splitext(base)
    return posixpath.join(d, f"{stem}.conflict-{e['editedBy']}-{e['hash'][:8]}{ext}")


def tombstone_of(e, me):
    vv = dict(e["vv"])
    vv[me] = vv.get(me, 0) + 1
    return {"vv": vv, "hash": None, "deleted": True,
            "editedAt": int(time.time() * 1000), "editedBy": me}


class FastServer(ThreadingHTTPServer):
    """ThreadingHTTPServer without the reverse-DNS lookup (socket.getfqdn) that
    HTTPServer.server_bind does; on some Macs that lookup stalls for ~30 s."""
    daemon_threads = True

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class Busy(Exception):
    """A file is locked or mid-write; try again on the next round."""


class Node:
    def __init__(self, name, root, port, peers):
        self.name, self.port, self.peers = name, port, peers
        self.root = os.path.abspath(root)
        self.shared = os.path.join(self.root, "shared")
        self.meta = os.path.join(self.root, ".sync")
        self.tmp = os.path.join(self.meta, "tmp")
        self.index_file = os.path.join(self.meta, "index.json")
        self.log_file = os.path.join(self.root, "CONFLICTS.log")
        self.marker = os.path.join(self.root, "OFFLINE")
        os.makedirs(self.shared, exist_ok=True)
        os.makedirs(self.tmp, exist_ok=True)
        self.lock = threading.RLock()     # guards index + every write into shared/
        self.pending = {}                 # rel -> hash (or "gone") seen on the previous scan
        self.index = {}
        if os.path.exists(self.index_file):
            with open(self.index_file) as f:
                self.index = json.load(f)

    # ---------- small helpers ----------
    def offline(self):
        return os.path.exists(self.marker)

    def log(self, msg, conflict=False):
        line = f"{time.strftime('%H:%M:%S')} [{self.name}] {msg}"
        print(line, flush=True)
        if conflict:
            with open(self.log_file, "a", encoding="utf-8") as f:
                f.write(line + "\n")

    def abspath(self, rel):
        return os.path.join(self.shared, *rel.split("/"))

    def read(self, rel):
        """File bytes, or None if there is no regular file at rel."""
        p = self.abspath(rel)
        if not os.path.isfile(p):
            return None
        try:
            with open(p, "rb") as f:
                return f.read()
        except FileNotFoundError:
            return None
        except OSError:
            raise Busy(rel)

    def save(self):
        tmp = os.path.join(self.tmp, "index." + uuid.uuid4().hex)
        with open(tmp, "w") as f:
            json.dump(self.index, f, indent=1, sort_keys=True)
        os.replace(tmp, self.index_file)

    def write(self, rel, data):
        """Atomic write: temp file outside shared/, then rename into place."""
        p = self.abspath(rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = os.path.join(self.tmp, uuid.uuid4().hex)
        with open(tmp, "wb") as f:
            f.write(data)
        for _ in range(20):                       # Windows: target may be open briefly
            try:
                os.replace(tmp, p)
                return
            except PermissionError:
                time.sleep(0.05)
        os.remove(tmp)
        raise Busy(rel)

    def remove(self, rel):
        p = self.abspath(rel)
        if os.path.isfile(p):
            os.remove(p)
        self.prune(rel)

    def prune(self, rel):
        """Remove folders left empty by a deletion (folders themselves are not synced)."""
        d = os.path.dirname(self.abspath(rel))
        while os.path.normcase(d) != os.path.normcase(self.shared):
            try:
                os.rmdir(d)
            except OSError:
                break
            d = os.path.dirname(d)

    def record_local(self, rel, h):
        """A person changed rel on this node: bump our own slot.  editedAt is the file's
        own modification time (when the person saved), not when we noticed."""
        old = self.index.get(rel)
        vv = dict(old["vv"]) if old else {}
        vv[self.name] = vv.get(self.name, 0) + 1
        edited = int(time.time() * 1000)
        if h is not None:
            try:
                edited = os.stat(self.abspath(rel)).st_mtime_ns // 1_000_000
            except OSError:
                pass
        self.index[rel] = {"vv": vv, "hash": h, "deleted": h is None,
                           "editedAt": edited, "editedBy": self.name}
        self.log(f"local {'delete' if h is None else 'edit'}: {rel} {vv}")

    # ---------- 1. noticing local changes ----------
    def scan(self):
        with self.lock:
            disk = {}
            for dirpath, _, files in os.walk(self.shared):
                for fn in files:
                    rel = os.path.relpath(os.path.join(dirpath, fn), self.shared).replace(os.sep, "/")
                    if ignored(rel):
                        continue
                    try:
                        data = self.read(rel)
                    except Busy:
                        disk[rel] = "busy"
                        continue
                    if data is not None:
                        disk[rel] = sha(data)
            changed = False
            for rel, h in disk.items():
                if h == "busy":
                    continue
                e = self.index.get(rel)
                if e and not e["deleted"] and e["hash"] == h:
                    self.pending.pop(rel, None)
                elif self.pending.get(rel) == h:      # same new content on two scans: settled
                    self.record_local(rel, h)
                    self.pending.pop(rel)
                    changed = True
                else:
                    self.pending[rel] = h
            for rel, e in list(self.index.items()):
                if e["deleted"] or rel in disk:
                    continue
                if self.pending.get(rel) == "gone":   # missing on two scans: deleted
                    self.record_local(rel, None)
                    self.pending.pop(rel)
                    self.prune(rel)
                    changed = True
                else:
                    self.pending[rel] = "gone"
            for rel in list(self.pending):
                gone_ok = self.pending[rel] == "gone" and rel in self.index and not self.index[rel]["deleted"]
                if rel not in disk and not gone_ok:
                    self.pending.pop(rel)
            if changed:
                self.save()

    # ---------- 2. pulling from peers ----------
    def http_get(self, url):
        if self.offline():
            raise ConnectionError("offline")
        with _OPENER.open(url, timeout=HTTP_TIMEOUT) as r:
            data = r.read()
        if self.offline():                       # went offline mid-request: accept nothing
            raise ConnectionError("offline")
        return data

    def fetch(self, url, rel, h):
        try:
            data = self.http_get(f"{url}/file?path={urllib.parse.quote(rel)}")
        except Exception:
            return None
        return data if sha(data) == h else None

    def sync_with(self, url):
        try:
            remote = json.loads(self.http_get(url + "/index"))
        except Exception:
            return
        for rel, r in sorted(remote.items()):
            if self.offline():
                return
            try:
                self.reconcile(rel, r, url)
            except Busy:
                pass

    @staticmethod
    def decide(l, r):
        """Pure function: what to do when we hold version l and a peer holds r."""
        if l is None:
            return {"result": r, "write": not r["deleted"], "delete": False, "copy": None, "note": None}
        if dominates(l["vv"], r["vv"]):
            return None                                         # we already have it (or newer)
        if dominates(r["vv"], l["vv"]):
            return {"result": r, "write": not r["deleted"], "delete": r["deleted"], "copy": None, "note": None}
        # Concurrent: each side has an edit the other never saw.
        win, lose = (l, r) if rank(l) >= rank(r) else (r, l)
        result = dict(win, vv=vmax(l["vv"], r["vv"]))           # resolving is NOT a new edit
        same = (l["deleted"] and r["deleted"]) or (not l["deleted"] and l["hash"] == r["hash"])
        if same:
            return {"result": result, "write": False, "delete": False, "copy": None, "note": None}
        plan = {"result": result, "write": win is r, "delete": False, "copy": None}
        if lose["deleted"]:
            plan["note"] = (f"edit by {win['editedBy']} kept; concurrent delete by "
                            f"{lose['editedBy']} overridden")
        else:
            plan["copy"] = (lose, "l" if lose is l else "r")
            plan["note"] = (f"concurrent edits by {win['editedBy']} and {lose['editedBy']}; "
                            f"{win['editedBy']}'s version keeps the name")
        return plan

    def reconcile(self, rel, r, url):
        with self.lock:
            l = self.index.get(rel)
        plan = self.decide(l, r)
        if plan is None:
            return
        need_remote = plan["write"] or (plan["copy"] is not None and plan["copy"][1] == "r")
        data = self.fetch(url, rel, r["hash"]) if need_remote else None   # network: no lock held
        if need_remote and data is None:
            return
        with self.lock:
            if self.index.get(rel) != l:
                return                       # index moved on meanwhile; next round re-decides
            # Guard: did the person change this file since our last scan?
            local = self.read(rel)
            disk_h = sha(local) if local is not None else None
            idx_h = None if (l is None or l["deleted"]) else l["hash"]
            if disk_h != idx_h:
                self.record_local(rel, disk_h)      # their edit now counts; re-decided next round
                self.pending.pop(rel, None)
                self.save()
                return
            if plan["copy"]:
                lose, src = plan["copy"]
                self.place_copy(rel, lose, local if src == "l" else data)
            if plan["write"]:
                self.place(rel, data, plan["result"])
            else:
                if plan["delete"]:
                    self.remove(rel)
                self.index[rel] = plan["result"]
            self.pending.pop(rel, None)
            self.save()
            if l is None and ".conflict-" in rel and not r["deleted"]:
                self.log(f"CONFLICT copy {rel} received (another node resolved a conflict)",
                         conflict=True)
            if plan["note"]:
                self.log(f"CONFLICT {rel}: {plan['note']}", conflict=True)

    def place_copy(self, rel, lose, data):
        """Keep the losing version beside the file.  The name and record are derived only
        from the losing version, so every node that resolves this conflict makes the
        identical copy and the copies merge silently."""
        cpath = conflict_name(rel, lose)
        cur = self.index.get(cpath)
        if cur and dominates(cur["vv"], lose["vv"]):
            return                           # already made (or since edited/deleted by a person)
        self.write(cpath, data)
        self.index[cpath] = dict(lose, vv=vmax(cur["vv"], lose["vv"]) if cur else dict(lose["vv"]))

    def place(self, rel, data, entry):
        """Write a live file, resolving file/folder clashes: the folder always wins and
        the file is kept under its conflict name."""
        if os.path.isdir(self.abspath(rel)):
            self.place_copy(rel, entry, data)
            self.index[rel] = tombstone_of(entry, self.name)
            self.log(f"CONFLICT {rel}: is a folder here; file kept as {conflict_name(rel, entry)}",
                     conflict=True)
            return
        parts = rel.split("/")
        for i in range(1, len(parts)):
            anc = "/".join(parts[:i])
            if os.path.isfile(self.abspath(anc)):
                content = self.read(anc)
                e = self.index.get(anc)
                if not e or e["deleted"] or e["hash"] != sha(content):
                    self.record_local(anc, sha(content))
                    e = self.index[anc]
                os.remove(self.abspath(anc))
                self.place_copy(anc, e, content)
                self.index[anc] = tombstone_of(e, self.name)
                self.log(f"CONFLICT {anc}: became a folder elsewhere; file kept as "
                         f"{conflict_name(anc, e)}", conflict=True)
        self.write(rel, data)
        self.index[rel] = entry

    # ---------- run ----------
    def loop(self, fn, interval):
        while True:
            try:
                fn()
            except Exception as ex:          # keep the node alive; log and retry
                self.log(f"error in {fn.__name__}: {ex!r}")
            time.sleep(interval)

    def sync_all(self):
        for url in self.peers.values():
            if not self.offline():
                self.sync_with(url)

    def serve(self):
        node = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, code, body=b"", ctype="application/octet-stream"):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if node.offline():
                    return self.reply(503)
                u = urllib.parse.urlparse(self.path)
                if u.path == "/index":
                    with node.lock:
                        body = json.dumps(node.index).encode()
                    return self.reply(200, body, "application/json")
                if u.path == "/file":
                    rel = urllib.parse.parse_qs(u.query).get("path", [""])[0]
                    if ".." in rel.split("/"):
                        return self.reply(400)
                    with node.lock:
                        e = node.index.get(rel)
                        try:
                            data = node.read(rel) if e and not e["deleted"] else None
                        except Busy:
                            data = None
                    if data is None or sha(data) != e["hash"]:
                        return self.reply(404)
                    return self.reply(200, data)
                return self.reply(404)

        srv = FastServer(("127.0.0.1", self.port), Handler)
        with open(os.path.join(self.root, "node.pid"), "w") as f:     # read by stop.py
            json.dump({"pid": os.getpid(), "port": self.port}, f)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        threading.Thread(target=self.loop, args=(self.scan, SCAN_INTERVAL), daemon=True).start()
        self.log(f"serving {self.shared} on :{self.port}, peers {self.peers}")
        self.loop(self.sync_all, SYNC_INTERVAL)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--root", required=True)
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--peer", action="append", default=[], help="NAME=http://host:port")
    a = ap.parse_args()
    peers = dict(p.split("=", 1) for p in a.peer)
    Node(a.name, a.root, a.port, peers).serve()


if __name__ == "__main__":
    main()
