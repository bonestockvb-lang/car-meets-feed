"""US location helpers for the national feed — standard library only.

Finds coordinates and the state for event locations in this order:
  1. the on-disk cache (cache/geocode.json)
  2. U.S. Census batch geocoder for street addresses (free, no key, up to 10,000 per request)
  3. Census Gazetteer place centroids for "City, ST" (offline after one download; marked approximate)
  4. OpenStreetMap Nominatim for venue names (1 request/second, limited budget per run)
Also maps a point to its state and its local time zone.
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
import time
import urllib.parse
import urllib.request
import uuid
import zipfile
from datetime import date, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

STATE_NAMES = {
    "AL": "Alabama", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado",
    "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia",
    "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky",
    "LA": "Louisiana", "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan",
    "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska",
    "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon",
    "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota",
    "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington",
    "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
}
LOWER48 = set(STATE_NAMES)                       # 48 contiguous states + DC
OTHER_CODES = {"AK", "HI", "PR", "VI", "GU", "AS", "MP"}
NAME_TO_CODE = {v.lower(): k for k, v in STATE_NAMES.items()} | {"alaska": "AK", "hawaii": "HI",
                                                                 "puerto rico": "PR", "washington dc": "DC",
                                                                 "washington d.c.": "DC"}

ZONES = {
    "America/New_York": "CT DE DC FL GA IN KY ME MD MA MI NH NJ NY NC OH PA RI SC TN VT VA WV",
    "America/Chicago": "AL AR IL IA KS LA MN MS MO NE ND OK SD TX WI",
    "America/Denver": "CO MT NM UT WY ID",
    "America/Phoenix": "AZ",
    "America/Los_Angeles": "CA NV OR WA",
}
STATE_ZONE = {st: z for z, sts in ZONES.items() for st in sts.split()}


def zone_for(state: str | None, lat: float | None = None, lon: float | None = None) -> ZoneInfo:
    """Local time zone, including the main split states (approximate lines are fine here)."""
    z = STATE_ZONE.get(state or "", "America/New_York")
    if lat is not None and lon is not None:
        c, m, e, p = "America/Chicago", "America/Denver", "America/New_York", "America/Los_Angeles"
        if state == "TN" and lon < -85.0 and not (lat < 35.3 and lon > -85.45):
            z = c
        elif state == "KY" and lon < -86.0:
            z = c
        elif state == "IN" and lon < -86.7 and (lat > 41.0 or lat < 38.5):
            z = c
        elif state == "FL" and lon < -85.0 and lat > 29.6:
            z = c
        elif state == "MI" and lon < -87.6 and lat > 45.5:
            z = c
        elif state == "TX" and lon < -104.9:
            z = m
        elif state == "NE" and lon < -101.25:
            z = m
        elif state == "KS" and lon < -101.5:
            z = m
        elif state == "ND" and lon < -101.3 and lat < 47.6:
            z = m
        elif state == "SD" and lon < -100.5:
            z = m
        elif state == "ID" and lat > 45.4:
            z = p
        elif state == "OR" and lon > -118.0 and lat < 44.5:
            z = m
        elif state in (None, "") and lon < -87.5:
            z = c
    return ZoneInfo(z)


def in_lower48_box(lat: float, lon: float) -> bool:
    return 24.3 <= lat <= 49.5 and -125.0 <= lon <= -66.8


def miles_between(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 3958.8 * 2 * math.asin(math.sqrt(h))


# ---------------------------------------------------------------- address parsing

_STATE_PART = re.compile(r"^(?:(?P<city>.*?)\s+)?(?P<st>[A-Za-z]{2}|[A-Za-z .]{4,24}?)\.?(?:\s+(?P<zip>\d{5})(?:-\d{4})?)?$")
_STREET = re.compile(r"^\d+[A-Za-z]?(?:-\d+)?\s+\S")
_ZIP_PART = re.compile(r"(?:[A-Za-z .]+\s)?(\d{5})(?:-\d{4})?")     # "28602", "NC 28602", "Maryland 20872"
_STATE_ZIP = re.compile(r"[A-Za-z]{2}\s+\d{5}(?:-\d{4})?")


def norm_city(name: str) -> str:
    s = name.lower().replace("&", " and ")
    s = re.sub(r"\bsaint\b|\bst\.", "st", s)
    s = re.sub(r"\bmount\b|\bmt\.", "mt", s)
    s = re.sub(r"\bfort\b|\bft\.", "ft", s)
    s = re.sub(r"\btwp\b|\btownship\b", "", s)
    return " ".join(re.findall(r"[a-z0-9]+", s))


def state_code(token: str) -> str | None:
    t = re.sub(r"\s+(US|USA|U\.S\.A?\.?)$", "", token.strip(), flags=re.I).strip(" .")
    if len(t) == 2 and (t.upper() in LOWER48 or t.upper() in OTHER_CODES):
        return t.upper()
    return NAME_TO_CODE.get(t.lower())


def parse_address(text: str) -> dict:
    """Split 'Venue, 123 Main St, Hickory, NC 28602, USA' into parts. Missing parts are None."""
    out = {"venue": None, "street": None, "city": None, "state": None, "zip": None}
    parts = [p.strip() for p in re.split(r",|\n", text or "") if p.strip()]
    parts = [p for p in parts if p.lower().strip(" .") not in ("usa", "us", "united states", "united states of america")]
    # Calendars often repeat pieces: "…, Rockville, MD, MD" or "…, MD 20851, Maryland, Rockville, MD".
    collapsed: list[str] = []
    for p in parts:
        if not collapsed or p.lower() != collapsed[-1].lower():
            collapsed.append(p)
    parts = collapsed
    if not parts:
        return out
    for p in parts:
        z = _ZIP_PART.fullmatch(p)
        if z:
            out["zip"] = z.group(1)
    for i in range(len(parts) - 1, -1, -1):
        raw = re.sub(r"\s+(US|USA)$", "", parts[i], flags=re.I).strip()
        zip_only = re.fullmatch(r"\d{5}(?:-\d{4})?", raw)
        if zip_only:
            out["zip"] = raw[:5]
            continue
        m = _STATE_PART.match(raw)
        if not m:
            continue
        code = state_code(m.group("st"))
        if not code:
            # "Hickory NC 28602" in one part
            m2 = re.match(r"^(.*\S)\s+([A-Za-z]{2})(?:\s+(\d{5})(?:-\d{4})?)?$", raw)
            if m2 and state_code(m2.group(2)):
                code, city_inline, z = state_code(m2.group(2)), m2.group(1), m2.group(3)
            else:
                continue
        else:
            city_inline, z = m.group("city"), m.group("zip")
        out["state"] = code
        out["zip"] = z or out["zip"]
        before = parts[:i]
        if city_inline and not _STREET.match(city_inline):
            out["city"] = city_inline
        elif before and not _STREET.match(before[-1]):
            out["city"] = before[-1]
            before = before[:-1]
        elif city_inline:
            before = before + [city_inline]
        for p in before:
            if _STREET.match(p):
                out["street"] = p
                break
        city_l = (out["city"] or "").lower()
        rest = [p for p in before if p != out["street"] and p.lower() != city_l and not state_code(p)
                and not _ZIP_PART.fullmatch(p) and not _STATE_ZIP.fullmatch(p)]
        if rest:
            out["venue"] = rest[0]
        break
    if not out["state"]:
        out["venue"] = parts[0]
        if len(parts) > 1 and not _STREET.match(parts[-1]):
            out["city"] = parts[-1]
        for p in parts:
            if _STREET.match(p):
                out["street"] = p
                break
    return out


# ---------------------------------------------------------------- Census Gazetteer (city centroids)

GAZETTEER_URLS = [f"https://www2.census.gov/geo/docs/maps-data/data/gazetteer/{y}_Gazetteer/{y}_Gaz_place_national.zip"
                  for y in (2025, 2024, 2023)]
_LSAD = re.compile(r"\s+(city and borough|consolidated government|metropolitan government|unified government|"
                   r"urban county|city|town|village|CDP|borough|municipality|corporation|comunidad|zona urbana)"
                   r"(\s*\(.*\))?$", re.I)


def build_places(raw_tsv: str) -> dict[str, list[float]]:
    rows = csv.reader(io.StringIO(raw_tsv), delimiter="\t")
    header = [h.strip().upper() for h in next(rows)]
    i_st, i_name = header.index("USPS"), header.index("NAME")
    i_lat, i_lon = header.index("INTPTLAT"), header.index("INTPTLONG")
    places: dict[str, list[float]] = {}
    for r in rows:
        if len(r) <= max(i_lat, i_lon):
            continue
        st = r[i_st].strip()
        if st not in LOWER48:
            continue
        original = r[i_name].strip()
        name = _LSAD.sub("", original).replace(" (balance)", "")
        point = [round(float(r[i_lat]), 5), round(float(r[i_lon]), 5)]
        places.setdefault(f"{st}|{norm_city(name)}", point)
        # Consolidated city-counties ("Nashville-Davidson", "Louisville/Jefferson County") also by short name.
        if re.search(r"government|\(balance\)", original, re.I):
            short = re.split(r"[-/]", name)[0]
            places.setdefault(f"{st}|{norm_city(short)}", point)
    return places


class Places:
    def __init__(self, path: Path, fetch=None) -> None:
        self.path = path
        self.data: dict[str, list[float]] = {}
        if path.exists():
            self.data = json.loads(path.read_text())
        elif fetch:
            for url in GAZETTEER_URLS:
                try:
                    blob = fetch(url)
                    with zipfile.ZipFile(io.BytesIO(blob)) as z:
                        name = next(n for n in z.namelist() if n.endswith(".txt"))
                        self.data = build_places(z.read(name).decode("latin-1"))
                    if self.data:
                        path.parent.mkdir(exist_ok=True)
                        path.write_text(json.dumps(self.data, separators=(",", ":"), sort_keys=True))
                        break
                except Exception:
                    continue
        self._grid: dict[tuple[int, int], list[tuple[float, float, str]]] | None = None

    def city(self, city: str | None, state: str | None) -> tuple[float, float] | None:
        if not city or not state:
            return None
        hit = self.data.get(f"{state}|{norm_city(city)}")
        return (hit[0], hit[1]) if hit else None

    def state_at(self, lat: float, lon: float) -> str | None:
        """State of the nearest Census place — good enough to file a point under a state."""
        if not self.data:
            return None
        if self._grid is None:
            self._grid = {}
            for key, (a, b) in self.data.items():
                self._grid.setdefault((int(a), int(b)), []).append((a, b, key[:2]))
        best, best_d = None, 1e9
        for r in (0, 1, 2):
            for di in range(-r, r + 1):
                for dj in range(-r, r + 1):
                    for a, b, st in self._grid.get((int(lat) + di, int(lon) + dj), []):
                        d = (a - lat) ** 2 + ((b - lon) * math.cos(math.radians(lat))) ** 2
                        if d < best_d:
                            best, best_d = st, d
            if best:
                return best
        return None


# ---------------------------------------------------------------- Census batch geocoder

CENSUS_BATCH = "https://geocoding.geo.census.gov/geocoder/locations/addressbatch"


def census_body(rows: list[tuple[str, str, str, str, str]]) -> tuple[bytes, str]:
    buf = io.StringIO()
    w = csv.writer(buf)
    for r in rows:
        w.writerow(r)
    boundary = "----cmn" + uuid.uuid4().hex
    parts = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="benchmark"\r\n\r\nPublic_AR_Current\r\n',
        f'--{boundary}\r\nContent-Disposition: form-data; name="addressFile"; filename="addresses.csv"\r\n'
        f"Content-Type: text/csv\r\n\r\n{buf.getvalue()}\r\n",
        f"--{boundary}--\r\n",
    ]
    return "".join(parts).encode(), boundary


def parse_census(text: str) -> dict[str, tuple[float, float]]:
    out = {}
    for r in csv.reader(io.StringIO(text)):
        if len(r) >= 6 and r[2].strip().lower() == "match":
            try:
                lon, lat = (float(x) for x in r[5].split(","))
            except ValueError:
                continue
            out[r[0]] = (lat, lon)
    return out


# ---------------------------------------------------------------- the geocoder

Hit = tuple  # (lat, lon, state, precision) precision: street | point | poi | city
PARSER_VERSION = 2          # bump when address parsing improves: older misses are retried


class Geocoder:
    def __init__(self, cache_file: Path, places: Places, user_agent: str, nominatim_budget: int = 300,
                 log=None) -> None:
        self.cache_file = cache_file
        self.places = places
        self.ua = user_agent
        self.budget = nominatim_budget
        self.log = log or (lambda msg: None)
        self.cache: dict = json.loads(cache_file.read_text()) if cache_file.exists() else {}
        self.stats = {"cache": 0, "census": 0, "city": 0, "nominatim": 0, "missed": 0}
        self.nominatim_calls = 0
        self._last = 0.0
        self.today = date.today().isoformat()

    @staticmethod
    def key(text: str) -> str:
        return " ".join(re.findall(r"[a-z0-9]+", text.lower()))

    def _cached(self, k: str):
        v = self.cache.get(k, "absent")
        if v == "absent":
            return "absent"
        if v is None or (isinstance(v, list) and v and v[0] == "miss"):
            if not isinstance(v, list) or len(v) < 3 or v[2] != PARSER_VERSION:
                return "absent"                                   # found with an older parser: retry
            if v[1] < (date.today() - timedelta(days=21)).isoformat():
                return "absent"                                   # retry old misses
            return None
        if len(v) == 2:                                           # old format [lat, lon]
            st = self.places.state_at(v[0], v[1])
            return (v[0], v[1], st, "point")
        return tuple(v)

    def locate(self, text: str) -> Hit | None:
        return self.locate_many([text]).get(text)

    def locate_many(self, texts: list[str], hints: dict[str, str] | None = None) -> dict[str, Hit | None]:
        """Resolve many location strings at once. Order matters: put the soonest events first so the
        Nominatim budget goes to them."""
        out: dict[str, Hit | None] = {}
        todo: list[tuple[str, dict]] = []
        for t in dict.fromkeys(texts):
            k = self.key(t)
            if not k:
                out[t] = None
                continue
            c = self._cached(k)
            if c != "absent":
                out[t] = c
                self.stats["cache"] += 1
                continue
            p = parse_address(t)
            if not p["state"] and hints and hints.get(t):
                p["state"] = hints[t]
            todo.append((t, p))

        # 1) Census batch for street addresses
        streets = [(t, p) for t, p in todo if p["street"] and (p["zip"] or (p["city"] and p["state"]))]
        found = self._census(streets)
        for t, p in todo:
            if t in found:
                lat, lon = found[t]
                hit = (lat, lon, p["state"] or self.places.state_at(lat, lon), "street")
                out[t] = hit
                self.cache[self.key(t)] = list(hit)
                self.stats["census"] += 1

        # 2) Nominatim for venues (budgeted), 3) city centroid as the fallback
        for t, p in todo:
            if t in out:
                continue
            hit = None
            if p["venue"] and self.nominatim_calls < self.budget:
                hit = self._nominatim(t, p)
                if hit:
                    self.stats["nominatim"] += 1
                    self.cache[self.key(t)] = list(hit)
            if not hit:
                c = self.places.city(p["city"], p["state"])
                if c:
                    hit = (c[0], c[1], p["state"], "city")
                    self.stats["city"] += 1
                    if not p["venue"]:                     # nothing better to find later
                        self.cache[self.key(t)] = list(hit)
            if not hit and not p["venue"] and self.nominatim_calls < self.budget and (p["city"] or p["zip"]):
                hit = self._nominatim(t, p)
                if hit:
                    self.stats["nominatim"] += 1
                    self.cache[self.key(t)] = list(hit)
            if not hit:
                self.stats["missed"] += 1
                if self.nominatim_calls < self.budget or not p["venue"]:
                    self.cache[self.key(t)] = ["miss", self.today, PARSER_VERSION]
            out[t] = hit
        return out

    def _census(self, items: list[tuple[str, dict]]) -> dict[str, tuple[float, float]]:
        found: dict[str, tuple[float, float]] = {}
        for i in range(0, len(items), 2000):
            chunk = items[i:i + 2000]
            rows = [(str(n), p["street"], p["city"] or "", p["state"] or "", p["zip"] or "")
                    for n, (_, p) in enumerate(chunk)]
            body, boundary = census_body(rows)
            req = urllib.request.Request(CENSUS_BATCH, data=body, method="POST", headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}", "User-Agent": self.ua})
            try:
                with urllib.request.urlopen(req, timeout=600) as r:
                    res = parse_census(r.read().decode("utf-8", errors="replace"))
            except Exception as e:
                self.log(f"census batch ({len(chunk)} addresses): {e}")
                continue
            for n, (t, _) in enumerate(chunk):
                if str(n) in res:
                    found[t] = res[str(n)]
        return found

    def _nominatim(self, text: str, p: dict) -> Hit | None:
        wait = 1.1 - (time.time() - self._last)              # usage policy: max 1 request/second
        if wait > 0:
            time.sleep(wait)
        self._last = time.time()
        self.nominatim_calls += 1
        url = "https://nominatim.openstreetmap.org/search?" + urllib.parse.urlencode(
            {"q": text, "format": "jsonv2", "limit": 1, "countrycodes": "us", "addressdetails": 1})
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": self.ua}), timeout=30) as r:
                res = json.loads(r.read().decode())
        except Exception as e:
            self.log(f"nominatim '{text}': {e}")
            return None
        if not res:
            return None
        lat, lon = float(res[0]["lat"]), float(res[0]["lon"])
        iso = (res[0].get("address") or {}).get("ISO3166-2-lvl4", "")
        st = iso[3:] if iso.startswith("US-") else self.places.state_at(lat, lon)
        if p["state"] and st and st != p["state"]:
            return None                                       # wrong place with the same name
        kind = "poi" if p["venue"] else "city"
        return (lat, lon, st, kind)

    def save(self) -> None:
        self.cache_file.parent.mkdir(exist_ok=True)
        self.cache_file.write_text(json.dumps(self.cache, separators=(",", ":"), sort_keys=True))
