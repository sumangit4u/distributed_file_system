# Folder sync without a server: design note

Every node keeps a record per file path: the content hash, a **version vector** `[A, B, C]`, and who saved it when. The vector counts the edits from each node that this version already includes. Saving or deleting a file on node X adds 1 to X's slot, and a deletion is stored as a version too (a *tombstone*). Nodes pull each other's records every second and reconcile them path by path, using the rule below.

## 1. The rule, applied by hand

Take the two versions of one path and compare their vectors slot by slot.

1. **One vector is ≥ the other in every slot.** That version has already seen the other one, so it wins outright. This is the normal case and isn't a conflict.
2. **Otherwise the edits are concurrent:** each side has an edit the other never saw.
   - **a. Same content, or both deleted:** there's no conflict. Keep it.
   - **b. One side deleted and the other edited:** the **edit wins** and the file stays. The deletion is logged as overridden.
   - **c. Two different edits:** the version **saved later** keeps the filename. "Later" means the file's modification time; ties go to the higher node letter, then the higher hash. The other version is kept beside it as `name.conflict-<node>-<first 8 hash chars>.ext`.
3. **The result's vector is the slot-by-slot maximum of the two.** Resolving a conflict isn't a new edit, so every node that resolves it reaches the identical result, in any order.
4. **A file and a folder share a name:** the folder wins, and the file is kept under its conflict name.

*Example.* Both nodes start at `doc.txt [1,0,0]`. B is offline and saves at 10:05, giving `[1,1,0]`. A saves at 10:02, giving `[2,0,0]`. Neither vector is ≥ the other, so the edits are concurrent and rule 2c applies. B's later save keeps `doc.txt` with vector `[2,1,0]`, and A's text becomes `doc.conflict-A-3f9a1c02.txt`.

Binary files follow exactly the same rule: they're never merged, and concurrent edits produce a conflict copy.

## 2. What it can't resolve on its own

- **Two different edits to one file:** content is never merged, so the person must combine the versions by hand. Both are kept, and nothing is overwritten.
- **Edit vs delete:** the system makes a decision (the edit wins), but it can be the wrong one for the person who deleted. The requirement  to lose nothing is ranked above the requirement - deleted stays deleted.

**How people are told:** the conflict copy appears in the folder on every node. Each node's `CONFLICTS.log`, which sits next to `shared/`, records it, including on nodes that only received the copy. It's also printed on the console.

## 3. Assumptions

- Processes are never killed; the record and the file on disk aren't updated together as one step.
- There are exactly three nodes with unique, stable names, and their addresses are given at startup.
- Clocks are roughly right. A wrong clock only changes which version keeps the name, never whether a version is kept.
- Files are small enough to hash every 0.5 s and hold in memory.
- A file is saved once it has stayed unchanged for about 1 s, so a very slow save may sync briefly half-written; the full version follows.
- Names don't differ only by upper/lower case, or the filesystem is case-sensitive.
- The network may drop any request at any time. Syncing is a repeated, idempotent pull, so a failed round is simply retried, and a node that stays offline doesn't block the other two.

## 4. Not handled, and why

- **The last-millisecond race:** before replacing a file, the node rereads it and turns any unrecorded edit into a conflict instead. A save landing in the milliseconds between that check and the rename can still be overwritten. Closing that window needs OS file locks, which editors don't respect. It's the one known way the requirement to lose nothing can break. To fix this, I would move the old file aside with a rename instead of overwriting it, put the new version in place, then hash the moved-aside copy. If it holds an edit the index doesn't know about, restore it as a conflict copy. That shrinks the gap to the instant between two renames. Closing it completely needs mandatory file locks and most editors don't expect.
- **Merging text:** conflict copies are predictable and never wrong. A merge was out of scope for the budget. To fix it - store every version's content, so the common ancestor of two edits is available, and run a three-way merge. A clean merge becomes the new version; overlapping changes still get a conflict copy. The merge must produce identical bytes on every node, so the results merge silently.
- **Renames:** a rename is a delete plus a create. A rename on one node while the file is edited on another leaves two files; nothing is lost. To fix this I would record a same-hash file vanishing and appearing within one scan is as a move. A concurrent edit to the old name then follows the file to its new name.
- **Empty folders:** only files are synced. Folders emptied by a deletion are removed everywhere. To fix this I would track folders in the index with their own vectors and tombstones. "The edit wins" applies to them too.
- **Cleaning up tombstones:** A node can stay offline forever, so there's never a moment when all nodes are known to have seen a deletion. Tombstones are tiny and kept forever. To handle this I would ensure each node publishes how far it has caught up, and a tombstone is dropped once every node has seen it. An operator command removes a node that never returns.
- **Out of scope per the brief:** symlinks, permissions, large files, security, discovery and crash recovery.
- **OS Dependency:** I have only tested in LINUX and Windows. No mac system.
