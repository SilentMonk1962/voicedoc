import unittest
from datetime import date, datetime, timedelta, timezone

from voicedoc.report import compute_report, format_report, parse_usage_log

TZ = timezone.utc


def row(day, stage, usd, audio=0, lat=100, job="j1"):
    t = datetime(2026, 12, day, 10, 0, tzinfo=TZ).isoformat()
    return "\t".join([t, job, stage, "m", str(audio), "", "", str(lat), str(usd), str(usd * 88)])


LOG = "#header\n" + "\n".join([
    row(3, "transcribe", 0.30, audio=3600, lat=4000),
    row(3, "format", 0.10, lat=8000),
    row(10, "transcribe", 0.60, audio=7200, lat=6000, job="j2"),
    row(10, "format", 0.20, lat=10000, job="j2"),
]) + "\nbroken line\n"


class ReportTests(unittest.TestCase):
    def rep(self, now_day, threshold, start=date(2026, 12, 3), days=60):
        rows = parse_usage_log(LOG)
        return compute_report(rows, start, days, threshold, 88.0, datetime(2026, 12, now_day, 12, tzinfo=TZ))

    def test_parse_skips_header_and_garbage(self):
        self.assertEqual(len(parse_usage_log(LOG)), 4)

    def test_totals_hours_latency(self):
        r = self.rep(now_day=17, threshold=100)
        self.assertAlmostEqual(r["spend_usd"], 1.20)
        self.assertAlmostEqual(r["spend_inr"], 1.20 * 88)
        self.assertAlmostEqual(r["audio_hours"], 3.0)                 # 3600+7200 s
        self.assertEqual(r["jobs"], 2)
        self.assertAlmostEqual(r["by_stage"]["transcribe"]["avg_latency_ms"], 5000)
        self.assertAlmostEqual(r["by_stage"]["format"]["avg_latency_ms"], 9000)

    def test_run_rate_math(self):
        # window starts Dec 3 00:00, now Dec 17 12:00 -> 14.5 days; 1.20 / 14.5 * 30
        r = self.rep(now_day=17, threshold=100)
        self.assertAlmostEqual(r["elapsed_days"], 14.5)
        self.assertAlmostEqual(r["run_rate_usd"], 1.20 / 14.5 * 30)

    def test_verdicts(self):
        self.assertTrue(self.rep(17, threshold=100)["verdict"].startswith("STAY ON OPENROUTER"))
        self.assertTrue(self.rep(17, threshold=2.0)["verdict"].startswith("ADD LOCAL MODELS"))
        self.assertTrue(self.rep(17, threshold=2.9)["verdict"].startswith("BORDERLINE"))  # 2.48 vs 70% of 2.9=2.03
        self.assertTrue(self.rep(8, threshold=1)["verdict"].startswith("TOO EARLY"))

    def test_window_excludes_rows_outside(self):
        r = self.rep(17, 100, start=date(2026, 12, 9))
        self.assertAlmostEqual(r["spend_usd"], 0.80)                  # only Dec 10 rows

    def test_window_complete_flag_and_format(self):
        r = compute_report(parse_usage_log(LOG), date(2026, 12, 3), 60, 100, 88.0,
                           datetime(2026, 12, 3, tzinfo=TZ) + timedelta(days=61))
        self.assertTrue(r["verdict"].startswith("[evaluation window complete]"))
        self.assertIn("verdict:", format_report(r))

    def test_empty_log(self):
        r = compute_report([], None, 60, 50, 88.0, datetime(2026, 12, 3, tzinfo=TZ))
        self.assertEqual(r["spend_usd"], 0)


if __name__ == "__main__":
    unittest.main()
