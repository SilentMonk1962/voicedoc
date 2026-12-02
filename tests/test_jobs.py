import unittest

from voicedoc import jobs
from tests.helpers import make_cfg, TmpTestCase


class BackoffTests(unittest.TestCase):
    def test_schedule_doubles_then_caps(self):
        got = [jobs.backoff_minutes(n, 2, 360) for n in range(1, 11)]
        self.assertEqual(got, [2, 4, 8, 16, 32, 64, 128, 256, 360, 360])


class QueueTests(TmpTestCase):
    def new(self, **kw):
        cfg = make_cfg(self.tmp, **kw)
        d, job = jobs.create_job(cfg, source="hotkey", doc_mode="dictation", recording_mode="mic",
                                 files={"mic": "mic.wav", "sys": None, "input": None})
        return cfg, d, job

    def test_create_load_roundtrip_and_list(self):
        cfg, d, job = self.new()
        self.assertEqual(jobs.load(d)["id"], job["id"])
        self.assertEqual([j["id"] for _, j in jobs.list_jobs(cfg)], [job["id"]])
        self.assertTrue(jobs.is_due(job))

    def test_transient_failure_schedules_backoff(self):
        cfg, d, job = self.new()
        jobs.record_failure(cfg, job, "HTTP 503", permanent=False, now=1000.0)
        self.assertEqual((job["status"], job["attempts"], job["next_attempt_epoch"]), ("queued", 1, 1000 + 120))
        jobs.record_failure(cfg, job, "HTTP 503", permanent=False, now=2000.0)
        self.assertEqual(job["next_attempt_epoch"], 2000 + 240)
        self.assertFalse(jobs.is_due(job, now=2100))
        self.assertTrue(jobs.is_due(job, now=2240))

    def test_permanent_blocks_and_is_never_due(self):
        cfg, d, job = self.new()
        jobs.record_failure(cfg, job, "HTTP 401", permanent=True, now=1.0)
        self.assertEqual(job["status"], jobs.BLOCKED)
        self.assertFalse(jobs.is_due(job, now=1e12))

    def test_max_attempts_exhausts(self):
        cfg, d, job = self.new(MAX_ATTEMPTS="3")
        for _ in range(3):
            jobs.record_failure(cfg, job, "net", permanent=False, now=1.0)
        self.assertEqual(job["status"], jobs.EXHAUSTED)

    def test_force_ready_unblocks_and_resets(self):
        cfg, d, job = self.new()
        jobs.record_failure(cfg, job, "HTTP 402", permanent=True)
        jobs.force_ready(job)
        self.assertEqual((job["status"], job["attempts"], job["next_attempt_epoch"]), ("queued", 0, 0))
        jobs.record_success(job)
        jobs.force_ready(job)                      # done jobs stay done
        self.assertEqual(job["status"], jobs.DONE)


if __name__ == "__main__":
    unittest.main()
