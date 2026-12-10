"""Runs the Instagram path against fake Graph API responses (no network)."""
import json
import os
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
os.environ.setdefault("IG_USER_ID", "1789")
os.environ.setdefault("IG_ACCESS_TOKEN", "test")
import build_feed as bf  # noqa: E402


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
        return {"data": [{"id": "333", "username": "hickorycars", "caption": "Toy run car show 12/19 10am-2pm Where: Hickory Motor Speedway",
                          "permalink": "https://instagram.com/p/333", "timestamp": posted, "media_type": "IMAGE"}]}
    raise AssertionError(url)


class InstagramMockTest(unittest.TestCase):
    def test_reads_accounts_and_tags(self):
        bf.CONFIG["instagram"] = {"accounts": ["@carolinavb"], "include_tagged_posts": True, "hashtags": []}
        fake_geo = {"Valley Hills Mall": (35.7206, -81.302), "Hickory Motor Speedway": (35.7128, -81.2534)}
        with mock.patch.object(bf, "http_json", side_effect=fake_http_json), \
             mock.patch.object(bf.GEO, "locate", side_effect=lambda q: next((v for k, v in fake_geo.items() if k in q), None)):
            events = bf.instagram_events()
        titles = sorted(e["title"] for e in events)
        self.assertEqual(len(events), 2, titles)
        self.assertIn("Carolina VB meet", titles)
        self.assertIn("Toy run car show", titles)
        meet = next(e for e in events if e["id"] == "ig-111")
        self.assertEqual(meet["host"], "@carolinavb")
        self.assertEqual(meet["url"], "https://instagram.com/p/111")
        self.assertTrue(meet["start"].endswith(("-05:00", "-04:00")))


if __name__ == "__main__":
    unittest.main()
