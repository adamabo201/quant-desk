"""Releases run at any time (user decision 2026-10-07): regressions that pin it with real session logic and one
synthetic UTC clock.

ops/release.sh used to refuse to start or merge inside a trading session or its 15-minute lead. Now a release whose
clock falls inside any trader session, on either side of the DST changes, on early-close days, on weekends or in the
crypto rollover, goes on; the required checks and the PR re-gate still stop it.

The existing Release harness supplies a disposable local origin and fake gh/curl;
composition avoids collecting its entire test suite for a second time. No broker,
calendar service, GitHub or GCP request is made.
"""
import os
import shutil
import sys
import unittest
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from lab.trading import live
from lab.calendars import nyse as nyse_calendar
from ops.tests import test_release as release_harness


UTC = timezone.utc
NY = ZoneInfo("America/New_York")
MINUTE = timedelta(minutes=1)
SECOND = timedelta(seconds=1)

# Unlike the original harness's independent ET/UTC strings, every date invocation
# sees the same instant. Explicit -u overrides TZ, just as the real date command does.
DATE = r'''#!PYTHON
import json, os, sys
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
args = sys.argv[1:]
clock = json.load(open(os.environ["STUB_STATE"]))["clock"]
instant = datetime.fromisoformat(clock["instant"])
zone = timezone.utc if "-u" in args else ZoneInfo(os.environ.get("TZ", "UTC"))
formats = [arg[1:] for arg in args if arg.startswith("+")]
if len(formats) != 1 or any(arg != "-u" and not arg.startswith("+") for arg in args):
    sys.exit("unsupported date arguments: " + repr(args))
fmt = formats[0]
print(int(instant.timestamp()) if fmt == "%s" else instant.astimezone(zone).strftime(fmt))
'''


@unittest.skipUnless(shutil.which("jq") and shutil.which("git") and os.path.exists("/bin/date"),
                     "needs git, jq and /bin/date")
class ReleaseWindows(unittest.TestCase):
    def setUp(self):
        self.h = release_harness.Release(methodName="runTest")
        self.addCleanup(self.h.doCleanups)
        self.h.setUp()
        (self.h.tmp / "bin/date").write_text(DATE.replace("PYTHON", sys.executable, 1))
        # A non-ET host timezone ensures release.sh must request its intended zone.
        self.h.env["TZ"] = "Pacific/Honolulu"

    def pin(self, instant):
        self.h.state["clock"] = {"instant": instant.astimezone(UTC).isoformat()}

    def assert_proceeds(self, instant):
        # The dirty tracked file stops the script at its first check (exit 1), before any release activity; the
        # window guard used to stop it earlier (exit 4). Checking the message distinguishes that path from errors.
        (self.h.work / "lab/x.py").write_text("dirty\n")
        self.pin(instant)
        self.assertEqual(self.h.run_release(), 1, self.h.out)
        self.assertIn("working tree not clean", self.h.out)
        self.assertNotIn("trading-session window", self.h.out)
        self.assertEqual(self.h.gh_calls(), [])
        self.assertNotIn("release/candidate", self.h.origin_branches())
        self.h.assert_main_untouched()

    @staticmethod
    def local(day, hour, minute=0):
        return datetime.combine(date.fromisoformat(day), time(hour, minute), NY)

    @staticmethod
    def calendar_row(day):
        d = date.fromisoformat(day)
        if d.weekday() >= 5 or day in nyse_calendar.HOLIDAYS:
            return None
        hour, minute = nyse_calendar.close_time(d)
        return {"date": day, "open": "09:30", "close": f"{hour:02}:{minute:02}"}

    def test_releases_go_on_inside_sessions_and_leads_across_dst_and_early_closes(self):
        # The Fridays/Mondays span both 2026 DST changes. Early-close fixtures
        # derive their close from the same offline calendar used elsewhere in lab.
        days = ("2026-03-06", "2026-03-09", "2026-10-30", "2026-11-02",
                "2026-11-27", "2026-12-24")
        for day in days:
            row = self.calendar_row(day)
            self.assertTrue(nyse_calendar.covers(date.fromisoformat(day)))
            self.assertEqual(row["close"], "13:00" if day in ("2026-11-27", "2026-12-24") else "16:00")
            for name, (anchor, before, until, _, _) in live.SESSIONS.items():
                hour, minute = map(int, row[anchor].split(":"))
                at = self.local(day, hour, minute)
                start, end = at - before * MINUTE, at - until * MINUTE
                with self.subTest(day=day, session=name):
                    self.assertEqual(live.due_session(start.astimezone(UTC), row), name)
                    self.assertEqual(live.due_session(end.astimezone(UTC), row), name)
                    self.assertIsNone(live.due_session(start - SECOND, row))
                    self.assertIsNone(live.due_session(end + SECOND, row))
                    for instant in (start - 15 * MINUTE, start, end):
                        self.assert_proceeds(instant)

    def test_weekends_weekday_middays_and_holidays_go_on(self):
        # Weekends, on both sides of each DST transition: no equity session exists with an empty calendar.
        for day in ("2026-03-07", "2026-03-08", "2026-10-31", "2026-11-01"):
            self.assertIsNone(self.calendar_row(day))
            for hour, minute in ((9, 50), (12, 35), (15, 35)):
                with self.subTest(day=day, hour=hour):
                    instant = self.local(day, hour, minute)
                    self.assertIsNone(live.due_session(instant, None))
                    self.assert_proceeds(instant)
        # The former midday window on an ordinary full-length day, which had no session in it at all.
        instant = self.local("2026-09-28", 12, 35)
        self.assertIsNone(live.due_session(instant, self.calendar_row("2026-09-28")))
        self.assert_proceeds(instant)
        # Thanksgiving has no trader session; the former weekday windows blocked it anyway.
        self.assertIsNone(self.calendar_row("2026-11-26"))
        for hour, minute in ((9, 50), (12, 35), (15, 35)):
            self.assert_proceeds(self.local("2026-11-26", hour, minute))

    def test_crypto_rollover_seconds_and_weekends_in_both_dst_seasons(self):
        for day in (date(2026, 1, 4), date(2026, 7, 5)):  # Sundays, EST then EDT
            midnight = datetime.combine(day, time(), UTC)
            start = datetime.combine(day, live.CRYPTO_START, UTC)
            self.assertNotEqual(midnight.date(), midnight.astimezone(NY).date())
            self.assertTrue(live.crypto_due({"runs": []}, start))
            # The former crypto window (23:50-00:25 UTC) and its edges.
            for instant in (midnight - 10 * MINUTE - SECOND, midnight - 10 * MINUTE, midnight, start - 15 * MINUTE,
                            start, midnight + 26 * MINUTE - SECOND, midnight + 26 * MINUTE):
                with self.subTest(instant=instant):
                    self.assert_proceeds(instant)
            # A crypto session the restart delayed stays due until it executes, so it catches up after the restart.
            self.assertTrue(live.crypto_due({"runs": []}, midnight + 26 * MINUTE))

    def test_clock_crossing_into_a_session_during_checks_still_merges(self):
        self.h.develop_change()
        self.pin(datetime(2026, 3, 9, 13, 39, 59, tzinfo=UTC))  # 09:39:59 EDT, the former open window's lead
        self.h.state["clock_on_checks"] = {"instant": "2026-03-09T14:00:00+00:00"}  # 10:00 EDT, the open session
        self.assertEqual(self.h.run_release(), 0, self.h.out)
        self.assertEqual([call[2] for call in self.h.gh_calls("pr", "merge")], ["101", "102"])
        self.assertFalse(any(body.startswith("Release paused") for body in self.h.comments()))
        self.h.assert_main_untouched()

    def test_required_checks_still_stop_a_release_inside_a_session(self):
        # With or without the --force-window no-op.
        self.h.develop_change()
        self.pin(self.local("2026-11-02", 15, 35))
        for failed, flags in (("ci", ()), ("review-gates", ()), ("ci", ("--force-window",)),
                              ("review-gates", ("--force-window", "--reason", "synthetic hotfix"))):
            with self.subTest(failed=failed, flags=flags):
                self.h.log_path.write_text("")
                self.h.state["checks"] = [dict(check, bucket="fail" if check["name"] == failed else "pass")
                                          for check in release_harness.GREEN]
                self.assertEqual(self.h.run_release(*flags), 1, self.h.out)
                self.assertEqual(self.h.gh_calls("pr", "merge"), [])
                self.assertTrue(any(body.startswith("Release halted") for body in self.h.comments()))
                self.h.assert_main_untouched()

    def test_the_pr_re_gate_still_stops_a_release_inside_a_session(self):
        self.h.develop_change()  # PR #900
        self.h.main_gate(fail_for=[900])
        self.pin(self.local("2026-11-27", 12, 35))  # the early-close session
        self.assertEqual(self.h.run_release("--force-window"), 7, self.h.out)
        self.assertIn("re-gate failed for #900", self.h.out)
        self.assertNotIn("release/candidate", self.h.origin_branches())
        self.assertEqual(self.h.gh_calls("pr", "create"), [])
        self.assertEqual(self.h.gh_calls("pr", "merge"), [])
        self.h.assert_main_untouched()

    def test_a_forced_docs_release_ships_inside_the_crypto_session(self):
        self.h.develop_change("docs/notes.md", "synthetic docs-only update\n")
        self.pin(datetime(2026, 7, 5, 0, 10, tzinfo=UTC))
        self.assertEqual(self.h.run_release(), 0, self.h.out)       # docs only: nothing deployable, as at any hour
        self.assertIn("nothing deployable", self.h.out)
        self.assertNotIn("release/candidate", self.h.origin_branches())
        self.assertEqual(self.h.run_release("--force-empty", "--reason", "synthetic docs release"), 0, self.h.out)
        self.assertEqual([call[2] for call in self.h.gh_calls("pr", "merge")], ["101", "102"])
        create = self.h.gh_calls("pr", "create")[0]
        self.assertIn("**Overrides: empty.** Reason: synthetic docs release",
                      Path(create[create.index("--body-file") + 1]).read_text())
        self.h.assert_main_untouched()


if __name__ == "__main__":
    unittest.main()
