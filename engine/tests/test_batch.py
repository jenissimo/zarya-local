# SPDX-License-Identifier: Apache-2.0
from queue import Queue
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ze.batch import Request, Scheduler


class Library:
    def __init__(self):
        self.live = {}
        self.steps = []
        self.released = []
        self.faulty = set()

    def qe_set_concurrent(self, handle, enabled):
        assert enabled == 1

    def ze_glimmer_start_isolated(self, handle, ids, n, *sampling):
        slot = next(i for i in range(2) if i not in self.live)
        self.live[slot] = (ids[0], sampling)
        return slot

    def qe_prefill_multi(self, handle, slots, n, budget, ready):
        for i in range(n):
            ready[i] = 1
        return n

    def qe_start_finish_slot(self, handle, slot):
        return self.live[slot][0]

    def qe_last_reused(self, handle):
        return 0

    def qe_set_limit(self, handle, slot, remaining):
        assert 0 < remaining

    def qe_step_batch(self, handle, slots, n, output, counts):
        self.steps.append(tuple(slots))
        for i, slot in enumerate(slots):
            counts[i] = 1
            output[i * 64] = self.live[slot][0] + 1

    def qe_draft_stats(self, handle, slot, values):
        pass

    def qe_slot_fault(self, handle, slot, buf, size):
        return slot in self.faulty

    def qe_release(self, handle, slot):
        self.released.append(self.live.pop(slot)[0])


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.lib = Library()
        engine = SimpleNamespace(cfg=SimpleNamespace(slots=2, model=None), lib=self.lib,
                                 h=object(), check=lambda: None)
        with patch("ze.batch.bind"), patch("ze.batch.Glimmer"):
            self.scheduler = Scheduler(engine, object())
        self.addCleanup(self.scheduler.close)

    def request(self, token):
        job = Request([token], 2, (0., 1., 1, 0., token), (0., 0.), batches=Queue(maxsize=1))
        self.scheduler.submit(job)
        return job

    def test_backpressure_cancellation_and_slot_reuse(self):
        slow, fast = self.request(10), self.request(20)
        self.scheduler.tick()
        self.assertEqual(self.lib.live[0][1][-1], 10)
        self.assertEqual(self.lib.live[1][1][-1], 20)
        self.assertEqual(fast.batches.get_nowait(), [20])
        self.scheduler.tick()
        self.assertEqual(self.lib.steps, [(1,)])
        self.assertEqual(fast.batches.get_nowait(), [21])
        self.assertEqual(fast.info["finish"], "length")
        self.assertFalse(slow.done.is_set())

        slow.cancel.set()
        cancelled = self.request(25)
        cancelled.cancel.set()
        successor = self.request(30)
        self.scheduler.tick()
        self.assertEqual(successor.slot, slow.slot)
        self.assertEqual(slow.batches.get_nowait(), [10])
        self.assertTrue(slow.batches.empty())
        self.assertEqual(cancelled.info["finish"], "cancelled")
        self.assertIsNone(cancelled.slot)
        self.assertEqual(successor.batches.get_nowait(), [30])
        self.scheduler.tick()
        self.assertEqual(successor.batches.get_nowait(), [31])
        self.assertEqual(self.lib.released, [20, 10, 30])

    def test_native_fault_only_finishes_its_request(self):
        broken, healthy = self.request(10), self.request(20)
        self.scheduler.tick()
        for job in (broken, healthy):
            job.batches.get_nowait()
        self.lib.faulty.add(broken.slot)
        self.scheduler.tick()
        self.assertEqual(broken.info["finish"], "error")
        self.assertTrue(broken.batches.empty())
        self.assertEqual(healthy.info["finish"], "length")
        self.assertEqual(healthy.batches.get_nowait(), [21])
