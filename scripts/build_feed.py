"""Builds public/events.json for the Car Meets Nearby app.

Sources (all optional, configured in config.json):
  • Instagram via the @bonestockvb professional account (Meta's official Graph API):
      - Business Discovery: recent posts from a list of local meet/club/shop accounts
      - Tags: posts where someone tagged @bonestockvb
      - Hashtag search (needs Meta App Review for "Instagram Public Content Access")
  • events_manual.json — events you add by hand
  • Extra iCal (.ics) calendars — club / track / Google Calendars

Runs on GitHub Actions; secrets come from the environment:
  IG_USER_ID       numeric Instagram professional account id for @bonestockvb
  IG_ACCESS_TOKEN  long-lived Page access token (see SETUP.md)
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from extract import extract, guess_category, guess_tags, find_fee  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "config.json").read_text())
TZ = ZoneInfo(CONFIG.get("timezone", "America/New_York"))
GRAPH = "https://graph.facebook.com/" + CONFIG.get("graph_api_version", "v26.0")
CACHE_FILE = ROOT / "cache" / "geocode.json"
OUT = ROOT / "public"
NOW = datetime.now(TZ)
HORIZON = NOW + timedelta(days=CONFIG.get("horizon_days", 180))
USER_AGENT = f"CarMeetsNearbyFeed/1.0 (+{CONFIG.get('contact', 'https://instagram.com/bonestockvb')})"

status: dict = {"generated": NOW.isoformat(), "sources": {}, "errors": []}


# ---------------------------------------------------------------- helpers

def http_json(url: str, params: dict | None = None) -> dict:
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        try:
            msg = json.loads(body)["error"]["message"]
        except Exception:
            msg = body[:300]
        raise RuntimeError(f"HTTP {e.code}: {msg}") from None


def http_text(url: str) -> str:
    url = re.sub(r"^webcal://", "https://", url)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", errors="replace")


def miles_between(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 3958.8 * 2 * math.asin(math.sqrt(h))


def in_regions(lat: float, lon: float) -> bool:
    return any(miles_between((lat, lon), (r["latitude"], r["longitude"])) <= r["radius_miles"]
               for r in CONFIG["regions"])


def stable_id(*parts: str) -> str:
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:16]


# ---------------------------------------------------------------- geocoding (OpenStreetMap Nominatim, cached)

class Geocoder:
    def __init__(self) -> None:
        self.cache: dict = json.loads(CACHE_FILE.read_text()) if CACHE_FILE.exists() else {}
        self.calls = 0
        self.budget = CONFIG.get("geocode_budget_per_run", 60)
        self.last = 0.0

    def locate(self, query: str) -> tuple[float, float] | None:
        key = " ".join(re.findall(r"[a-z0-9]+", query.lower()))
        if not key:
            return None
        if key in self.cache:
            hit = self.cache[key]
            return (hit[0], hit[1]) if hit else None
        if self.calls >= self.budget:
            return None
        wait = 1.1 - (time.time() - self.last)          # Nominatim policy: max 1 request/second
        if wait > 0:
            time.sleep(wait)
        self.last = time.time()
        self.calls += 1
        center = CONFIG["regions"][0]
        d = 2.5
        params = {
            "q": query, "format": "json", "limit": 1, "countrycodes": "us",
            "viewbox": f"{center['longitude']-d},{center['latitude']+d},{center['longitude']+d},{center['latitude']-d}",
        }
        try:
            res = http_json("https://nominatim.openstreetmap.org/search", params)
        except Exception as e:
            status["errors"].append(f"geocode '{query}': {e}")
            return None
        hit = [float(res[0]["lat"]), float(res[0]["lon"])] if res else None
        self.cache[key] = hit
        return (hit[0], hit[1]) if hit else None

    def save(self) -> None:
        CACHE_FILE.parent.mkdir(exist_ok=True)
        CACHE_FILE.write_text(json.dumps(self.cache, indent=0, sort_keys=True))


GEO = Geocoder()


def locate_text(place: str | None, address: str | None) -> tuple[float, float] | None:
    state = CONFIG.get("default_state_hint", "")
    for q in [address, place, f"{place}, {state}" if place and state else None]:
        if q:
            hit = GEO.locate(q)
            if hit:
                return hit
    return None


# ---------------------------------------------------------------- event model

def make_event(*, id: str, title: str, start: datetime, end: datetime | None, venue: str, address: str,
               lat: float, lon: float, host: str | None, description: str, fee: str | None,
               category: str, tags: list[str], url: str | None, image: str | None,
               approximate: bool = False) -> dict:
    return {
        "id": id, "title": title, "category": category,
        "start": start.isoformat(timespec="seconds"),
        "end": end.isoformat(timespec="seconds") if end else None,
        "venue": venue, "address": address, "latitude": round(lat, 6), "longitude": round(lon, 6),
        "host": host, "description": description.strip(), "fee": fee, "tags": tags,
        "recurrence": None, "url": url, "image": image, "going": 0,
        "approximate": approximate,
    }


def event_from_post(post: dict, source_label: str) -> dict | None:
    caption = post.get("caption") or ""
    ts = post.get("timestamp")
    if not caption or not ts:
        return None
    posted = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S%z")
    if posted < NOW - timedelta(days=CONFIG.get("post_max_age_days", 45)):
        return None
    ex = extract(caption, posted, TZ)
    if not ex.start or not (NOW - timedelta(hours=6) <= ex.start <= HORIZON):
        return None
    if CONFIG.get("require_car_keywords_for_hashtags") and source_label.startswith("#") and not ex.car_related:
        return None
    where = locate_text(ex.place, ex.address)
    if not where or not in_regions(*where):
        return None
    return make_event(
        id=f"ig-{post['id']}", title=ex.title, start=ex.start, end=ex.end,
        venue=ex.place or ex.address or "See post", address=ex.address or ex.place or "",
        lat=where[0], lon=where[1], host=source_label, description=caption, fee=ex.fee,
        category=ex.category, tags=ex.tags, url=post.get("permalink"),
        image=post.get("media_url") if post.get("media_type") != "VIDEO" else post.get("thumbnail_url"),
        approximate=ex.address is None,
    )


# ---------------------------------------------------------------- Instagram sources

MEDIA_FIELDS = "id,caption,permalink,timestamp,media_type,media_url,thumbnail_url"


def instagram_events() -> list[dict]:
    user = os.environ.get("IG_USER_ID", "").strip()
    token = os.environ.get("IG_ACCESS_TOKEN", "").strip()
    if not user or not token:
        status["sources"]["instagram"] = "skipped (IG_USER_ID / IG_ACCESS_TOKEN not set)"
        return []
    ig = CONFIG.get("instagram", {})
    events: list[dict] = []

    # 1) Accounts we follow for meet flyers (Business Discovery)
    found = 0
    for username in ig.get("accounts", []):
        username = username.lstrip("@").strip()
        if not username:
            continue
        try:
            data = http_json(f"{GRAPH}/{user}", {
                "fields": f"business_discovery.username({username}){{username,media.limit(25){{{MEDIA_FIELDS}}}}}",
                "access_token": token})
            posts = data.get("business_discovery", {}).get("media", {}).get("data", [])
            for p in posts:
                e = event_from_post(p, f"@{username}")
                if e:
                    events.append(e)
                    found += 1
        except Exception as e:
            status["errors"].append(f"@{username}: {e}")
    status["sources"]["instagram_accounts"] = found

    # 2) Posts that tag @bonestockvb
    if ig.get("include_tagged_posts", True):
        found = 0
        try:
            data = http_json(f"{GRAPH}/{user}/tags", {"fields": MEDIA_FIELDS + ",username", "limit": 50,
                                                     "access_token": token})
            for p in data.get("data", []):
                e = event_from_post(p, f"@{p.get('username', 'tagged')}")
                if e:
                    events.append(e)
                    found += 1
        except Exception as e:
            status["errors"].append(f"tagged posts: {e}")
        status["sources"]["instagram_tags"] = found

    # 3) Hashtags (max 30 unique per 7 days per account — keep the list short)
    found = 0
    ids = CONFIG.setdefault("_hashtag_ids", {})
    for tag in ig.get("hashtags", [])[:10]:
        tag = tag.lstrip("#").lower()
        try:
            if tag not in ids:
                res = http_json(f"{GRAPH}/ig_hashtag_search", {"user_id": user, "q": tag, "access_token": token})
                if not res.get("data"):
                    continue
                ids[tag] = res["data"][0]["id"]
            data = http_json(f"{GRAPH}/{ids[tag]}/recent_media", {"user_id": user, "fields": MEDIA_FIELDS,
                                                                  "limit": 50, "access_token": token})
            for p in data.get("data", []):
                e = event_from_post(p, f"#{tag}")
                if e:
                    events.append(e)
                    found += 1
        except Exception as e:
            status["errors"].append(f"#{tag}: {e}")
    status["sources"]["instagram_hashtags"] = found
    return events


# ---------------------------------------------------------------- manual events

def manual_events() -> list[dict]:
    path = ROOT / "events_manual.json"
    if not path.exists():
        return []
    out = []
    for raw in json.loads(path.read_text()).get("events", []):
        try:
            start = datetime.fromisoformat(raw["start"])
            start = start if start.tzinfo else start.replace(tzinfo=TZ)
            end = datetime.fromisoformat(raw["end"]) if raw.get("end") else None
            if end and not end.tzinfo:
                end = end.replace(tzinfo=TZ)
            if (end or start + timedelta(hours=3)) < NOW or start > HORIZON:
                continue
            lat, lon = raw.get("latitude"), raw.get("longitude")
            if lat is None or lon is None:
                hit = locate_text(raw.get("venue"), raw.get("address"))
                if not hit:
                    status["errors"].append(f"manual '{raw['title']}': couldn't find the address")
                    continue
                lat, lon = hit
            text = raw["title"] + " " + raw.get("description", "")
            out.append(make_event(
                id=f"manual-{raw.get('id') or stable_id(raw['title'], raw['start'])}",
                title=raw["title"], start=start, end=end, venue=raw.get("venue", ""),
                address=raw.get("address", ""), lat=lat, lon=lon, host=raw.get("host"),
                description=raw.get("description", ""), fee=raw.get("fee"),
                category=raw.get("category") or guess_category(text), tags=raw.get("tags") or guess_tags(text),
                url=raw.get("url"), image=raw.get("image")))
        except Exception as e:
            status["errors"].append(f"manual event {raw.get('title', '?')}: {e}")
    status["sources"]["manual"] = len(out)
    return out


# ---------------------------------------------------------------- extra iCal calendars

def ics_events() -> list[dict]:
    out = []
    for feed in CONFIG.get("ical_feeds", []):
        url = feed["url"] if isinstance(feed, dict) else feed
        name = feed.get("name") if isinstance(feed, dict) else None
        try:
            text = http_text(url)
        except Exception as e:
            status["errors"].append(f"calendar {url}: {e}")
            continue
        text = re.sub(r"\r?\n[ \t]", "", text)          # unfold
        for block in re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", text, re.S):
            props: dict[str, tuple[str, str]] = {}
            for line in block.strip().splitlines():
                if ":" not in line:
                    continue
                head, value = line.split(":", 1)
                key = head.split(";")[0].upper()
                props.setdefault(key, (head, value.strip()))
            unesc = lambda v: v.replace("\\n", "\n").replace("\\,", ",").replace("\\;", ";")  # noqa: E731
            start = parse_ics_date(*props.get("DTSTART", ("", "")))
            if not start or start > HORIZON:
                continue
            end = parse_ics_date(*props["DTEND"]) if "DTEND" in props else None
            if (end or start + timedelta(hours=3)) < NOW:
                continue
            summary = unesc(props.get("SUMMARY", ("", ""))[1])
            location = unesc(props.get("LOCATION", ("", ""))[1])
            desc = unesc(props.get("DESCRIPTION", ("", ""))[1])
            geo = props.get("GEO", ("", ""))[1]
            if geo and re.match(r"^-?\d+(\.\d+)?[;,]-?\d+(\.\d+)?$", geo):
                lat, lon = map(float, re.split(r"[;,]", geo))
            else:
                hit = GEO.locate(location) if location else None
                if not hit:
                    continue
                lat, lon = hit
            if not in_regions(lat, lon):
                continue
            text = summary + " " + desc
            out.append(make_event(
                id=f"ics-{stable_id(url, props.get('UID', ('', summary))[1])}",
                title=summary, start=start, end=end if end and end - start < timedelta(days=4) else None,
                venue=location.split(",")[0] if location else "", address=location, lat=lat, lon=lon,
                host=name, description=desc, fee=find_fee(desc), category=guess_category(text),
                tags=guess_tags(text), url=props.get("URL", ("", ""))[1] or None, image=None))
    status["sources"]["ical"] = len(out)
    return out


def parse_ics_date(head: str, value: str) -> datetime | None:
    value = value.strip()
    try:
        if "VALUE=DATE" in head.upper() or len(value) == 8:
            d = datetime.strptime(value[:8], "%Y%m%d")
            return d.replace(hour=9, tzinfo=TZ)
        if value.endswith("Z"):
            return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc).astimezone(TZ)
        m = re.search(r"TZID=([^;:]+)", head)
        zone = ZoneInfo(m.group(1)) if m else TZ
        return datetime.strptime(value[:15], "%Y%m%dT%H%M%S").replace(tzinfo=zone)
    except Exception:
        return None


# ---------------------------------------------------------------- output

def dedupe(events: list[dict]) -> list[dict]:
    seen: dict[str, dict] = {}
    for e in events:
        key = re.sub(r"[^a-z]", "", e["title"].lower())[:40] + e["start"][:10]
        best = seen.get(key)
        # Prefer an exact address and a longer description.
        if not best or (best["approximate"] and not e["approximate"]) or \
                (best["approximate"] == e["approximate"] and len(e["description"]) > len(best["description"])):
            seen[key] = e
    return sorted(seen.values(), key=lambda e: e["start"])


def write_outputs(events: list[dict]) -> None:
    OUT.mkdir(exist_ok=True)
    (OUT / "events.json").write_text(json.dumps({"generated": NOW.isoformat(), "events": events}, indent=1))
    status["total_events"] = len(events)
    status["geocode_calls"] = GEO.calls
    (OUT / "status.json").write_text(json.dumps(status, indent=1))
    rows = "\n".join(
        f"<tr><td>{datetime.fromisoformat(e['start']).strftime('%a %b %d %I:%M %p')}</td>"
        f"<td>{escape(e['title'])}</td><td>{escape(e['venue'])}</td><td>{escape(e['host'] or '')}</td></tr>"
        for e in events)
    errors = "".join(f"<li>{escape(x)}</li>" for x in status["errors"]) or "<li>None</li>"
    (OUT / "index.html").write_text(f"""<!doctype html><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Car Meets Nearby feed</title>
<style>body{{font:15px -apple-system,system-ui,sans-serif;margin:24px;max-width:960px}}
table{{border-collapse:collapse;width:100%}}td,th{{border-bottom:1px solid #ddd;padding:6px;text-align:left}}</style>
<h1>Car Meets Nearby — community feed</h1>
<p>{len(events)} upcoming events · updated {NOW.strftime('%b %d, %Y %I:%M %p %Z')} ·
<a href="events.json">events.json</a> · <a href="status.json">status.json</a></p>
<table><tr><th>When</th><th>Event</th><th>Where</th><th>Source</th></tr>{rows}</table>
<h3>Problems on the last run</h3><ul>{errors}</ul>""")


def escape(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def main() -> int:
    events: list[dict] = []
    for fn in (manual_events, ics_events, instagram_events):
        try:
            events += fn()
        except Exception as e:  # one broken source never blocks the others
            status["errors"].append(f"{fn.__name__}: {e}")
    events = dedupe(events)
    GEO.save()
    write_outputs(events)
    print(json.dumps(status, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
