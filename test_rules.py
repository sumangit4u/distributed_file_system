#!/usr/bin/env python3
"""Fast unit tests for the conflict rules (no processes, no network).

    python -m unittest test_rules -v
"""
import itertools
import unittest

from node import Node, conflict_name, dominates, ignored, rank, vmax


def v(vv, h="h1", deleted=False, at=1000, by="A"):
    return {"vv": vv, "hash": None if deleted else h, "deleted": deleted, "editedAt": at, "editedBy": by}


class VectorTests(unittest.TestCase):
    def test_dominates_slot_by_slot(self):
        self.assertTrue(dominates({"A": 3, "B": 2}, {"A": 3, "B": 1}))
        self.assertFalse(dominates({"A": 3, "B": 1}, {"A": 1, "B": 2}))   # concurrent
        self.assertFalse(dominates({"A": 1, "B": 2}, {"A": 3, "B": 1}))
        self.assertTrue(dominates({"A": 1}, {}))
        self.assertTrue(dominates({"A": 1, "B": 0}, {"A": 1}))            # missing slot = 0

    def test_bigger_count_is_not_newer(self):
        # A edited more, but B's version has seen all of A's edits plus one more.
        self.assertTrue(dominates({"A": 3, "B": 2}, {"A": 3, "B": 1}))

    def test_vmax(self):
        self.assertEqual(vmax({"A": 3, "B": 1}, {"A": 1, "B": 2, "C": 1}), {"A": 3, "B": 2, "C": 1})


class DecideTests(unittest.TestCase):
    def test_unknown_path_is_taken(self):
        p = Node.decide(None, v({"B": 1}))
        self.assertTrue(p["write"])
        self.assertFalse(Node.decide(None, v({"B": 1}, deleted=True))["write"])

    def test_equal_or_older_remote_is_ignored(self):
        self.assertIsNone(Node.decide(v({"A": 2}), v({"A": 2})))
        self.assertIsNone(Node.decide(v({"A": 2, "B": 1}), v({"A": 1})))

    def test_newer_remote_wins_outright(self):
        p = Node.decide(v({"A": 1}), v({"A": 1, "B": 1}, h="h2", by="B"))
        self.assertTrue(p["write"])
        self.assertIsNone(p["copy"])
        self.assertIsNone(p["note"])

    def test_newer_remote_delete_is_applied(self):
        p = Node.decide(v({"A": 1}), v({"A": 1, "B": 1}, deleted=True, by="B"))
        self.assertTrue(p["delete"])

    def test_concurrent_identical_content_merges_silently(self):
        p = Node.decide(v({"A": 1}, h="same"), v({"B": 1}, h="same", by="B"))
        self.assertEqual(p["result"]["vv"], {"A": 1, "B": 1})
        self.assertFalse(p["write"])
        self.assertIsNone(p["copy"])

    def test_concurrent_deletes_merge_silently(self):
        p = Node.decide(v({"A": 2}, deleted=True), v({"A": 1, "B": 1}, deleted=True, by="B"))
        self.assertIsNone(p["copy"])
        self.assertTrue(p["result"]["deleted"])

    def test_concurrent_edits_later_wins_loser_copied(self):
        local = v({"A": 2}, h="aaaaaaaa11", at=1000, by="A")
        remote = v({"A": 1, "B": 1}, h="bbbbbbbb22", at=2000, by="B")
        p = Node.decide(local, remote)
        self.assertTrue(p["write"])                          # remote is later
        self.assertEqual(p["result"]["hash"], "bbbbbbbb22")
        self.assertEqual(p["result"]["vv"], {"A": 2, "B": 1})
        self.assertIs(p["copy"][0], local)                   # local kept as conflict copy

    def test_edit_beats_concurrent_delete_even_if_older(self):
        p = Node.decide(v({"A": 2}, deleted=True, at=9999), v({"A": 1, "B": 1}, at=1, by="B"))
        self.assertTrue(p["write"])
        self.assertIsNone(p["copy"])
        self.assertIn("overridden", p["note"])

    def test_resolution_is_symmetric(self):
        """Both sides of a conflict must reach the identical record."""
        x = v({"A": 2}, h="x" * 10, at=1000, by="A")
        y = v({"A": 1, "B": 1}, h="y" * 10, at=2000, by="B")
        self.assertEqual(Node.decide(x, y)["result"], Node.decide(y, x)["result"])

    def test_three_way_resolution_is_order_independent(self):
        a = v({"A": 2}, h="a" * 10, at=1000, by="A")
        b = v({"A": 1, "B": 1}, h="b" * 10, at=3000, by="B")
        c = v({"A": 1, "C": 1}, h="c" * 10, at=2000, by="C")
        results = set()
        for first, second, third in itertools.permutations([a, b, c]):
            r = Node.decide(first, second)["result"]
            r = Node.decide(r, third)["result"]
            results.add((r["hash"], tuple(sorted(r["vv"].items()))))
        self.assertEqual(results, {("b" * 10, (("A", 2), ("B", 1), ("C", 1)))})


class NamingTests(unittest.TestCase):
    def test_rank_tie_breaks(self):
        self.assertGreater(rank(v({}, at=5, by="A")), rank(v({}, deleted=True, at=9, by="C")))
        self.assertGreater(rank(v({}, at=5, by="B")), rank(v({}, at=5, by="A")))

    def test_conflict_name(self):
        e = v({}, h="3f9a1c02deadbeef", by="A")
        self.assertEqual(conflict_name("doc.txt", e), "doc.conflict-A-3f9a1c02.txt")
        self.assertEqual(conflict_name("sub/Makefile", e), "sub/Makefile.conflict-A-3f9a1c02")

    def test_ignored(self):
        for name in [".doc.txt.swp", "x~", "~$report.docx", "sub/.DS_Store", "4913"]:
            self.assertTrue(ignored(name), name)
        for name in ["doc.txt", "sub/notes.md", "a.conflict-B-12345678.txt"]:
            self.assertFalse(ignored(name), name)


if __name__ == "__main__":
    unittest.main()
