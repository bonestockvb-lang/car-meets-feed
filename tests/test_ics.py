import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from icsparse import describe_rrule, next_from_rrule, next_from_text, parse_ics  # noqa: E402

ET = ZoneInfo("America/New_York")
SAMPLE = """BEGIN:VCALENDAR
BEGIN:VEVENT
UID:a1
SUMMARY:Cars & Coffee
DTSTART:20270109T080000
DTEND:20270109T100000
LOCATION:Valley Hills Mall\\, Hickory\\, NC 28602
END:VEVENT
BEGIN:VEVENT
UID:a2
SUMMARY:Autocross
DTSTART;TZID=America/Chicago:20270110T090000
GEO:36.1;-86.7
LOCATION:Nashville Superspeedway, Lebanon, TN US
DESCRIPTION:Bring a helmet<br>Fee: $45
END:VEVENT
BEGIN:VEVENT
UID:a3
SUMMARY:Big show
DTSTART;VALUE=DATE:20270515
DTEND;VALUE=DATE:20270517
LOCATION:Carlisle, PA
END:VEVENT
END:VCALENDAR
"""


class ParseTests(unittest.TestCase):
    def test_parse(self):
        items = {i.uid: i for i in parse_ics(SAMPLE)}
        self.assertEqual(items["a1"].location, "Valley Hills Mall, Hickory, NC 28602")
        self.assertIsNotNone(items["a1"].start.naive)                       # floating: zone decided later
        self.assertEqual(items["a2"].start.aware.utcoffset(), timedelta(hours=-6))
        self.assertEqual(items["a2"].geo, (36.1, -86.7))
        self.assertIn("Bring a helmet\nFee: $45", items["a2"].description)
        self.assertTrue(items["a3"].start.all_day)
        self.assertEqual(items["a3"].start.localize(ET).hour, 9)


class RRuleTests(unittest.TestCase):
    start = datetime(2026, 1, 3, 18, 0, tzinfo=ET)           # a Saturday
    now = datetime(2026, 12, 10, 6, 0, tzinfo=ET)            # a Thursday
    horizon = now + timedelta(days=240)

    def test_weekly(self):
        n = next_from_rrule(self.start, "FREQ=WEEKLY;BYDAY=SA", self.now, self.horizon)
        self.assertEqual(n, datetime(2026, 12, 12, 18, 0, tzinfo=ET))
        self.assertEqual(describe_rrule("FREQ=WEEKLY;BYDAY=SA", self.start), "Every Saturday")

    def test_every_other_week(self):
        n = next_from_rrule(self.start, "FREQ=WEEKLY;INTERVAL=2", self.now, self.horizon)
        self.assertEqual((n - self.start).days % 14, 0)
        self.assertGreater(n, self.now)

    def test_second_sunday_and_last_saturday(self):
        self.assertEqual(next_from_rrule(self.start, "FREQ=MONTHLY;BYDAY=2SU", self.now, self.horizon).date(),
                         datetime(2026, 12, 13).date())
        self.assertEqual(next_from_rrule(self.start, "FREQ=MONTHLY;BYDAY=-1SA", self.now, self.horizon).date(),
                         datetime(2026, 12, 26).date())
        self.assertEqual(describe_rrule("FREQ=MONTHLY;BYDAY=2SU", self.start), "Every 2nd Sunday of the month")

    def test_until_ended(self):
        self.assertIsNone(next_from_rrule(self.start, "FREQ=WEEKLY;UNTIL=20261001T000000Z", self.now, self.horizon))

    def test_text_series(self):
        s = datetime(2026, 4, 2, 18, 0, tzinfo=ET)
        e = datetime(2027, 10, 28, 21, 0, tzinfo=ET)
        n = next_from_text("Cruise-in every first Thursday of the month", s, e, self.now)
        self.assertEqual(n, datetime(2027, 1, 7, 18, 0, tzinfo=ET))
        self.assertIsNone(next_from_text("Annual show", s, e, self.now))


if __name__ == "__main__":
    unittest.main()
