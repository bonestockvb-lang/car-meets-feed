"""Builds the national Car Meets Nearby event database (lower 48 states + DC).

Every run (GitHub Actions, every 6 hours):
  1. Reads public calendars: CruiseInFinder (one per state), American Collectors' national car-show
     calendar, MotorsportReg (track days, autocross, HPDE), plus any extra calendars in config.json.
  2. Reads Instagram through the @bonestockvb professional account (official Graph API), if set up.
  3. Adds hand-entered events from events_manual.json.
  4. Places every event on the map (Census geocoder → Census city centres → OpenStreetMap), works out
     its state and local time zone, and moves repeating meets to their next real date.
  5. Writes public/v2/manifest.json plus one file per state (public/v2/states/NC.json …).
     The app reads the manifest and downloads only the states near the user, and only when they change.

Secrets (environment): IG_USER_ID, IG_ACCESS_TOKEN — see SETUP.md. Everything else is public data.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from extract import extract, guess_category, guess_tags, find_fee  # noqa: E402
from icsparse import (ICalItem, describe_rrule, next_from_rrule, next_from_text, parse_ics,  # noqa: E402
                      recurrence_hint)
from usgeo import (LOWER48, STATE_NAMES, Geocoder, Places, in_lower48_box, miles_between,  # noqa: E402
                   parse_address, zone_for)

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "config.json").read_text())
TZ = ZoneInfo(CONFIG.get("timezone", "America/New_York"))       # only for captions with no place yet
GRAPH = "https://graph.facebook.com/" + CONFIG.get("graph_api_version", "v26.0")
CACHE = ROOT / "cache"
OUT = ROOT / "public"
NOW = datetime.now(timezone.utc)
HORIZON = NOW + timedelta(days=CONFIG.get("horizon_days", 240))
USER_AGENT = f"CarMeetsNearbyFeed/2.0 (+{CONFIG.get('contact', 'https://instagram.com/bonestockvb')})"
EXCLUDE = re.compile("|".join(CONFIG.get("exclude_title_patterns", [])) or r"(?!x)x", re.I)

status: dict = {"generated": NOW.isoformat(timespec="seconds"), "sources": {}, "errors": []}


def note_error(msg: str) -> None:
    if len(status["errors"]) < 200:
        status["errors"].append(msg)


# ---------------------------------------------------------------- network

def http_bytes(url: str, timeout: int = 45) -> bytes:
    url = re.sub(r"^webcal://", "https://", url)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/calendar,*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def http_text(url: str) -> str:
    return http_bytes(url).decode("utf-8", errors="replace")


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


OFFLINE = bool(os.environ.get("CMN_OFFLINE"))               # tests: never touch the network
PLACES = Places(CACHE / "places.json", fetch=None if OFFLINE else (lambda u: http_bytes(u, timeout=120)))
GEO = Geocoder(CACHE / "geocode.json", PLACES, USER_AGENT,
               nominatim_budget=CONFIG.get("nominatim_budget_per_run", 400), log=note_error)


def stable_id(*parts: str) -> str:
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:16]


def in_coverage(lat: float, lon: float, state: str | None) -> bool:
    if state not in LOWER48 or not in_lower48_box(lat, lon):
        return False
    regions = CONFIG.get("regions") or []
    return not regions or any(miles_between((lat, lon), (r["latitude"], r["longitude"])) <= r["radius_miles"]
                              for r in regions)


# ---------------------------------------------------------------- event model

def make_event(*, id: str, title: str, start: datetime, end: datetime | None, venue: str, address: str,
               lat: float, lon: float, state: str, host: str | None, description: str, fee: str | None,
               category: str, tags: list[str], url: str | None, image: str | None, source: str,
               approximate: bool = False, recurrence: str | None = None, all_day: bool = False) -> dict:
    return {
        "id": id, "title": title.strip()[:160], "category": category,
        "start": start.isoformat(timespec="seconds"),
        "end": end.isoformat(timespec="seconds") if end else None,
        "all_day": all_day,
        "venue": venue, "address": address, "latitude": round(lat, 6), "longitude": round(lon, 6),
        "state": state, "host": host, "description": description.strip()[:4000], "fee": fee, "tags": tags,
        "recurrence": recurrence, "url": url, "image": image, "going": 0,
        "approximate": approximate, "source": source,
    }


# ---------------------------------------------------------------- calendars

def calendar_sources() -> list[dict]:
    src = CONFIG.get("sources", {})
    out: list[dict] = []
    if src.get("cruiseinfinder", True):
        for code, name in sorted(STATE_NAMES.items()):
            slug = name.lower().replace(" ", "-")
            out.append({"name": "CruiseInFinder", "url": f"https://cruiseinfinder.com/ics/state/{slug}.ics",
                        "kind": "calendar", "label": f"CruiseInFinder {code}"})
    pages = int(src.get("american_collectors_pages", 30))
    base = "https://americancollectors.com/events-calendar/list/"
    for n in range(1, pages + 1):
        out.append({"name": "American Collectors car show calendar", "kind": "calendar",
                    "url": base + ("?ical=1" if n == 1 else f"page/{n}/?ical=1"), "label": "American Collectors"})
    if src.get("motorsportreg", True):
        # MotorsportReg returns at most 25 events per request, so the country is covered by
        # overlapping circles around ZIP codes (duplicates are dropped by UID).
        radius = int(src.get("motorsportreg_radius", 125))
        zips = src.get("motorsportreg_zips") or [""]
        for z in zips:
            q = f"?zip={z}&radius={radius}" if z else ""
            out.append({"name": "MotorsportReg", "kind": "track", "label": "MotorsportReg",
                        "url": "https://www.motorsportreg.com/index.cfm/event/calendar.ical" + q})
    for f in CONFIG.get("ical_feeds", []):
        f = {"url": f} if isinstance(f, str) else dict(f)
        f.setdefault("name", urllib.parse.urlparse(f["url"]).netloc)
        f.setdefault("kind", "calendar")
        f.setdefault("label", f["name"])
        out.append(f)
    return out


def fetch_all(sources: list[dict]) -> list[tuple[dict, list[ICalItem]]]:
    def one(s: dict):
        try:
            return s, parse_ics(http_text(s["url"])), None
        except urllib.error.HTTPError as e:
            return s, [], None if e.code == 404 else f"{s['label']}: HTTP {e.code}"
        except Exception as e:
            return s, [], f"{s['label']}: {e}"
    results = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for s, items, err in pool.map(one, sources):
            if err:
                note_error(err)
            results.append((s, items))
            st = status["sources"].setdefault(s["label"], {"listed": 0, "kept": 0})
            st["listed"] += len(items)
    return results


def rough_time(w) -> datetime:
    return w.aware if w.aware else w.naive.replace(tzinfo=timezone.utc)


def calendar_events() -> list[dict]:
    fetched = fetch_all(calendar_sources())
    seen_uids: set[str] = set()
    candidates: list[tuple[dict, ICalItem]] = []
    for src, items in fetched:
        for it in items:
            if it.uid in seen_uids or EXCLUDE.search(it.summary):
                continue
            seen_uids.add(it.uid)
            s = rough_time(it.start)
            e = rough_time(it.end) if it.end else s + timedelta(hours=4)
            if not it.rrule and (e < NOW - timedelta(days=1) or s > HORIZON + timedelta(days=1)):
                continue
            if not it.location and not it.geo:
                continue
            candidates.append((src, it))

    # Place everything; soonest first so the OpenStreetMap budget goes to the nearest-in-time events.
    candidates.sort(key=lambda c: rough_time(c[1].start))
    texts = [it.location for _, it in candidates if not it.geo and it.location]
    hits = GEO.locate_many(texts)

    out = []
    for src, it in candidates:
        if it.geo:
            lat, lon = it.geo
            state = parse_address(it.location)["state"] or PLACES.state_at(lat, lon)
            approximate = False
        else:
            hit = hits.get(it.location)
            if not hit:
                continue
            lat, lon, state, precision = hit
            approximate = precision == "city"
        if not in_coverage(lat, lon, state):
            continue
        zone = zone_for(state, lat, lon)
        start = it.start.localize(zone)
        end = it.end.localize(zone) if it.end else None
        if end and it.end.all_day and end > start:
            end = end - timedelta(days=1) + timedelta(hours=8)    # DTEND of all-day is exclusive
        text = f"{it.summary} {it.description}"
        recurrence = None

        if it.rrule:
            dur = end - start if end and timedelta(0) < end - start < timedelta(days=1) else None
            nxt = next_from_rrule(start, it.rrule, NOW - (dur or timedelta(hours=3)), HORIZON)
            if not nxt:
                continue
            recurrence = describe_rrule(it.rrule, start)
            start, end = nxt, (nxt + dur if dur else None)
        elif end and end - start > timedelta(days=4):              # a series written as one long listing
            if end < NOW:
                continue
            if start < NOW:
                nxt = next_from_text(text, start, end, NOW)
                if not nxt:
                    continue
                start = nxt
            recurrence = recurrence_hint(text)
            if not recurrence:
                continue
            end = None
        else:
            if (end or start + timedelta(hours=3)) < NOW or start > HORIZON:
                continue
        if start > HORIZON:
            continue

        parts = parse_address(it.location)
        venue = parts["venue"] or it.location.split(",")[0].strip() or "See listing"
        address = ", ".join(p for p in (parts["street"], parts["city"],
                                        f"{parts['state'] or ''} {parts['zip'] or ''}".strip()) if p) or it.location
        out.append(make_event(
            id=f"ics-{stable_id(src['name'], it.uid)}", title=it.summary, start=start,
            end=end if end and end > start else None, all_day=it.start.all_day,
            venue=venue, address=address, lat=lat, lon=lon, state=state, host=src["name"],
            description=it.description, fee=find_fee(it.description), category=guess_category(text + " " + " ".join(it.categories)),
            tags=guess_tags(text), url=it.url, image=None, source=src["kind"],
            approximate=approximate, recurrence=recurrence))
        status["sources"][src["label"]]["kept"] += 1
    return collapse_series(out)


def collapse_series(events: list[dict]) -> list[dict]:
    """Some calendars list every date of a weekly meet out to 2028. Keep the next few dates of each
    series and label how often it repeats ("Every Saturday", "Every other Friday", "Monthly")."""
    keep = int(CONFIG.get("max_occurrences_per_series", 4))
    series: dict[tuple, list[dict]] = {}
    for e in events:
        key = (e["host"], re.sub(r"[^a-z0-9]", "", e["title"].lower()), round(e["latitude"], 2), round(e["longitude"], 2))
        series.setdefault(key, []).append(e)
    out = []
    for evs in series.values():
        evs.sort(key=lambda e: e["start"])
        if len(evs) >= 2 and not evs[0]["recurrence"]:
            d0, d1 = (datetime.fromisoformat(evs[i]["start"]) for i in (0, 1))
            gap = (d1.date() - d0.date()).days
            day = d0.strftime("%A")
            label = {7: f"Every {day}", 14: f"Every other {day}"}.get(gap)
            if not label and 28 <= gap <= 31:
                label = "Monthly"
            if label:
                for e in evs:
                    e["recurrence"] = label
        out += evs[:keep]
    return out


# ---------------------------------------------------------------- Instagram

MEDIA_FIELDS = "id,caption,permalink,timestamp,media_type,media_url,thumbnail_url"


def locate_text(place: str | None, address: str | None, state_hint: str | None = None):
    for q in [address, place, f"{place}, {state_hint}" if place and state_hint else None]:
        if q:
            hit = GEO.locate_many([q], hints={q: state_hint} if state_hint else None).get(q)
            if hit:
                return hit
    return None


def event_from_post(post: dict, source_label: str, state_hint: str | None = None) -> dict | None:
    caption = post.get("caption") or ""
    ts = post.get("timestamp")
    if not caption or not ts:
        return None
    posted = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S%z")
    if posted < NOW - timedelta(days=CONFIG.get("post_max_age_days", 45)):
        return None
    ex = extract(caption, posted, TZ)
    if not ex.start:
        return None
    if source_label.startswith("#") and CONFIG.get("require_car_keywords_for_hashtags") and not ex.car_related:
        return None
    hit = locate_text(ex.place, ex.address, state_hint)
    if not hit:
        return None
    lat, lon, state, precision = hit
    if not in_coverage(lat, lon, state):
        return None
    zone = zone_for(state, lat, lon)
    start = ex.start.replace(tzinfo=zone)                 # caption times are local wall-clock times
    end = ex.end.replace(tzinfo=zone) if ex.end else None
    if not (NOW - timedelta(hours=6) <= start <= HORIZON):
        return None
    return make_event(
        id=f"ig-{post['id']}", title=ex.title, start=start, end=end,
        venue=ex.place or ex.address or "See post", address=ex.address or ex.place or "",
        lat=lat, lon=lon, state=state, host=source_label, description=caption, fee=ex.fee,
        category=ex.category, tags=ex.tags, url=post.get("permalink"),
        image=post.get("media_url") if post.get("media_type") != "VIDEO" else post.get("thumbnail_url"),
        source="instagram", approximate=ex.address is None or precision == "city")


def instagram_events() -> list[dict]:
    user = os.environ.get("IG_USER_ID", "").strip()
    token = os.environ.get("IG_ACCESS_TOKEN", "").strip()
    if not user or not token:
        status["sources"]["Instagram"] = "skipped (IG_USER_ID / IG_ACCESS_TOKEN not set)"
        return []
    ig = CONFIG.get("instagram", {})
    events: list[dict] = []

    found = 0
    for acct in ig.get("accounts", []):
        username = (acct["username"] if isinstance(acct, dict) else acct).lstrip("@").strip()
        hint = acct.get("state") if isinstance(acct, dict) else None
        if not username:
            continue
        try:
            data = http_json(f"{GRAPH}/{user}", {
                "fields": f"business_discovery.username({username}){{username,media.limit(25){{{MEDIA_FIELDS}}}}}",
                "access_token": token})
            for p in data.get("business_discovery", {}).get("media", {}).get("data", []):
                e = event_from_post(p, f"@{username}", hint)
                if e:
                    events.append(e)
                    found += 1
        except Exception as e:
            note_error(f"@{username}: {e}")
    status["sources"]["Instagram accounts"] = found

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
            note_error(f"tagged posts: {e}")
        status["sources"]["Instagram tags"] = found

    found = 0
    ids = CONFIG.setdefault("_hashtag_ids", {})
    for tag in ig.get("hashtags", [])[:10]:                 # Meta allows 30 unique hashtags per 7 days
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
            note_error(f"#{tag}: {e}")
    status["sources"]["Instagram hashtags"] = found
    return events


# ---------------------------------------------------------------- hand-entered events

def manual_events() -> list[dict]:
    path = ROOT / "events_manual.json"
    if not path.exists():
        return []
    out = []
    for raw in json.loads(path.read_text()).get("events", []):
        try:
            if raw.get("latitude") is not None and raw.get("longitude") is not None:
                lat, lon = float(raw["latitude"]), float(raw["longitude"])
                state = raw.get("state") or parse_address(raw.get("address", ""))["state"] or PLACES.state_at(lat, lon)
            else:
                hit = locate_text(raw.get("venue"), raw.get("address"), raw.get("state"))
                if not hit:
                    note_error(f"manual '{raw['title']}': couldn't find the address")
                    continue
                lat, lon, state, _ = hit
            zone = zone_for(state, lat, lon)
            start = datetime.fromisoformat(raw["start"])
            start = start if start.tzinfo else start.replace(tzinfo=zone)
            end = datetime.fromisoformat(raw["end"]) if raw.get("end") else None
            if end and not end.tzinfo:
                end = end.replace(tzinfo=zone)
            if (end or start + timedelta(hours=3)) < NOW or start > HORIZON:
                continue
            text = raw["title"] + " " + raw.get("description", "")
            out.append(make_event(
                id=f"manual-{raw.get('id') or stable_id(raw['title'], raw['start'])}",
                title=raw["title"], start=start, end=end, venue=raw.get("venue", ""),
                address=raw.get("address", ""), lat=lat, lon=lon, state=state, host=raw.get("host"),
                description=raw.get("description", ""), fee=raw.get("fee"),
                category=raw.get("category") or guess_category(text), tags=raw.get("tags") or guess_tags(text),
                url=raw.get("url"), image=raw.get("image"), source="manual", recurrence=raw.get("recurrence")))
        except Exception as e:
            note_error(f"manual event {raw.get('title', '?')}: {e}")
    status["sources"]["Manual"] = len(out)
    return out


# ---------------------------------------------------------------- output

SOURCE_RANK = {"manual": 0, "instagram": 1, "track": 2, "calendar": 3}


def dedupe(events: list[dict]) -> list[dict]:
    """Same title, same day, within 25 miles → one event (keeps the most precise, most detailed copy)."""
    groups: dict[str, list[dict]] = {}
    for e in events:
        key = re.sub(r"[^a-z0-9]", "", e["title"].lower())[:40] + e["start"][:10]
        bucket = groups.setdefault(key, [])
        for i, other in enumerate(bucket):
            if miles_between((e["latitude"], e["longitude"]), (other["latitude"], other["longitude"])) <= 25:
                better = (e["approximate"], SOURCE_RANK.get(e["source"], 9), -len(e["description"])) < \
                         (other["approximate"], SOURCE_RANK.get(other["source"], 9), -len(other["description"]))
                if better:
                    bucket[i] = e
                break
        else:
            bucket.append(e)
    return sorted((e for b in groups.values() for e in b), key=lambda e: e["start"])


def stamp_first_seen(events: list[dict]) -> None:
    """Remember when each event first appeared, so the app can say "new" and notify."""
    path = CACHE / "first_seen.json"
    seen: dict[str, list[str]] = json.loads(path.read_text()) if path.exists() else {}
    now = NOW.isoformat(timespec="seconds")
    for e in events:
        rec = seen.setdefault(e["id"], [now, now])
        rec[1] = now
        e["first_seen"] = rec[0]
    cutoff = (NOW - timedelta(days=120)).isoformat()
    seen = {k: v for k, v in seen.items() if v[1] >= cutoff}
    path.write_text(json.dumps(seen, separators=(",", ":"), sort_keys=True))


def write_outputs(events: list[dict]) -> None:
    v2 = OUT / "v2" / "states"
    v2.mkdir(parents=True, exist_ok=True)
    by_state: dict[str, list[dict]] = {}
    for e in events:
        by_state.setdefault(e["state"], []).append(e)

    manifest = {"version": 2, "generated": NOW.isoformat(timespec="seconds"), "total": len(events),
                "coverage": "lower48", "refresh_hours": CONFIG.get("refresh_hours", 6), "states": {}}
    for st, evs in sorted(by_state.items()):
        body = json.dumps(evs, separators=(",", ":"), sort_keys=True)
        digest = hashlib.sha1(body.encode()).hexdigest()[:12]
        (v2 / f"{st}.json").write_text(
            '{"state":"%s","hash":"%s","generated":"%s","events":%s}' % (st, digest, manifest["generated"], body))
        lats = [e["latitude"] for e in evs]
        lons = [e["longitude"] for e in evs]
        manifest["states"][st] = {
            "count": len(evs), "hash": digest, "file": f"states/{st}.json",
            "bbox": [round(min(lats), 3), round(min(lons), 3), round(max(lats), 3), round(max(lons), 3)],
            "newest": max(e["first_seen"] for e in evs)}
    (OUT / "v2" / "manifest.json").write_text(json.dumps(manifest, indent=1))
    (OUT / "events.json").write_text(json.dumps({"generated": manifest["generated"], "events": events},
                                                separators=(",", ":")))

    status["total_events"] = len(events)
    status["states_covered"] = len(by_state)
    status["geocoding"] = GEO.stats | {"nominatim_calls": GEO.nominatim_calls}
    (OUT / "status.json").write_text(json.dumps(status, indent=1))

    rows = "".join(f"<tr><td>{st}</td><td>{STATE_NAMES.get(st, st)}</td><td>{m['count']}</td></tr>"
                   for st, m in manifest["states"].items())
    newest = sorted(events, key=lambda e: e["first_seen"], reverse=True)[:40]
    new_rows = "".join(f"<tr><td>{e['start'][:10]}</td><td>{esc(e['title'])}</td><td>{esc(e['venue'])}</td>"
                       f"<td>{e['state']}</td></tr>" for e in newest)
    errors = "".join(f"<li>{esc(x)}</li>" for x in status["errors"][:50]) or "<li>None</li>"
    (OUT / "index.html").write_text(f"""<!doctype html><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Car Meets Nearby — national feed</title>
<style>body{{font:15px -apple-system,system-ui,sans-serif;margin:24px;max-width:960px}}
table{{border-collapse:collapse;width:100%;margin-bottom:24px}}td,th{{border-bottom:1px solid #ddd;padding:5px;text-align:left}}</style>
<h1>Car Meets Nearby — national event feed</h1>
<p>{len(events)} upcoming events in {len(by_state)} states · updated {NOW.strftime('%b %d, %Y %H:%M UTC')} ·
<a href="v2/manifest.json">manifest</a> · <a href="status.json">status</a></p>
<h3>Newest listings</h3><table><tr><th>Date</th><th>Event</th><th>Where</th><th>State</th></tr>{new_rows}</table>
<h3>By state</h3><table><tr><th></th><th>State</th><th>Events</th></tr>{rows}</table>
<h3>Problems on the last run</h3><ul>{errors}</ul>""")


def esc(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def main() -> int:
    events: list[dict] = []
    for fn in (manual_events, calendar_events, instagram_events):
        try:
            events += fn()
        except Exception as e:                    # one broken source never blocks the others
            note_error(f"{fn.__name__}: {type(e).__name__}: {e}")
    events = dedupe(events)
    stamp_first_seen(events)
    GEO.save()
    write_outputs(events)
    print(json.dumps({k: v for k, v in status.items() if k != "errors"}, indent=1))
    print(f"{len(status['errors'])} problems (see status.json)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
