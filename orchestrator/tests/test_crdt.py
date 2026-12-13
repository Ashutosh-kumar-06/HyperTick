"""Tests for CRDT merge semantics."""

import unittest

from swarm_orchestrator.broker.crdt_state import GCounter, LWWRegister, ORSet


class CRDTMergeTests(unittest.TestCase):
    def test_lww_register_merge(self):
        a = LWWRegister("old", 1.0, "node-a")
        b = LWWRegister("new", 2.0, "node-b")
        self.assertEqual(a.merge(b).value, "new")

    def test_lww_ties_use_stable_node_id_order(self):
        a = LWWRegister("a", 1.0, "node-a")
        b = LWWRegister("b", 1.0, "node-b")
        self.assertEqual(a.merge(b).value, "b")

    def test_or_set_merge(self):
        left = ORSet()
        uid = left.add({"status": "coded"})
        right = ORSet()
        right.elements[uid] = left.elements[uid]
        self.assertEqual(len(left.merge(right).values()), 1)

    def test_or_set_tombstone_removes_observed_element(self):
        left = ORSet()
        uid = left.add({"status": "coded"})
        right = ORSet(tombstones={uid})
        self.assertEqual(left.merge(right).values(), [])

    def test_gcounter_merge(self):
        a = GCounter({"node-a": 3})
        b = GCounter({"node-b": 2, "node-a": 5})
        self.assertEqual(a.merge(b).value(), 7)


if __name__ == "__main__":
    unittest.main()
