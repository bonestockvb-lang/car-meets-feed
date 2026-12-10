"""Pull car-event details (date, time, place, fee, type) out of free text such as an
Instagram caption. Standard library only, so it runs anywhere."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

CAR_KEYWORDS = [
    "car show", "car meet", "cars and coffee", "cars & coffee", "coffee and cars", "cars n coffee",
    "cruise-in", "cruise in", "cruise night", "car cruise", "show and shine", "show-n-shine",
    "show & shine", "autocross", "auto-x", "track day", "hpde", "drift", "test and tune",
    "test & tune", "swap meet", "takeover", "car club", "car corral", "rod run", "hot rod",
    "street rod", "concours", "truck meet", "jeep", "meetup", "meet up", "pull up", "pullup",
    "pop up meet", "pop-up meet", "car event", "all makes", "all models", "auto show", "dyno day",
]

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}
WEEKDAYS = {d: i for i, d in enumerate(
    ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"])}

CATEGORY_RULES = [
    ("carsAndCoffee", ["coffee"]),
    ("drift", ["drift"]),
    ("dragRace", ["drag", "test and tune", "test & tune", "1/8 mile", "1/4 mile"]),
    ("autocross", ["autocross", "auto-x", "solo"]),
    ("trackDay", ["track day", "hpde", "lapping", "time attack"]),
    ("swapMeet", ["swap meet"]),
    ("carShow", ["car show", "show and shine", "show & shine", "concours", "auto show", "awards"]),
    ("cruise", ["cruise", "drive", "rally", "rod run"]),
    ("meet", ["meet", "takeover", "pull up", "pullup"]),
]

TAG_RULES = [
    ("JDM", ["jdm", "honda", "nissan", "toyota", "supra", "civic", "mazda", "skyline", "tuner"]),
    ("Subaru", ["subaru", "wrx", " sti", "brz", "subie"]),
    ("Euro", ["bmw", "audi", "volkswagen", " vw ", "porsche", "mercedes", "euro"]),
    ("Muscle", ["mustang", "camaro", "challenger", "charger", "muscle", "hemi", "corvette"]),
    ("Classic", ["classic", "antique", "vintage", "hot rod", "street rod", "rod run"]),
    ("Exotic", ["exotic", "ferrari", "lamborghini", "mclaren", "supercar"]),
    ("Truck & Off-road", ["truck", "jeep", "off-road", "offroad", "4x4", "bronco", "overland"]),
    ("Stance", ["stance", "fitment", "bagged", "slammed"]),
    ("Bikes", ["motorcycle", "bike night", "harley"]),
]

ADDRESS_RE = re.compile(
    r"\b\d{2,6}\s+(?:[NSEW]\.?\s+)?[A-Za-z0-9.' ]{2,40}?\s"
    r"(?:St|Street|Rd|Road|Ave|Avenue|Blvd|Boulevard|Dr|Drive|Hwy|Highway|Ln|Lane|Pkwy|Parkway|Way|Ct|Court|Pl|Place|Pike|Cir|Circle|Trl|Trail)\b\.?"
    r"(?:[ ,]+(?:Suite|Ste|#)\s*\w+)?"
    r"(?:[ ,]+[A-Za-z .]{2,30})?(?:,\s*[A-Z]{2})?(?:\s+\d{5})?",
    re.IGNORECASE,
)
STATE_CODES = ("AL AZ AR CA CO CT DE FL GA ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY "
               "NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY").split()
CITY_STATE_RE = re.compile(r"\b([A-Z][a-zA-Z.]+(?:\s[A-Z][a-zA-Z.]+){0,2}),?\s+(" + "|".join(STATE_CODES) + r")\b")
PLACE_MARKERS = ["📍", "📌", "location:", "where:", "venue:", "address:", "located at", "held at"]
TIME_RE = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)", re.IGNORECASE)
TIME_RANGE_RE = re.compile(
    r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\s*(?:-|–|to|til|till|until)\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm)",
    re.IGNORECASE)
FEE_RE = re.compile(r"\$\s?\d+(?:\.\d{2})?")
URL_RE = re.compile(r"https?://\S+")


@dataclass
class Extracted:
    title: str
    start: datetime | None = None
    end: datetime | None = None
    place: str | None = None
    address: str | None = None
    fee: str | None = None
    url: str | None = None
    category: str = "meet"
    tags: list[str] = field(default_factory=list)
    car_related: bool = False

    @property
    def location_query(self) -> str | None:
        return self.address or self.place


def is_car_related(text: str) -> bool:
    t = text.lower()
    return any(k in t for k in CAR_KEYWORDS)


def guess_category(text: str) -> str:
    t = text.lower()
    for cat, words in CATEGORY_RULES:
        if any(w in t for w in words):
            return cat
    return "meet"


def guess_tags(text: str) -> list[str]:
    t = " " + text.lower() + " "
    found = [tag for tag, words in TAG_RULES if any(w in t for w in words)]
    return found or ["All makes"]


def clean_title(text: str) -> str:
    for line in text.splitlines():
        words = [w for w in line.split() if not w.startswith(("#", "@", "http"))]
        cleaned = " ".join(words).strip(" -–—|:•*!.,")
        cleaned = re.sub(r"[\U0001F300-\U0001FAFF☀-➿]", "", cleaned).strip()
        # Drop the date/time words so the title reads like a name ("Carolina VB meet").
        cleaned = TIME_RANGE_RE.sub("", cleaned)
        cleaned = TIME_RE.sub("", cleaned)
        cleaned = re.sub(r"(?i)\b(this|next|every)?\s*(mon|tues|wednes|thurs|fri|satur|sun)day\b", "", cleaned)
        cleaned = re.sub(r"(?i)\b(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+\d{1,2}(st|nd|rd|th)?\b", "", cleaned)
        cleaned = re.sub(r"\b\d{1,2}/\d{1,2}(/\d{2,4})?\b", "", cleaned)
        for marker in ("where:", "location:", "venue:", "address:", " at "):
            cut = cleaned.lower().find(marker)
            if cut > 3:
                cleaned = cleaned[:cut]
        cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" -–—|:•*!.,@")
        if sum(c.isalpha() for c in cleaned) >= 4:
            return cleaned[:67] + "…" if len(cleaned) > 70 else cleaned
    return "Car meet"


def find_place(text: str) -> str | None:
    for line in text.splitlines():
        low = line.lower()
        for m in PLACE_MARKERS:
            i = low.find(m)
            if i >= 0:
                value = line[i + len(m):].strip(" :-–—|,.")
                value = re.sub(r"[\U0001F300-\U0001FAFF☀-➿]", "", value).strip()
                if len(value) >= 3:
                    return value[:120]
    return None


def find_fee(text: str) -> str | None:
    low = text.lower()
    if re.search(r"free (entry|admission|to (attend|the public|spectators|park))|(entry|admission) is free|free event|no entry fee", low):
        return "Free"
    m = FEE_RE.search(text)
    return m.group(0).replace(" ", "") if m else None


def _to_24h(h: int, minute: int, ampm: str | None) -> tuple[int, int]:
    ampm = (ampm or "").lower().replace(".", "")
    if ampm == "pm" and h < 12:
        h += 12
    if ampm == "am" and h == 12:
        h = 0
    return h % 24, minute


def find_times(text: str) -> tuple[time | None, time | None]:
    m = TIME_RANGE_RE.search(text)
    if m:
        h1, m1, ap1, h2, m2, ap2 = m.groups()
        end_h, end_m = _to_24h(int(h2), int(m2 or 0), ap2)
        # "7-10pm" → assume both pm unless that makes start after end.
        start_ap = ap1 or ap2
        start_h, start_m = _to_24h(int(h1), int(m1 or 0), start_ap)
        if start_h > end_h and not ap1:
            start_h, start_m = _to_24h(int(h1), int(m1 or 0), "am")
        return time(start_h, start_m), time(end_h, end_m)
    m = TIME_RE.search(text)
    if m:
        h, mi = _to_24h(int(m.group(1)), int(m.group(2) or 0), m.group(3))
        return time(h, mi), None
    return None, None


def find_date(text: str, posted: date, horizon_days: int = 180) -> date | None:
    """Explicit dates first ("Dec 12", "12/12", "December 12th, 2026"), then weekday words
    ("this Saturday", "Sunday"), resolved relative to when the post was made."""
    low = text.lower()
    candidates: list[date] = []

    for m in re.finditer(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s*(\d{4}))?", low):
        mon = MONTHS[m.group(1)[:3]]
        day = int(m.group(2))
        year = int(m.group(3)) if m.group(3) else posted.year
        candidates.append(_safe_date(year, mon, day, posted, explicit_year=bool(m.group(3))))
    for m in re.finditer(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*", low):
        candidates.append(_safe_date(posted.year, MONTHS[m.group(2)[:3]], int(m.group(1)), posted, False))
    for m in re.finditer(r"(?<![\d/])(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?(?![\d/])", low):
        mon, day = int(m.group(1)), int(m.group(2))
        if not (1 <= mon <= 12 and 1 <= day <= 31):
            continue
        year = m.group(3)
        y = (int(year) + 2000 if year and len(year) == 2 else int(year)) if year else posted.year
        candidates.append(_safe_date(y, mon, day, posted, explicit_year=bool(year)))

    valid = [d for d in candidates if d and posted - timedelta(days=1) <= d <= posted + timedelta(days=horizon_days)]
    if valid:
        return min(valid)

    if "tonight" in low or "today" in low:
        return posted
    if "tomorrow" in low:
        return posted + timedelta(days=1)
    for name, idx in WEEKDAYS.items():
        if re.search(rf"\b(this |next )?{name}s?\b", low):
            delta = (idx - posted.weekday()) % 7
            if re.search(rf"\bnext {name}", low):
                delta += 7 if delta == 0 else 0
            return posted + timedelta(days=delta)
    return None


def _safe_date(year: int, month: int, day: int, posted: date, explicit_year: bool) -> date | None:
    try:
        d = date(year, month, day)
    except ValueError:
        return None
    # "Jan 5" posted in December means next year.
    if not explicit_year and d < posted - timedelta(days=30):
        try:
            d = date(year + 1, month, day)
        except ValueError:
            return None
    return d


def find_address(text: str) -> str | None:
    m = ADDRESS_RE.search(text)
    if m:
        return m.group(0).strip(" ,.")
    m = CITY_STATE_RE.search(text)
    return f"{m.group(1)}, {m.group(2)}" if m else None


def extract(text: str, posted: datetime, tz: ZoneInfo) -> Extracted:
    local_posted = posted.astimezone(tz)
    result = Extracted(
        title=clean_title(text),
        place=find_place(text),
        address=find_address(text),
        fee=find_fee(text),
        category=guess_category(text),
        tags=guess_tags(text),
        car_related=is_car_related(text),
    )
    m = URL_RE.search(text)
    result.url = m.group(0) if m else None

    day = find_date(text, local_posted.date())
    if day:
        start_t, end_t = find_times(text)
        start_t = start_t or time(10, 0)
        result.start = datetime.combine(day, start_t, tzinfo=tz)
        if end_t:
            end = datetime.combine(day, end_t, tzinfo=tz)
            result.end = end if end > result.start else end + timedelta(days=1)
    return result
