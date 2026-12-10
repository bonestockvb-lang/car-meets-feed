import sys
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from extract import extract, find_date  # noqa: E402

TZ = ZoneInfo("America/New_York")
POSTED = datetime(2026, 12, 8, 15, 0, tzinfo=TZ)  # a Tuesday


class ExtractTests(unittest.TestCase):
    def test_full_flyer(self):
        caption = (
            "🔥 Carolina VB Winter Meet 🔥\n"
            "Saturday Dec 12th 6-9pm\n"
            "📍 Valley Hills Mall, 1960 US-70 SE, Hickory NC\n"
            "Free entry, all makes welcome! No burnouts.\n"
            "#carmeet #subaru #wrx #hickorync"
        )
        ex = extract(caption, POSTED, TZ)
        self.assertEqual(ex.title, "Carolina VB Winter Meet")
        self.assertEqual(ex.start, datetime(2026, 12, 12, 18, 0, tzinfo=TZ))
        self.assertEqual(ex.end, datetime(2026, 12, 12, 21, 0, tzinfo=TZ))
        self.assertTrue(ex.place.startswith("Valley Hills Mall"))
        self.assertEqual(ex.fee, "Free")
        self.assertIn("Subaru", ex.tags)
        self.assertTrue(ex.car_related)
        self.assertEqual(ex.category, "meet")

    def test_cars_and_coffee_weekday(self):
        caption = "Cars & Coffee this Sunday 8am at Lowe's Foods, Mooresville NC"
        ex = extract(caption, POSTED, TZ)
        self.assertEqual(ex.start, datetime(2026, 12, 13, 8, 0, tzinfo=TZ))
        self.assertEqual(ex.category, "carsAndCoffee")
        self.assertEqual(ex.address, "Mooresville, NC")

    def test_numeric_date_and_fee(self):
        caption = "Toy run car show 12/19 10am-2pm\nWhere: Hickory Motor Speedway\n$10 show cars"
        ex = extract(caption, POSTED, TZ)
        self.assertEqual(ex.start, datetime(2026, 12, 19, 10, 0, tzinfo=TZ))
        self.assertEqual(ex.end, datetime(2026, 12, 19, 14, 0, tzinfo=TZ))
        self.assertEqual(ex.place, "Hickory Motor Speedway")
        self.assertEqual(ex.fee, "$10")
        self.assertEqual(ex.category, "carShow")
        self.assertEqual(ex.title, "Toy run car show")

    def test_january_rolls_to_next_year(self):
        self.assertEqual(find_date("New year meet Jan 3rd", POSTED.date()).isoformat(), "2027-01-03")

    def test_past_date_ignored(self):
        self.assertIsNone(find_date("Thanks to everyone who came out Nov 2!", POSTED.date()))

    def test_street_address(self):
        caption = "Meet tonight 7pm at 2120 US Hwy 70 SE, Hickory, NC 28602"
        ex = extract(caption, POSTED, TZ)
        self.assertEqual(ex.start, datetime(2026, 12, 8, 19, 0, tzinfo=TZ))
        self.assertIn("2120 US Hwy", ex.address)


if __name__ == "__main__":
    unittest.main()
