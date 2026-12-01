# Folder sync without a server

![CI](https://github.com/sumangit4u/distributed_file_system/actions/workflows/ci.yml/badge.svg)

Three peers keep `node-a/shared`, `node-b/shared` and `node-c/shared` identical, talking directly over HTTP. Python 3.10+, standard library only.

```
python run.py                  # starts A:7001, B:7002, C:7003 (Ctrl+C stops)
python stop.py                 # from another terminal: stops all nodes and deletes node-a/b/c
python stop.py --keep-folders  # stops the nodes but keeps their folders
```

- **Take a node offline:** create `node-b/OFFLINE`. Delete it to bring the node back.
- **Conflicts:** a conflict creates `name.conflict-<node>-<hash>.ext` beside the file and a line in `node-x/CONFLICTS.log`.
- **Bookkeeping:** each node's records live in `node-x/.sync/`, outside the shared folder.
- **The rules:** see [NOTE.md](NOTE.md).

## Tests

```
python -m unittest test_rules -v     # 16 unit tests of the conflict rules (instant)
python test_scenarios.py             # all 18 end-to-end scenarios (~2.5 min)
python test_scenarios.py conflict    # only scenarios whose name matches
```

CI (GitHub Actions) runs the unit tests on Python 3.11 and 3.13, then the scenarios on Linux, Windows and macOS.

Each scenario starts a fresh 3-node cluster in a temp folder (ports 7101-7103). The scenarios cover:
- create, edit and delete propagation
- offline catch-up in both directions
- concurrent edits, edit vs delete, and a three-way conflict
- a stale node returning after a delete
- one node left offline, and relaying changes through the third node
- identical concurrent creates and nested folders
- binary files and a file/folder name clash
- a randomized chaos run with nodes dropping off and coming back

| File | Purpose |
|---|---|
| `node.py` | One peer: scanner, HTTP server, sync loop, conflict rules |
| `run.py` | Starts the three nodes |
| `stop.py` | Stops all nodes and deletes their folders |
| `test_rules.py` | Unit tests for the conflict rules |
| `test_scenarios.py` | End-to-end scenarios |
| `.github/workflows/ci.yml` | CI pipeline |
| `NOTE.md` | Answers to the four questions |
