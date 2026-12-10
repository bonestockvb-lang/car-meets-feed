# Setting up the Car Meets Nearby community feed

This repository builds `events.json` every 6 hours and publishes it with GitHub Pages:

```
https://<your-github-username>.github.io/car-meets-feed/events.json
```

The app reads that file as a built-in source. Plan on about 30–45 minutes for the first setup.

---

## Part 1 — GitHub (10 min)

1. Create a **public** repository named `car-meets-feed`. GitHub Pages is free on public repos. No secrets are ever stored in the code.
2. Upload everything in this folder, keeping the folder structure (`.github/workflows/build-feed.yml` matters).
3. **Settings → Pages → Build and deployment → Source: GitHub Actions.**
4. **Actions tab →** enable workflows if asked → **Build events feed → Run workflow.**
5. When it finishes (green check), open `https://<username>.github.io/car-meets-feed/`. You'll see the example event from `events_manual.json`.

At this point the feed works with manual events and iCal calendars. Instagram is next.

---

## Part 2 — Instagram via @bonestockvb (20–30 min, one time)

### 2a. Make sure the account qualifies
- In the Instagram app: **Settings → Account type and tools**. @bonestockvb must be a **Business** or **Creator** account.
- It must be **linked to a Facebook Page** you manage (Instagram → Settings → Accounts Center → or from the Facebook Page's settings → Linked accounts).

### 2b. Create a Meta app
1. Go to **developers.facebook.com → My Apps → Create App**.
2. Use case: **Other** → type **Business**. Name it something like "Car Meets Nearby Feed".
3. In the app dashboard, add the product **Instagram → "API setup with Facebook login"**.

### 2c. Get a token that doesn't expire (recommended: System User)
1. Open **business.facebook.com → Settings → Users → System users → Add**. Name it `feed-bot`, role **Admin**.
2. **Assign assets:** give it your **Facebook Page** (full control) and your **app**.
3. Click **Generate new token** → choose your app → token expiration **Never** → tick these permissions:
   - `instagram_basic`
   - `pages_show_list`
   - `pages_read_engagement`
   - `instagram_manage_insights` (needed to read other accounts' posts)
   - `instagram_manage_comments` (needed to read posts that tag @bonestockvb)
   - `business_management`
4. Copy the token. Treat it like a password.

> **Quicker alternative:** use the Graph API Explorer to get a user token with the same permissions, then exchange it for a long-lived token. That token expires after about 60 days, and you'd have to replace the secret each time it does.

### 2d. Find the Instagram account ID
In **Graph API Explorer** (developers.facebook.com/tools/explorer), paste the token and run:

```
GET /me/accounts                                   → note your Page's "id"
GET /<PAGE_ID>?fields=instagram_business_account   → copy instagram_business_account.id
```

That long number (it starts with `1784…`) is `IG_USER_ID`.

### 2e. Add the two secrets to GitHub
**Repository → Settings → Secrets and variables → Actions → New repository secret:**

| Name | Value |
|---|---|
| `IG_USER_ID` | the `1784…` number |
| `IG_ACCESS_TOKEN` | the token from 2c |

Then **Actions → Build events feed → Run workflow**. Check `status.json` on your Pages site to see how many events each source found and any errors.

---

## Part 3 — Tell the job where to look (`config.json`)

```json
"instagram": {
  "accounts": ["carolinavb", "some_local_cars_and_coffee", "a_track_or_shop"],
  "include_tagged_posts": true,
  "hashtags": []
}
```

- **accounts:** Instagram usernames of local meet pages, clubs, shops and tracks. They must be Business or Creator accounts, which most organizer pages are. Start with 10–30 and add more over time. Each run reads their latest 25 posts.
- **include_tagged_posts:** any public post that tags @bonestockvb gets read. Tell organizers: *"Tag @bonestockvb on your meet flyer to get it in the Car Meets Nearby app."*
- **hashtags:** this only works after Meta approves your app for **Instagram Public Content Access** through App Review. Meta allows 30 different hashtags per 7 days, so keep the list short (for example `hickorycarmeet`, `carolinacarmeets`).
- **regions:** events outside these circles are dropped. The default is 150 miles around Hickory. Add more circles as the app grows.
- **ical_feeds:** club, track or Google Calendar iCal links, either `"https://…"` or `{"name": "Club", "url": "…"}`.

Editing `config.json` or `events_manual.json` on GitHub triggers a rebuild automatically.

## Adding events by hand
Edit `events_manual.json` on GitHub (the pencil icon) and copy the example block. `latitude`/`longitude` are optional; the job looks up the address. Times without a zone are treated as Eastern.

## How a caption becomes an event
The job reads each caption for:
- a **date**: "Dec 12", "12/12", "Saturday", "tonight";
- a **time**: "6-9pm";
- a **place**: a "📍" line, "Where:", a street address, or "City, NC";
- a **fee**: "$10" or "free entry";
- the event **type and scene**, from keywords.

Posts without a future date and a findable place are skipped. Addresses are looked up with OpenStreetMap (at most 1 request per second, cached in `cache/geocode.json`). The tests in `tests/` show example captions; run them with `python -m unittest discover -s tests`.

## Troubleshooting (`status.json` → `errors`)
| Error mentions | Fix |
|---|---|
| `(#10)` / `permission` / `Application does not have permission` | The token is missing a permission from 2c, or the app needs Advanced Access for that permission. Request it under **App Review → Permissions and features**. |
| `Invalid OAuth access token` / `Session has expired` | Make a new token (2c) and update the `IG_ACCESS_TOKEN` secret. |
| `Cannot find User` for an account | That username isn't a Business/Creator account, or it's private or age-gated. Remove it. |
| `#tag` errors | Hashtag search isn't approved yet. Leave `hashtags` empty until it is. |
