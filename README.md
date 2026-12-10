# car-meets-feed

The community events feed for the **Car Meets Nearby** iPhone app. It's built every 6 hours by GitHub Actions and published with GitHub Pages.

- **Output:** `https://<username>.github.io/car-meets-feed/events.json`, in the JSON feed format the app reads. There's also `index.html` (a readable list) and `status.json` (per-source counts and errors).
- **Sources:**
  - Instagram through the @bonestockvb professional account, using Meta's official Graph API: chosen local accounts, posts tagging @bonestockvb, and hashtags once Meta approves them;
  - hand-added events (`events_manual.json`);
  - any iCal calendars.
- **Setup:** see **[SETUP.md](SETUP.md)**.

```
.github/workflows/build-feed.yml   schedule + publish
scripts/build_feed.py              gathers sources, writes public/
scripts/extract.py                 caption → date / time / place / fee / type
config.json                        accounts, hashtags, regions, calendars
events_manual.json                 events you add by hand
cache/geocode.json                 address lookups (saved by the job)
tests/                             caption-reading tests (run on every build)
```

Run locally: `python scripts/build_feed.py`. Instagram is skipped unless `IG_USER_ID` and `IG_ACCESS_TOKEN` are set.
