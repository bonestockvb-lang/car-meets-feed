# car-meets-feed

The national event database for the **Car Meets Nearby** iPhone app, covering the lower 48 states and DC. GitHub Actions rebuilds it every 6 hours, and GitHub Pages publishes it.

## What the app reads

| File | What it is |
|---|---|
| `v2/manifest.json` | Every state's event count, map area (`bbox`), content `hash` and newest listing |
| `v2/states/NC.json` … | One file per state |
| `events.json` | Every event in one file, for other tools |
| `status.json` | Per-source counts, geocoding stats and problems from the last run |
| `index.html` | A readable summary |

The app downloads the manifest (a few KB) and then only the states that reach the user's search circle. It skips a state whose `hash` hasn't changed since its last download.

## Sources

- **CruiseInFinder:** one calendar per state, covering cruise-ins, car shows and meets.
- **American Collectors:** a national car-show calendar.
- **MotorsportReg:** track days, HPDE, autocross, time trials and drag nights, nationwide.
- **Instagram:** read through the @bonestockvb professional account with Meta's official Graph API. Covers chosen accounts, posts that tag @bonestockvb, and hashtags.
- **`events_manual.json`:** events you add by hand.
- **`config.json` → `ical_feeds`:** any extra iCal calendars.

## How events are placed

1. Street addresses go to the **U.S. Census batch geocoder**: free, no key, thousands per request.
2. Venue names go to **OpenStreetMap Nominatim** at no more than one request per second, with a per-run budget. Results are cached, so coverage grows with every run.
3. A plain "City, ST" uses the **Census Gazetteer** city centre and is flagged `approximate`.

Times are converted to each event's local time zone. Repeating meets ("every 2nd Sunday", or a calendar RRULE) are moved to their next real date. Duplicates are merged: same title, same day, within 25 miles. Titles that aren't events (memberships, banquets, cancelled) are dropped using `exclude_title_patterns`.

```
.github/workflows/build-feed.yml   schedule, tests, build, publish
scripts/build_feed.py              gathers sources, writes public/
scripts/usgeo.py                   addresses, Census geocoder, city centres, states, time zones
scripts/icsparse.py                calendar reading + repeating events
scripts/extract.py                 caption → date / time / place / fee / type
config.json                        sources, Instagram accounts, exclusions, optional regions
events_manual.json                 events you add by hand (copy _template)
cache/                             places, geocodes, first-seen dates (saved by the job)
tests/                             run offline before every build
```

Run locally: `python scripts/build_feed.py`. Run tests: `CMN_OFFLINE=1 python -m unittest discover -s tests`.

The bot's cache commits after each run also keep GitHub's schedule active. GitHub pauses scheduled jobs in repos with no activity for 60 days.

Setup for Instagram: see **[SETUP.md](SETUP.md)**.
