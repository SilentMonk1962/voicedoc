import subprocess
import unittest

from voicedoc.detect import (detect_teams, meeting_title_match, parse_lsof_udp,
                             parse_process_list)
from tests.helpers import make_cfg, TmpTestCase

LSOF = """COMMAND     PID USER   FD   TYPE DEVICE SIZE/OFF NODE NAME
Microsoft\\x20Teams  501 ab   42u  IPv4 0x1      0t0  UDP 10.0.0.5:54000->52.112.1.1:3479
Safari      600 ab   10u  IPv4 0x2      0t0  UDP 10.0.0.5:5353->224.0.0.251:3478
MSTeams     502 ab   11u  IPv4 0x3      0t0  UDP *:5353
"""


class FakeRunner:
    """Maps the command's first word to canned output."""
    def __init__(self, ps="", titles=None, title_err=None, lsof=""):
        self.ps, self.titles, self.title_err, self.lsof = ps, titles or [], title_err, lsof
        self.calls = []

    def __call__(self, cmd, timeout=20):
        self.calls.append(cmd[0])
        if cmd[0] == "ps":
            return subprocess.CompletedProcess(cmd, 0, self.ps, "")
        if cmd[0] == "osascript":
            if self.title_err:
                return subprocess.CompletedProcess(cmd, 1, "", self.title_err)
            return subprocess.CompletedProcess(cmd, 0, "\n".join(self.titles), "")
        if cmd[0] == "lsof":
            return subprocess.CompletedProcess(cmd, 0, self.lsof, "")
        return subprocess.CompletedProcess(cmd, 127, "", "")


PS_TEAMS = "/usr/bin/zsh\n/Applications/Microsoft Teams.app/Contents/MacOS/MSTeams\n"


class ParserTests(unittest.TestCase):
    def test_process_list(self):
        names = ["MSTeams", "Microsoft Teams"]
        self.assertIn("MSTeams", parse_process_list(PS_TEAMS, names))
        self.assertIsNone(parse_process_list("/usr/bin/zsh\n/Applications/Safari.app/x/Safari\n", names))

    def test_title_match(self):
        r, x = r"(?i)\b(meeting|call)\b", r"(?i)^(chat|calendar)\b"
        self.assertEqual(meeting_title_match(["Chat | Bob | Microsoft Teams", "Weekly meeting | Microsoft Teams"], r, x),
                         "Weekly meeting | Microsoft Teams")
        self.assertIsNone(meeting_title_match(["Calendar | Microsoft Teams", "Chat | Meeting notes"], r, x))
        self.assertIsNone(meeting_title_match([""], r, x))

    def test_lsof(self):
        hits = parse_lsof_udp(LSOF, ["MSTeams", "Microsoft Teams"], [3478, 3479, 3480, 3481])
        self.assertEqual(len(hits), 1)                      # Safari ignored, mDNS 5353 ignored
        self.assertIn("3479", hits[0])
        self.assertEqual(parse_lsof_udp("COMMAND PID\n", ["MSTeams"], [3478]), [])


class DecisionTests(TmpTestCase):
    def test_no_process_means_no_meeting(self):
        cfg = make_cfg(self.tmp)
        d = detect_teams(cfg, FakeRunner(ps="/usr/bin/zsh\n"))
        self.assertFalse(d.meeting)

    def test_auto_window_fires(self):
        d = detect_teams(make_cfg(self.tmp), FakeRunner(ps=PS_TEAMS, titles=["Sync | Meeting | Microsoft Teams"]))
        self.assertTrue(d.meeting)
        self.assertEqual(list(d.signals), ["process", "window"])
        self.assertIn("window=", d.describe())

    def test_auto_falls_back_to_media_when_window_unavailable(self):
        r = FakeRunner(ps=PS_TEAMS, title_err="not allowed assistive access", lsof=LSOF)
        d = detect_teams(make_cfg(self.tmp), r)
        self.assertTrue(d.meeting)
        self.assertIn("media", d.signals)
        self.assertTrue(any("window_unavailable" in n for n in d.notes))

    def test_auto_process_only_is_not_a_meeting(self):
        d = detect_teams(make_cfg(self.tmp), FakeRunner(ps=PS_TEAMS, titles=["Chat | x"], lsof=""))
        self.assertFalse(d.meeting)
        self.assertEqual(d.signals, {})

    def test_modes(self):
        r = lambda: FakeRunner(ps=PS_TEAMS, titles=["Chat | x"], lsof=LSOF)
        self.assertFalse(detect_teams(make_cfg(self.tmp, DETECT_MODE="window"), r()).meeting)
        self.assertTrue(detect_teams(make_cfg(self.tmp, DETECT_MODE="media"), r()).meeting)
        self.assertTrue(detect_teams(make_cfg(self.tmp, DETECT_MODE="process"), r()).meeting)
        off = r()
        self.assertFalse(detect_teams(make_cfg(self.tmp, DETECT_MODE="off"), off).meeting)
        self.assertEqual(off.calls, [])                    # off never probes anything

    def test_media_mode_never_calls_osascript(self):
        r = FakeRunner(ps=PS_TEAMS, lsof=LSOF)
        detect_teams(make_cfg(self.tmp, DETECT_MODE="media"), r)
        self.assertNotIn("osascript", r.calls)


if __name__ == "__main__":
    unittest.main()
