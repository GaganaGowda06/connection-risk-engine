# Putting the passenger site online

UNTESTED on a real server. The container and the live path were tested on a Mac with recorded days
(DECISIONS.md, 2026-12-25). Going live shows trains of days that are kept for the next final test,
so that has to be agreed first.

## What it needs
- A small Linux server that is always on: 2 processors, 4 GB of memory, 20 GB of disk.
- A domain name that points at it. Alerts to a closed phone and putting the app on a phone only
  work over https.
- The feed's keys in `.env` on the server (`RAIL_RDM_DARWIN_USER`, `_PASSWORD`, `_GROUP`). Only one
  program may use the group at a time.

## Steps
1. Clone the repository on the server and copy `.env.example` to `.env`. Fill in the three keys.
2. Copy these from the computer that built them, to the same places: `data/interim/passenger/models`,
   `past.sqlite`, `history.sqlite` and the folder `records` beside it, `data/interim/ref`, `data/ref/mct.csv`.
3. Open ports 80 and 443, and nothing else but the one for signing in.
4. `RAIL_DOMAIN=example.org docker compose --profile hosted up -d --build`
5. Open `https://example.org/api/status`. `data_age_min` should be below 2 and `mode` should be live.

## What to expect
- Start it before midnight. A day's timetable comes in between about 1 and 3 in the morning, UK
  time. Until then the site says that some trains are missing.
- It keeps two days of trains and saves nothing else from the feed.
- A part that stops is started again, and the feed carries on from where it was.
- Followed journeys are deleted when they end, or after 12 hours.
- Each night at 04:20 UK time the finished day is added to the train records. Not a day with a
  silence of more than 15 minutes in it, and not a day kept for the next final test: from
  2026-12-22 that is every day until the kept days are given an end in `config/stage1.yaml`.
- The site looks at itself every minute. Faults go to `docker compose logs site-hosted` and to
  `alerts.log` in its volume. Nothing outside the server is told, so a server that is down needs an
  outside uptime check.
- `SITE_WORKERS` sets how many copies answer (2 unless set, about 450 MB of memory each). On a Mac
  one copy held 50 requests a second and four held 150 (`scripts/passenger_loadtest.py`).
