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
- The name of whoever runs it and an address to write to (`RAIL_OPERATED_BY`, `RAIL_CONTACT`). The
  privacy page shows both, and a public site won't start without them.

## Settle before opening it to the public
- National Rail's terms ask for a credit with a link, which every page has as words. Their guidelines
  also ask for the "Powered by National Rail Enquiries" logo, which needs their brand files.
- The same terms ask that forecasts agree with Darwin's. The site shows Darwin's times and, beside
  them, its own range and chances. Ask nationalraildatafeeds@raildeliverygroup.com whether that is
  fine, and whether the timetable file may be used on a public site: the change times in
  `data/ref/mct.csv` come from it.
- Read the privacy page and make sure that it is true of the server. Check whether the ICO's data
  protection fee is due.

## Steps
1. Clone the repository on the server and copy `.env.example` to `.env`. Fill in the three keys,
   `RAIL_DOMAIN`, `RAIL_OPERATED_BY`, `RAIL_CONTACT` and, for messages, `RAIL_WATCH_URL`. A `$` in a
   value needs single quotes around the value.
2. Copy these from the computer that built them, to the same places: `data/interim/passenger/models`,
   `past.sqlite`, `history.sqlite`, `platforms.sqlite` and the folder `records` beside it,
   `data/interim/ref`, `data/ref/mct.csv`.
3. Point the domain at the server with an A record only. With an AAAA record too, visitors on the
   newer addresses would all look like one, and share one limit. Open ports 80 and 443, and nothing
   else but the one for signing in.
4. `docker compose --profile hosted up -d --build`
5. Open `https://example.org/api/status`. `data_age_min` should be below 2 and `mode` should be live.
6. Give `https://example.org/api/health` to an uptime checker outside the server. It answers 503 when
   the train data has stopped or part of the day is missing.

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
  `alerts.log` in its volume, and to `RAIL_WATCH_URL` when it is set. A server that is down can't say
  so, which is what the outside check is for.
- A refused sign-in to the feed is tried again every 5 minutes.
- No log is kept of visitors' addresses or searches.

## Backup
Once a week, from another computer. It holds the key that signs alerts, so keep the file private:

    ssh SERVER 'cd connection-risk-engine && docker compose --profile hosted exec -T site-hosted python -m rail_risk.passenger.backup save' > site-backup.tgz

To put it back on a new server, before step 4:

    docker compose --profile hosted run --rm -T site-hosted python -m rail_risk.passenger.backup restore < site-backup.tgz

## Going back a version
`git switch --detach COMMIT`, then step 4 again. The live board, the records and the key stay in the
volume. A model goes back with `scripts/passenger_upkeep.py rollback`.

## Limits
- `SITE_WORKERS` sets how many copies answer (2 unless set, about 450 MB of memory each). On a Mac
  one copy held 50 requests a second and four held 150 (`scripts/passenger_loadtest.py`).
