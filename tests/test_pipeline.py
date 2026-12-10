"""End-to-end run of the calendar path with fake feeds: places, zones, repeats, shards, manifest."""
import json
import os
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
os.environ["CMN_OFFLINE"] = "1"
import build_feed as bf  # noqa: E402


def ics(*events):
    return "BEGIN:VCALENDAR\n" + "\n".join(events) + "\nEND:VCALENDAR\n"


def ev(uid, summary, start, location="", end=None, extra=""):
    lines = [f"BEGIN:VEVENT", f"UID:{uid}", f"SUMMARY:{summary}", f"DTSTART:{start}"]
    if end:
        lines.append(f"DTEND:{end}")
    if location:
        lines.append("LOCATION:" + location.replace(",", "\\,"))
    if extra:
        lines.append(extra)
    lines.append("END:VEVENT")
    return "\n".join(lines)


class PipelineTest(unittest.TestCase):
    def test_national_build(self):
        soon = (bf.NOW + timedelta(days=5)).strftime("%Y%m%dT180000")
        later = (bf.NOW + timedelta(days=12)).strftime("%Y%m%dT100000")
        series_start = (bf.NOW - timedelta(days=200)).strftime("%Y%m%dT180000")
        series_end = (bf.NOW + timedelta(days=200)).strftime("%Y%m%dT210000")
        past = (bf.NOW - timedelta(days=3)).strftime("%Y%m%dT100000")
        feeds = {
            "north-carolina.ics": ics(
                ev("nc1", "Cars and Coffee", soon, "Valley Hills Mall, 1960 US-70 SE, Hickory, NC 28602"),
                ev("nc2", "Old show", past, "Hickory, NC"),
                ev("nc3", "Club Membership 2027", soon, "Hickory, NC"),
                ev("nc4", "Cruise-In", series_start, "Downtown, Hickory, NC", end=series_end,
                   extra="DESCRIPTION:Every Saturday night all summer")),
            "california.ics": ics(
                ev("ca1", "Cars and Coffee", soon, "Irvine Spectrum, Irvine, CA")),   # same title, other coast
            "calendar.ical": ics(
                ev("msr1", "HPDE at VIR", later, "Virginia International Raceway, Alton, VA US",
                   extra="GEO:36.5604;-79.2065")),
            "page/2/?ical=1": ics(ev("ac1", "Cars and Coffee", soon,
                                     "Valley Hills Mall, 1960 US-70 SE, Hickory, NC 28602")),   # duplicate of nc1
        }

        def fake_http_text(url):
            for suffix, body in feeds.items():
                if url.endswith(suffix):
                    return body
            raise bf.urllib.error.HTTPError(url, 404, "nf", {}, None)

        geo = {
            "Valley Hills Mall, 1960 US-70 SE, Hickory, NC 28602": (35.7206, -81.302, "NC", "street"),
            "Hickory, NC": (35.741, -81.322, "NC", "city"),
            "Downtown, Hickory, NC": (35.741, -81.322, "NC", "city"),
            "Irvine Spectrum, Irvine, CA": (33.65, -117.74, "CA", "poi"),
        }
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(bf, "OUT", Path(d) / "public"), mock.patch.object(bf, "CACHE", Path(d)), \
                mock.patch.object(bf, "http_text", side_effect=fake_http_text), \
                mock.patch.object(bf.GEO, "locate_many", side_effect=lambda ts, hints=None: {t: geo.get(t) for t in ts}), \
                mock.patch.object(bf.PLACES, "state_at", side_effect=lambda a, b: "VA" if b > -80 else "NC"), \
                mock.patch.object(bf.GEO, "save"):
            bf.CONFIG.update({"ical_feeds": [], "regions": [],
                              "sources": {"cruiseinfinder": True, "american_collectors_pages": 2, "motorsportreg": True}})
            bf.EXCLUDE = bf.re.compile(r"\bmembership\b", bf.re.I)       # don't depend on the repo's config
            events = bf.dedupe(bf.calendar_events())
            bf.stamp_first_seen(events)
            bf.write_outputs(events)
            manifest = json.loads((Path(d) / "public/v2/manifest.json").read_text())
            nc = json.loads((Path(d) / "public/v2/states/NC.json").read_text())

        titles = sorted((e["state"], e["title"]) for e in events)
        self.assertEqual(titles, [("CA", "Cars and Coffee"), ("NC", "Cars and Coffee"), ("NC", "Cruise-In"),
                                  ("VA", "HPDE at VIR")])
        self.assertEqual(set(manifest["states"]), {"CA", "NC", "VA"})
        self.assertEqual(manifest["states"]["NC"]["count"], 2)
        self.assertEqual(nc["hash"], manifest["states"]["NC"]["hash"])
        ca = next(e for e in events if e["state"] == "CA")
        self.assertTrue(ca["start"].endswith(("-08:00", "-07:00")))         # 6 PM Pacific, not Eastern
        cruise = next(e for e in events if e["title"] == "Cruise-In")
        self.assertEqual(cruise["recurrence"], "Every Saturday night all summer")
        self.assertTrue(cruise["approximate"])
        self.assertEqual(bf.datetime.fromisoformat(cruise["start"]).weekday(), 5)
        vir = next(e for e in events if e["state"] == "VA")
        self.assertEqual((vir["source"], vir["host"]), ("track", "MotorsportReg"))
        self.assertTrue(all("first_seen" in e for e in events))


class SeriesTest(unittest.TestCase):
    def test_weekly_dates_collapse(self):
        base = bf.datetime(2027, 1, 2, 18, 0, tzinfo=bf.ZoneInfo("America/New_York"))   # Saturday
        evs = [bf.make_event(id=f"x{i}", title="Saturday Cruise", start=base + timedelta(days=7 * i), end=None,
                             venue="Lot", address="", lat=35.7, lon=-81.3, state="NC", host="CruiseInFinder",
                             description="", fee=None, category="cruise", tags=[], url=None, image=None,
                             source="calendar") for i in range(10)]
        bf.CONFIG["max_occurrences_per_series"] = 4
        out = bf.collapse_series(evs)
        self.assertEqual(len(out), 4)
        self.assertEqual({e["recurrence"] for e in out}, {"Every Saturday"})

    def test_motorsportreg_tiles(self):
        bf.CONFIG["sources"] = {"cruiseinfinder": False, "american_collectors_pages": 0, "motorsportreg": True,
                                "motorsportreg_radius": 125, "motorsportreg_zips": ["28601", "90012"]}
        bf.CONFIG["ical_feeds"] = []
        urls = [s["url"] for s in bf.calendar_sources()]
        self.assertEqual(urls, ["https://www.motorsportreg.com/index.cfm/event/calendar.ical?zip=28601&radius=125",
                                "https://www.motorsportreg.com/index.cfm/event/calendar.ical?zip=90012&radius=125"])


if __name__ == "__main__":
    unittest.main()
