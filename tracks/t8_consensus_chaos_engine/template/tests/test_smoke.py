import unittest

from sim.cluster import SimulatedCluster
from sim.types import ClientReadReq, ClientWriteReq
from src.raft_node import RaftNode


class SmokeTest(unittest.TestCase):
    def setUp(self):
        self.c = SimulatedCluster(["A", "B", "C"], 42, RaftNode)
        self.c.tick(100)
        self.assertEqual(len(self.c.leaders()), 1)
        self.leader = self.c.leaders()[0]

    def request(self, req):
        send = self.c.submit_read if isinstance(req, ClientReadReq) else self.c.submit_write
        send(self.leader, req)
        self.c.tick(12)
        replies = [r.response for r in self.c.replies if r.response.request_id == req.request_id]
        self.assertEqual(len(replies), 1)
        self.assertTrue(replies[0].ok)
        return replies[0]

    def test_election(self):
        self.assertGreaterEqual(self.c.state(self.leader)["commit_index"], 1)
        self.c.tick(60)
        self.assertEqual(self.c.leaders(), [self.leader])

    def test_put_get_cas(self):
        self.assertTrue(self.request(ClientWriteReq("w", "c", 1, "PUT", "x", "a")).applied)
        self.assertEqual(self.request(ClientReadReq("r", "x")).value, "a")
        self.assertTrue(self.request(ClientWriteReq("s", "c", 2, "CAS", "x", "b", "a")).applied)
        self.assertFalse(self.request(ClientWriteReq("f", "c", 3, "CAS", "x", "c", "a")).applied)
        self.assertEqual(self.request(ClientReadReq("after", "x")).value, "b")

    def test_restart(self):
        self.request(ClientWriteReq("w", "c", 1, "PUT", "x", "durable"))
        for i in self.c.ids:
            self.c.crash(i)
        for i in self.c.ids:
            self.c.restart(i)
        self.c.tick(120)
        self.leader, = self.c.leaders()
        self.assertEqual(self.request(ClientReadReq("r", "x")).value, "durable")

    def test_partition_heal(self):
        others = set(self.c.ids) - {self.leader}
        self.c.network.partition([self.leader], others)
        self.c.tick(120)
        self.leader, = others.intersection(self.c.leaders())
        self.request(ClientWriteReq("w", "c", 1, "PUT", "x", "new"))
        self.c.network.heal_all()
        self.c.tick(100)
        self.leader, = self.c.leaders()
        self.assertEqual(self.request(ClientReadReq("r", "x")).value, "new")
