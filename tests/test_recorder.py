"""Recording lifecycle with REAL ffmpeg (lavfi sine instead of avfoundation)."""
import os
import signal
import sys
import time
import unittest

from voicedoc import cli, jobs, state as st
from voicedoc.audio import probe_duration
from voicedoc.detect import Detection
from voicedoc.logs import Logger
from voicedoc.pipeline import Pipeline
from tests.helpers import FakeFormatter, FakeTranscriber, HERE, TmpTestCase, make_cfg

MIC = "-re -f lavfi -i sine=frequency=440:sample_rate=16000"
NO_MEETING = lambda cfg: Detection(False, "auto", {}, ["no teams"])
MEETING = lambda cfg: Detection(True, "auto", {"process": "MSTeams", "window": "Sync | Meeting"})


class RecorderTests(TmpTestCase):
    def setUp(self):
        super().setUp()
        self.cfg = make_cfg(self.tmp, MIC_INPUT_OVERRIDE=MIC)
        self.log = Logger(self.cfg.logs_dir)
        self.addCleanup(self.kill_leftovers)

    def kill_leftovers(self):
        s = st.read_state(self.cfg.state_file)
        for pid in (s or {}).get("mic_pid"), (s or {}).get("sys_pid"):
            if pid:
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass

    def press(self, detector=NO_MEETING, mode=None):
        return cli.do_toggle(self.cfg, self.log, mode, detector)

    def test_start_stop_double_press_and_finalised_file(self):
        rc, action, msg = self.press()
        self.assertEqual((rc, action), (0, "start"))
        self.assertIn("mic only", msg)
        s = st.read_state(self.cfg.state_file)
        self.assertTrue(st.is_active(s))
        # immediate second press = bounce, must not stop (or start another)
        self.assertEqual(self.press()[1], "ignored")
        self.assertEqual(st.read_state(self.cfg.state_file)["id"], s["id"])
        time.sleep(1.2)
        rc, action, _ = self.press()
        self.assertEqual((rc, action), (0, "stop"))
        self.assertIsNone(st.read_state(self.cfg.state_file))
        (d, job), = jobs.list_jobs(self.cfg)
        self.assertEqual((job["status"], job["recording_mode"], job["doc_mode"]), ("queued", "mic", "dictation"))
        self.assertGreater(probe_duration(d / "mic.wav"), 0.8)    # SIGINT finalised the WAV
        self.assertFalse(st.pid_alive(s["mic_pid"], "ffmpeg"))

    def test_teams_meeting_records_system_audio_then_processes(self):
        self.cfg = make_cfg(self.tmp, MIC_INPUT_OVERRIDE=MIC,
                            SYSCAP_CMD="%s %s" % (sys.executable, HERE / "fake_syscap.py"))
        rc, action, msg = self.press(MEETING)
        self.assertEqual(action, "start")
        self.assertIn("mic + system audio", msg)
        self.assertIn("window=Sync | Meeting", msg)                # which signal fired is reported
        time.sleep(1.5)
        self.assertEqual(self.press()[1], "stop")
        (d, job), = jobs.list_jobs(self.cfg)
        self.assertEqual((job["recording_mode"], job["doc_mode"]), ("mic+system", "meeting"))
        self.assertGreater(probe_duration(d / "system.m4a"), 0.5)
        tr, fm = FakeTranscriber(), FakeFormatter()
        done = Pipeline(self.cfg, self.log, tr, fm).process(d, open_after=False)
        self.assertEqual(done["status"], jobs.DONE)
        self.assertIn("window=Sync", (self.cfg.logs_dir / "app.log").read_text())

    def test_system_audio_failure_falls_back_to_mic_and_says_so(self):
        self.cfg = make_cfg(self.tmp, MIC_INPUT_OVERRIDE=MIC,
                            SYSCAP_CMD="%s %s" % (sys.executable, HERE / "fake_syscap_fail.py"))
        rc, action, msg = self.press(MEETING)
        self.assertEqual((rc, action), (0, "start"))
        self.assertIn("mic only", msg)
        self.assertIn("Screen", msg)
        time.sleep(1.0)
        self.press()
        (d, job), = jobs.list_jobs(self.cfg)
        self.assertEqual(job["recording_mode"], "mic")
        self.assertTrue((d / "mic.wav").exists())

    def test_missing_capture_tool_falls_back(self):
        self.cfg = make_cfg(self.tmp, MIC_INPUT_OVERRIDE=MIC, SYSCAP_CMD="/nonexistent/syscap")
        rc, action, msg = self.press(MEETING)
        self.assertEqual(action, "start")
        self.assertIn("mic only", msg)

    def test_stale_state_is_treated_as_stop_and_audio_is_queued(self):
        self.press()
        s = st.read_state(self.cfg.state_file)
        time.sleep(1.2)
        os.kill(s["mic_pid"], signal.SIGKILL)                      # crash: no graceful finalise
        time.sleep(0.4)
        self.assertFalse(st.is_active(s))
        rc, action, msg = self.press()
        self.assertEqual((rc, action), (0, "recover"))             # did NOT start a new recording
        self.assertIn("Recovered", msg)
        self.assertIsNone(st.read_state(self.cfg.state_file))
        (d, job), = jobs.list_jobs(self.cfg)
        self.assertEqual(job["id"], s["id"])
        self.assertGreater(probe_duration(d / "mic.wav"), 0.5)     # unfinalised WAV still readable

    def test_stale_state_without_audio_clears_cleanly(self):
        self.cfg.data_dir.mkdir(parents=True)
        d = self.cfg.recordings_dir / "x"
        d.mkdir(parents=True)
        st.write_state(self.cfg.state_file, {"id": "x", "dir": str(d), "mic_pid": 999999,
                                             "mic_file": "mic.wav", "doc_mode": "dictation"})
        rc, action, msg = self.press()
        self.assertEqual((rc, action), (1, "stop"))
        self.assertIn("no audio", msg)
        self.assertIsNone(st.read_state(self.cfg.state_file))

    def test_pid_reuse_is_not_mistaken_for_recorder(self):
        # our own pid is alive but is not ffmpeg -> state is stale
        self.assertTrue(st.pid_alive(os.getpid()))
        self.assertFalse(st.pid_alive(os.getpid(), "ffmpeg"))

    def test_mic_failure_reports_error_and_leaves_no_state(self):
        self.cfg = make_cfg(self.tmp, MIC_INPUT_OVERRIDE="-f lavfi -i nosuchfilter")
        rc, action, msg = self.press()
        self.assertEqual((rc, action), (1, "error"))
        self.assertIn("Microphone", msg)
        self.assertIsNone(st.read_state(self.cfg.state_file))

    def test_start_stop_are_idempotent_and_ignore_debounce(self):
        self.assertEqual(self.press_ss("stop")[1], "noop")             # nothing to stop
        self.assertEqual(self.press_ss("start")[1], "start")
        self.assertEqual(self.press_ss("start")[1], "noop")            # already recording
        rc, action, _ = self.press_ss("stop")                          # immediately: no debounce
        self.assertEqual((rc, action), (0, "stop"))
        self.assertEqual(len(jobs.list_jobs(self.cfg)), 1)
        self.assertEqual(self.press_ss("stop")[1], "noop")

    def test_start_recovers_stale_state_then_starts(self):
        self.press_ss("start")
        s = st.read_state(self.cfg.state_file)
        time.sleep(1.0)
        os.kill(s["mic_pid"], signal.SIGKILL)
        time.sleep(0.4)
        self.assertEqual(self.press_ss("start")[1], "start")
        self.assertNotEqual(st.read_state(self.cfg.state_file)["id"], s["id"])
        self.assertEqual([j["id"] for _, j in jobs.list_jobs(self.cfg)].count(s["id"]), 1)

    def press_ss(self, action):
        return cli.do_start_stop(self.cfg, self.log, action, None, NO_MEETING)

    def test_indicator_shown_while_recording_and_removed_on_stop(self):
        fake = self.tmp / "fake_ind.py"
        fake.write_text("import sys, time\nopen(sys.argv[1] if False else '/dev/null','w')\ntime.sleep(60)\n")
        self.cfg = make_cfg(self.tmp, MIC_INPUT_OVERRIDE=MIC, INDICATOR_CMD="%s %s" % (sys.executable, fake))
        self.press()
        s = st.read_state(self.cfg.state_file)
        self.assertTrue(s["ind_pid"])
        self.assertTrue(st.pid_alive(s["ind_pid"]))
        time.sleep(1.0)
        self.press()
        time.sleep(0.3)
        self.assertFalse(st.pid_alive(s["ind_pid"]))

    def test_silence_check_alerts_on_dead_mic_only(self):
        silent = make_cfg(self.tmp, MIC_INPUT_OVERRIDE="-re -f lavfi -i anullsrc=r=16000:cl=mono")
        self.cfg = silent
        self.press()
        sid = st.read_state(self.cfg.state_file)["id"]
        self.assertEqual(cli.silence_check(self.cfg, self.log, sid, wait=1.5), "silent")
        self.assertIn("MIC IS SILENT", self.log.app_path.read_text())
        time.sleep(0.6)
        self.press()
        self.cfg = make_cfg(self.tmp, MIC_INPUT_OVERRIDE=MIC)
        time.sleep(0.6)
        self.press()
        sid2 = st.read_state(self.cfg.state_file)["id"]
        self.assertEqual(cli.silence_check(self.cfg, self.log, sid2, wait=1.5), "ok")
        self.assertEqual(cli.silence_check(self.cfg, self.log, "other-id", wait=0), "gone")

    def test_mode_override(self):
        self.press(NO_MEETING, mode="meeting")
        time.sleep(1.0)
        self.press()
        (d, job), = jobs.list_jobs(self.cfg)
        self.assertEqual(job["doc_mode"], "meeting")


if __name__ == "__main__":
    unittest.main()
