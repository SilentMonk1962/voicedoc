"""End-to-end pipeline with fake providers and REAL ffmpeg."""
import time
import unittest
from unittest import mock

from voicedoc import cli, jobs
from voicedoc.errors import PermanentError, TransientError
from voicedoc.logs import Logger
from voicedoc.pipeline import Pipeline, sweep_retention
from tests.helpers import FakeFormatter, FakeTranscriber, TmpTestCase, gen_audio, make_cfg


class PipelineBase(TmpTestCase):
    def setup_job(self, seconds=6, files=("mic",), **cfg_over):
        self.cfg = make_cfg(self.tmp, **cfg_over)
        self.log = Logger(self.cfg.logs_dir)
        d = self.cfg.recordings_dir / "20261202-112700"
        d.mkdir(parents=True)
        fmap = {"mic": None, "sys": None, "input": None}
        if "mic" in files:
            gen_audio(d / "mic.wav", seconds)
            fmap["mic"] = "mic.wav"
        if "sys" in files:
            gen_audio(d / "system.m4a", seconds, 300)
            fmap["sys"] = "system.m4a"
        self.dir, self.job = jobs.create_job(
            self.cfg, source="hotkey", doc_mode="meeting" if "sys" in files else "dictation",
            recording_mode="mic+system" if "sys" in files else "mic", files=fmap,
            signals="teams(window=x)", job_id="20261202-112700")
        self.tr, self.fm = FakeTranscriber(), FakeFormatter()
        return self.pipe()

    def pipe(self):
        return Pipeline(self.cfg, self.log, self.tr, self.fm)

    def outputs(self):
        return sorted((self.cfg.transcripts_dir).rglob("*.*"))


class HappyPathTests(PipelineBase):
    def test_single_part(self):
        p = self.setup_job(6)
        job = p.process(self.dir, open_after=False)
        self.assertEqual(job["status"], jobs.DONE)
        outs = self.outputs()
        self.assertEqual([o.suffix for o in outs], [".md", ".txt"])
        for o in outs:                                       # TRANSCRIPTS_DIR/YYYY/MM/
            self.assertRegex(str(o.parent.relative_to(self.cfg.transcripts_dir)), r"^\d{4}/\d{2}$")
        md = outs[0].read_text()
        self.assertTrue(md.startswith("---\n"))
        self.assertIn('title: "Weekly Sync"', md)
        self.assertIn('type: "dictation"', md)
        self.assertIn("# Weekly Sync", md)
        txt = outs[1].read_text()
        self.assertIn("part 1 of 1", txt)
        self.assertIn("[00:00:00] Speaker 1: Hello from part_000.", txt)
        self.assertEqual(len(self.fm.calls), 1)
        self.assertIn("Infer the document type", self.fm.calls[0][0])   # dictation prompt used

    def test_usage_log_has_both_stages(self):
        p = self.setup_job(6)
        p.process(self.dir, open_after=False)
        lines = (self.cfg.logs_dir / "usage.log").read_text().splitlines()
        self.assertTrue(lines[0].startswith("#time\tjob\tstage"))
        rows = [l.split("\t") for l in lines[1:]]
        self.assertEqual([r[2] for r in rows], ["transcribe", "format"])
        self.assertEqual(len(rows[0]), 10)
        self.assertAlmostEqual(float(rows[0][8]), 6 / 60 * 0.0035, places=5)   # estimated from .env price
        self.assertEqual(rows[1][8], "0.001000")                              # real usage.cost wins
        self.assertEqual(rows[1][9], "0.0880")                                # INR = USD * 88

    def test_cost_totals_in_job_frontmatter_and_notification(self):
        p = self.setup_job(6)
        job = p.process(self.dir, open_after=False)
        stt = 6 / 60 * 0.0035
        self.assertAlmostEqual(job["cost"]["usd"], stt + 0.001, places=4)   # mp3 adds a few ms
        self.assertEqual((job["cost"]["tokens_in"], job["cost"]["tokens_out"]), (100, 50))
        md = [o for o in self.outputs() if o.suffix == ".md"][0].read_text()
        self.assertIn("cost_usd: %s" % round(job["cost"]["usd"], 5), md)
        self.assertIn("formatter_tokens_out: 50", md)
        self.assertIn("cost Rs", self.log.app_path.read_text())

    def test_multi_part_split_offsets_and_boundaries(self):
        p = self.setup_job(25, CHUNK_MINUTES="0.15")   # 9 s chunks
        p.process(self.dir, open_after=False)
        self.assertEqual(len(self.tr.calls), 3)
        user = self.fm.calls[0][1]
        self.assertIn("PART 3 of 3", user)
        self.assertRegex(user, r"=== PART 2 of 3 \(starts at 00:00:0[89]")
        txt = [o for o in self.outputs() if o.suffix == ".txt"][0].read_text()
        self.assertIn("part 3 of 3", txt)

    def test_mic_plus_system_mixes_and_uses_meeting_prompt(self):
        p = self.setup_job(6, files=("mic", "sys"))
        job = p.process(self.dir, open_after=False)
        self.assertEqual(job["status"], jobs.DONE)
        self.assertIn("## Action items", self.fm.calls[0][0])
        md = [o for o in self.outputs() if o.suffix == ".md"][0].read_text()
        self.assertIn('recording: "mic+system"', md)
        self.assertIn('teams_signal: "teams(window=x)"', md)

    def test_corrupt_system_file_falls_back_to_mic(self):
        p = self.setup_job(6, files=("mic", "sys"))
        (self.dir / "system.m4a").write_bytes(b"not audio" * 100)
        job = p.process(self.dir, open_after=False)
        self.assertEqual(job["status"], jobs.DONE)
        self.assertIn("mix_failed_trying_single", self.log.app_path.read_text())

    def test_truncated_formatter_appends_raw_transcript(self):
        p = self.setup_job(6)
        self.fm.finish_reason = "length"
        p.process(self.dir, open_after=False)
        md = [o for o in self.outputs() if o.suffix == ".md"][0].read_text()
        self.assertIn("formatter output was truncated", md)
        self.assertIn("Hello from part_000", md)

    def test_silence_finishes_without_paying_formatter(self):
        p = self.setup_job(6)
        self.tr.empty = True
        job = p.process(self.dir, open_after=False)
        self.assertEqual(job["status"], jobs.DONE)
        self.assertTrue(job["empty"])
        self.assertEqual(self.fm.calls, [])
        self.assertEqual(self.outputs(), [])
        self.assertTrue((self.dir / "mic.wav").exists())               # silent audio kept

    def test_output_formats_configurable(self):
        p = self.setup_job(6, OUTPUT_FORMATS="md")
        p.process(self.dir, open_after=False)
        self.assertEqual([o.suffix for o in self.outputs()], [".md"])


class RetentionTests(PipelineBase):
    def audio_left(self):
        return [f for f in self.dir.rglob("*") if f.suffix in (".wav", ".mp3", ".m4a")]

    def test_delete(self):
        p = self.setup_job(6, AUDIO_RETENTION="delete")
        p.process(self.dir, open_after=False)
        self.assertEqual(self.audio_left(), [])
        self.assertTrue((self.dir / "job.json").exists())          # job record + transcript cache stay
        self.assertTrue((self.dir / "transcripts" / "part_000.json").exists())

    def test_keep(self):
        p = self.setup_job(6, AUDIO_RETENTION="keep")
        p.process(self.dir, open_after=False)
        self.assertTrue(self.audio_left())

    def test_days_then_sweep(self):
        p = self.setup_job(6, AUDIO_RETENTION="days:7")
        job = p.process(self.dir, open_after=False)
        self.assertTrue(self.audio_left())
        self.assertAlmostEqual(job["audio_expires_epoch"], time.time() + 7 * 86400, delta=60)
        self.assertEqual(sweep_retention(self.cfg, self.log, now=time.time() + 6 * 86400), 0)
        self.assertEqual(sweep_retention(self.cfg, self.log, now=time.time() + 8 * 86400), 1)
        self.assertEqual(self.audio_left(), [])

    def test_failure_never_deletes_audio(self):
        p = self.setup_job(6, AUDIO_RETENTION="delete")
        self.tr.fail["part_000.mp3"] = [PermanentError("HTTP 401")]
        p.process(self.dir, open_after=False)
        self.assertTrue(self.audio_left())


class ReliabilityTests(PipelineBase):
    def test_resume_never_pays_twice(self):
        p = self.setup_job(25, CHUNK_MINUTES="0.15")
        self.tr.fail["part_001.mp3"] = [TransientError("HTTP 503")]
        job = p.process(self.dir, open_after=False)
        self.assertEqual((job["status"], job["attempts"]), ("queued", 1))
        self.assertGreater(job["next_attempt_epoch"], time.time() + 100)   # 2 min backoff
        self.assertEqual(self.tr.calls, ["part_000.mp3", "part_001.mp3"])
        self.assertTrue((self.dir / "transcripts" / "part_000.json").exists())
        self.assertTrue((self.dir / "mic.wav").exists())

        job["next_attempt_epoch"] = 0                                    # backoff elapsed
        jobs.save(self.dir, job)
        job = p.process(self.dir, open_after=False)
        self.assertEqual(job["status"], jobs.DONE)
        # part_000 was NOT re-sent; only the failed part and the one never reached
        self.assertEqual(self.tr.calls, ["part_000.mp3", "part_001.mp3", "part_001.mp3", "part_002.mp3"])
        self.assertEqual(len(self.fm.calls), 1)

        p.process(self.dir, open_after=False)                             # already done: no-op
        self.assertEqual(len(self.tr.calls), 4)

    def test_formatter_failure_keeps_transcripts_cached(self):
        p = self.setup_job(6)
        self.fm.fail = [TransientError("HTTP 502")]
        p.process(self.dir, open_after=False)
        n = len(self.tr.calls)
        job = jobs.load(self.dir)
        job["next_attempt_epoch"] = 0
        jobs.save(self.dir, job)
        p.process(self.dir, open_after=False)
        self.assertEqual(len(self.tr.calls), n)                           # STT not repeated
        self.assertEqual(len(self.fm.calls), 2)
        self.assertEqual(jobs.load(self.dir)["status"], jobs.DONE)

    def test_formatted_result_cached_if_writing_outputs_is_redone(self):
        p = self.setup_job(6)
        p.process(self.dir, open_after=False)
        job = jobs.load(self.dir)
        job["status"] = jobs.QUEUED                                       # simulate crash before "done"
        jobs.save(self.dir, job)
        p.process(self.dir, open_after=False)
        self.assertEqual(len(self.fm.calls), 1)

    def test_permanent_error_blocks_until_manual_retry(self):
        p = self.setup_job(6)
        self.tr.fail["part_000.mp3"] = [PermanentError("HTTP 402: no credits")]
        job = p.process(self.dir, open_after=False)
        self.assertEqual(job["status"], jobs.BLOCKED)
        self.assertIn("402", job["last_error"])
        # automatic worker skips it...
        res = cli.run_worker(self.cfg, self.log, pipeline=p)
        self.assertEqual(res, [])
        # ...explicit retry --all picks it up
        res = cli.run_worker(self.cfg, self.log, force=True, pipeline=p)
        self.assertEqual(res[0]["status"], jobs.DONE)

    def test_exhausted_after_max_attempts(self):
        p = self.setup_job(6, MAX_ATTEMPTS="2")
        self.tr.fail["part_000.mp3"] = [TransientError("x"), TransientError("x")]
        p.process(self.dir, open_after=False)
        job = jobs.load(self.dir)
        job["next_attempt_epoch"] = 0
        jobs.save(self.dir, job)
        p.process(self.dir, open_after=False)
        self.assertEqual(jobs.load(self.dir)["status"], jobs.EXHAUSTED)

    def test_worker_runs_only_due_jobs_and_respects_locks(self):
        p = self.setup_job(6)
        self.tr.fail["part_000.mp3"] = [TransientError("x")]
        cli.run_worker(self.cfg, self.log, pipeline=p)                   # fails -> backoff
        self.assertEqual(len(self.tr.calls), 1)
        cli.run_worker(self.cfg, self.log, pipeline=p)                   # not due yet: untouched
        self.assertEqual(len(self.tr.calls), 1)
        from voicedoc.util import file_lock
        with file_lock(self.dir / ".lock", blocking=False) as got:       # another worker holds the job
            self.assertTrue(got)
            self.assertEqual(cli.run_worker(self.cfg, self.log, force=True, pipeline=p), [])
        self.assertEqual(len(self.tr.calls), 1)

    def test_unexpected_exception_is_retried_not_fatal(self):
        p = self.setup_job(6)
        self.tr.fail["part_000.mp3"] = [RuntimeError("bug")]
        job = p.process(self.dir, open_after=False)
        self.assertEqual(job["status"], jobs.QUEUED)
        self.assertIn("unexpected", job["last_error"])


class ProcessFileTests(TmpTestCase):
    def run_cmd(self, audio, mode="meeting", fm=None, tr=None):
        import argparse
        cfg = make_cfg(self.tmp)
        log = Logger(cfg.logs_dir)
        tr, fm = tr or FakeTranscriber(), fm or FakeFormatter()
        args = argparse.Namespace(audio=str(audio), mode=mode, no_open=True)
        with mock.patch("voicedoc.cli.build_providers", return_value=(tr, fm)):
            return cfg, tr, fm, cli.cmd_process_file(cfg, log, args)

    def test_process_file_end_to_end_leaves_original_untouched(self):
        src = gen_audio(self.tmp / "talk.wav", 8)
        before = src.read_bytes()
        cfg, tr, fm, rc = self.run_cmd(src, "meeting")
        self.assertEqual(rc, 0)
        self.assertEqual(src.read_bytes(), before)
        self.assertEqual(len(list(cfg.transcripts_dir.rglob("*.md"))), 1)
        self.assertIn("## Action items", fm.calls[0][0])

    def test_process_file_failure_keeps_audio_and_returns_1(self):
        src = gen_audio(self.tmp / "talk.wav", 8)
        cfg, tr, fm, rc = self.run_cmd(src, "dictation", tr=FakeTranscriber({"part_000.mp3": [PermanentError("HTTP 401")]}))
        self.assertEqual(rc, 1)
        (jdir, job), = jobs.list_jobs(cfg)
        self.assertEqual(job["status"], jobs.BLOCKED)
        self.assertTrue((jdir / "input.wav").exists())

    def test_missing_file_and_missing_key(self):
        import argparse
        cfg = make_cfg(self.tmp, OPENROUTER_API_KEY="")
        a = argparse.Namespace(audio=str(self.tmp / "nope.wav"), mode="dictation", no_open=True)
        self.assertEqual(cli.cmd_process_file(cfg, Logger(cfg.logs_dir), a), 2)
        src = gen_audio(self.tmp / "x.wav", 2)
        a.audio = str(src)
        self.assertEqual(cli.cmd_process_file(cfg, Logger(cfg.logs_dir), a), 2)


if __name__ == "__main__":
    unittest.main()
