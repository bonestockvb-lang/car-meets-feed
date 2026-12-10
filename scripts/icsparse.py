"""Reads iCalendar (.ics) feeds and works out the next real date of repeating meets.

Times stay "floating" (no zone) until the event's location is known, because a national feed
mixes four time zones and many calendars publish local wall-clock times.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

WEEKDAY_CODES = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
WEEKDAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
ORDINAL_WORDS = {1: "1st", 2: "2nd", 3: "3rd", 4: "4th", 5: "5th", -1: "last"}


@dataclass
class When:
    """A start or end time. `aware` is set when the feed gave a zone; otherwise `naive` is local time."""
    naive: datetime | None = None
    aware: datetime | None = None
    all_day: bool = False

    def localize(self, zone: ZoneInfo) -> datetime:
        if self.aware:
            return self.aware.astimezone(zone)
        d = self.naive
        if self.all_day:
            d = d.replace(hour=9, minute=0, second=0)
        return d.replace(tzinfo=zone)


@dataclass
class ICalItem:
    uid: str
    summary: str
    description: str
    location: str
    url: str | None
    geo: tuple[float, float] | None
    start: When
    end: When | None
    rrule: str | None
    categories: list[str] = field(default_factory=list)


def _unescape(v: str) -> str:
    return v.replace("\\n", "\n").replace("\\N", "\n").replace("\\,", ",").replace("\\;", ";").replace("\\\\", "\\")


def strip_html(s: str) -> str:
    s = re.sub(r"<br\s*/?>|</p>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    s = s.replace("&amp;", "&").replace("&nbsp;", " ").replace("&#039;", "'").replace("&quot;", '"')
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def parse_when(head: str, value: str) -> When | None:
    value = value.strip()
    try:
        if "VALUE=DATE" in head.upper() and "DATE-TIME" not in head.upper() or re.fullmatch(r"\d{8}", value):
            return When(naive=datetime.strptime(value[:8], "%Y%m%d"), all_day=True)
        if value.endswith("Z"):
            return When(aware=datetime.strptime(value[:15], "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc))
        d = datetime.strptime(value[:15], "%Y%m%dT%H%M%S")
        m = re.search(r"TZID=\"?([^;:\"]+)", head)
        if m:
            try:
                return When(aware=d.replace(tzinfo=ZoneInfo(m.group(1).strip())))
            except Exception:
                pass
        return When(naive=d)
    except ValueError:
        return None


def parse_ics(text: str) -> list[ICalItem]:
    text = re.sub(r"\r?\n[ \t]", "", text)                      # unfold long lines
    items = []
    for block in re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", text, re.S):
        props: dict[str, tuple[str, str]] = {}
        for line in block.strip().splitlines():
            if ":" not in line:
                continue
            head, value = line.split(":", 1)
            props.setdefault(head.split(";")[0].upper(), (head, value.strip()))
        start = parse_when(*props["DTSTART"]) if "DTSTART" in props else None
        if not start:
            continue
        end = parse_when(*props["DTEND"]) if "DTEND" in props else None
        geo = None
        g = props.get("GEO", ("", ""))[1]
        if re.fullmatch(r"-?\d+(\.\d+)?[;,]\s*-?\d+(\.\d+)?", g):
            a, b = (float(x) for x in re.split(r"[;,]", g))
            if a or b:
                geo = (a, b)
        summary = _unescape(props.get("SUMMARY", ("", ""))[1]).strip()
        if not summary:
            continue
        items.append(ICalItem(
            uid=props.get("UID", ("", summary + props["DTSTART"][1]))[1],
            summary=strip_html(summary),
            description=strip_html(_unescape(props.get("DESCRIPTION", ("", ""))[1])),
            location=_unescape(props.get("LOCATION", ("", ""))[1]).strip(),
            url=props.get("URL", ("", ""))[1] or None,
            geo=geo, start=start, end=end,
            rrule=props.get("RRULE", ("", ""))[1] or None,
            categories=[c.strip() for c in _unescape(props.get("CATEGORIES", ("", ""))[1]).split(",") if c.strip()],
        ))
    return items


# ---------------------------------------------------------------- repeating events

def nth_weekday(year: int, month: int, weekday: int, n: int) -> date | None:
    days = [d for d in range(1, calendar.monthrange(year, month)[1] + 1) if date(year, month, d).weekday() == weekday]
    if n == -1:
        return date(year, month, days[-1])
    return date(year, month, days[n - 1]) if 0 < n <= len(days) else None


def _byday(rule: dict) -> list[tuple[int | None, int]]:
    out = []
    for tok in filter(None, rule.get("BYDAY", "").split(",")):
        m = re.fullmatch(r"([+-]?\d)?(MO|TU|WE|TH|FR|SA|SU)", tok)
        if m:
            out.append((int(m.group(1)) if m.group(1) else None, WEEKDAY_CODES[m.group(2)]))
    return out


def next_from_rrule(start: datetime, rrule: str, after: datetime, horizon: datetime) -> datetime | None:
    """Next start time of a repeating event (start is timezone-aware, already localized)."""
    rule = dict(p.split("=", 1) for p in rrule.split(";") if "=" in p)
    freq = rule.get("FREQ", "")
    interval = max(1, int(rule.get("INTERVAL", "1") or 1))
    until = None
    if "UNTIL" in rule:
        u = rule["UNTIL"]
        try:
            until = (datetime.strptime(u[:15], "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc) if "T" in u
                     else datetime.strptime(u[:8], "%Y%m%d").replace(hour=23, minute=59, tzinfo=start.tzinfo))
        except ValueError:
            until = None
    count = int(rule["COUNT"]) if rule.get("COUNT", "").isdigit() else None
    byday = _byday(rule)
    monthdays = [int(x) for x in rule.get("BYMONTHDAY", "").split(",") if x.lstrip("-").isdigit()]
    months = [int(x) for x in rule.get("BYMONTH", "").split(",") if x.isdigit()]

    def matches(d: date) -> bool:
        if months and d.month not in months:
            return False
        if freq == "DAILY":
            return (d - start.date()).days % interval == 0
        if freq == "WEEKLY":
            wds = [w for _, w in byday] or [start.weekday()]
            week0 = start.date() - timedelta(days=start.weekday())
            weeks = (d - timedelta(days=d.weekday()) - week0).days // 7
            return d.weekday() in wds and weeks % interval == 0
        if freq == "MONTHLY":
            if ((d.year - start.year) * 12 + d.month - start.month) % interval:
                return False
            if byday:
                for n, w in byday:
                    if d.weekday() == w and (n is None or nth_weekday(d.year, d.month, w, n) == d):
                        return True
                return False
            if monthdays:
                last = calendar.monthrange(d.year, d.month)[1]
                return any(d.day == (m if m > 0 else last + 1 + m) for m in monthdays)
            return d.day == start.day
        if freq == "YEARLY":
            if (d.year - start.year) % interval:
                return False
            if byday and months:
                return any(d.weekday() == w and (n is None or nth_weekday(d.year, d.month, w, n) == d)
                           for n, w in byday)
            return (d.month, d.day) == (start.month, start.day)
        return False

    # Walk from the start when COUNT matters; otherwise jump close to today.
    d = start.date() if count is not None else max(start.date(), after.date() - timedelta(days=1))
    seen = 0
    for _ in range(800):
        if matches(d):
            seen += 1
            cand = datetime.combine(d, start.timetz())
            if count is not None and seen > count:
                return None
            if until and cand > until:
                return None
            if cand > horizon:
                return None
            if cand >= after:
                return cand
        d += timedelta(days=1)
    return None


def describe_rrule(rrule: str, start: datetime) -> str | None:
    rule = dict(p.split("=", 1) for p in rrule.split(";") if "=" in p)
    freq, interval = rule.get("FREQ"), int(rule.get("INTERVAL", "1") or 1)
    byday = _byday(rule)
    if freq == "WEEKLY":
        days = " & ".join(WEEKDAY_NAMES[w] for _, w in byday) or WEEKDAY_NAMES[start.weekday()]
        return f"Every other {days}" if interval == 2 else f"Every {days}" if interval == 1 else f"Every {interval} weeks"
    if freq == "MONTHLY":
        if byday and byday[0][0] is not None:
            n, w = byday[0]
            return f"Every {ORDINAL_WORDS.get(n, str(n))} {WEEKDAY_NAMES[w]} of the month"
        return "Monthly"
    if freq == "DAILY":
        return "Daily"
    if freq == "YEARLY":
        return "Yearly"
    return None


_TEXT_WEEKDAYS = {"monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5, "sunday": 6}
_TEXT_ORDINALS = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4, "last": -1}
_HINT = re.compile(r"(?i)every (other |first |second |third |fourth |last |1st |2nd |3rd |4th )?"
                   r"(monday|tuesday|wednesday|thursday|friday|saturday|sunday|week|month)[a-z ]{0,20}")


def recurrence_hint(text: str) -> str | None:
    m = _HINT.search(text or "")
    if not m:
        return None
    h = m.group(0).strip()
    return h[:1].upper() + h[1:]


def next_from_text(text: str, series_start: datetime, series_end: datetime, after: datetime) -> datetime | None:
    """A listing that spans weeks or months ("every 2nd Sunday") → its next real date."""
    lower = (text or "").lower()
    weekday = ordinal = None
    every_other = False
    for name, num in _TEXT_WEEKDAYS.items():
        i = lower.find(name)
        if i < 0:
            continue
        weekday = num
        before = lower[max(0, i - 14):i]
        for word, n in _TEXT_ORDINALS.items():
            if before.endswith(word + " "):
                ordinal = n
        every_other = before.endswith("other ")
        break
    if weekday is None and not ("every week" in lower or "weekly" in lower):
        return None
    wd = weekday if weekday is not None else series_start.weekday()
    t = series_start.timetz()
    cand = None
    if ordinal:
        y, m = after.year, after.month
        for _ in range(4):
            d = nth_weekday(y, m, wd, ordinal)
            if d:
                c = datetime.combine(d, t)
                if c > after:
                    cand = c
                    break
            m += 1
            if m > 12:
                y, m = y + 1, 1
    elif every_other:
        c = series_start
        while c <= after:
            c += timedelta(days=14)
        cand = c
    else:
        for off in range(0, 8):
            d = after.date() + timedelta(days=off)
            c = datetime.combine(d, t)
            if d.weekday() == wd and c > after:
                cand = c
                break
    if cand is None or cand > series_end:
        return None
    return cand
