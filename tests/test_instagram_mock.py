"""Runs the Instagram path against fake Graph API responses (no network)."""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
os.environ["CMN_OFFLINE"] = "1"
os.environ.setdefault("IG_USER_ID", "1789")
os.environ.setdefault("IG_ACCESS_TOKEN", "test")
import build_feed as bf  # noqa: E402


# The fake captions name fixed days ("12/19", "Saturday"), so the clock is fixed too: Tuesday, Dec 8 2026.
FIXED_NOW = datetime(2026, 12, 8, 20, 0, tzinfo=timezone.utc)


def fake_http_json(url, params=None):
    posted = (bf.NOW - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S%z")
    if "business_discovery" in (params or {}).get("fields", ""):
        return {"business_discovery": {"username": "carolinavb", "media": {"data": [
            {"id": "111", "caption": "Carolina VB meet Saturday 6-9pm\n📍 Valley Hills Mall\n#subaru",
             "permalink": "https://instagram.com/p/111", "timestamp": posted, "media_type": "IMAGE",
             "media_url": "https://cdn/x.jpg"},
            {"id": "222", "caption": "Thanks for coming out last month!", "permalink": "https://instagram.com/p/222",
             "timestamp": posted, "media_type": "IMAGE"},
        ]}}}
    if url.endswith("/tags"):
        return {"data": [{"id": "333", "username": "socalcars", "caption": "Toy run car show 12/19 10am-2pm Where: Irvine Spectrum",
                          "permalink": "https://instagram.com/p/333", "timestamp": posted, "media_type": "IMAGE"}]}
    raise AssertionError(url)


FAKE_GEO = {"Valley Hills Mall": (35.7206, -81.302, "NC", "poi"), "Irvine Spectrum": (33.65, -117.74, "CA", "poi")}


def fake_locate_many(texts, hints=None):
    return {t: next((v for k, v in FAKE_GEO.items() if k in t), None) for t in texts}


class InstagramMockTest(unittest.TestCase):
    def test_reads_accounts_and_tags_nationwide(self):
        bf.CONFIG["regions"] = []                     # national, whatever the repo's config says
        bf.CONFIG["instagram"] = {"accounts": [{"username": "@carolinavb", "state": "NC"}],
                                  "include_tagged_posts": True, "hashtags": []}
        with mock.patch.object(bf, "NOW", FIXED_NOW), \
             mock.patch.object(bf, "HORIZON", FIXED_NOW + timedelta(days=240)), \
             mock.patch.object(bf, "http_json", side_effect=fake_http_json), \
             mock.patch.object(bf.GEO, "locate_many", side_effect=fake_locate_many):
            events = bf.instagram_events()
        self.assertEqual(len(events), 2, [e["title"] for e in events])
        meet = next(e for e in events if e["id"] == "ig-111")
        self.assertEqual((meet["host"], meet["state"], meet["source"]), ("@carolinavb", "NC", "instagram"))
        self.assertTrue(meet["start"].endswith(("-05:00", "-04:00")))
        show = next(e for e in events if e["id"] == "ig-333")
        self.assertEqual(show["state"], "CA")
        self.assertTrue(show["start"].endswith(("-08:00", "-07:00")), show["start"])   # local Pacific time
        self.assertIn("T10:00:00", show["start"])


if __name__ == "__main__":
    unittest.main()
