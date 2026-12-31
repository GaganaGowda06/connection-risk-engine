# Connection Risk Engine

Calibrated arrival ranges and connection risk for GB trains, built on open Darwin data and tested on routes the model never trained on.

## What it does

For a passenger: a train that shows "on time" until the last minute is replaced by an honest range ("expected 09:49 to 09:54", built so that about 8 in 10 trains land inside it), the chance of being 15 minutes or more late, and the chance of missing a connection at Birmingham New Street, Manchester Piccadilly or Bristol Temple Meads. The network service prices nothing: it returns ranges and probabilities, never a money amount.

For an engineer: one LightGBM model with no route, station or operator identity predicts arrival delay for any route. Online conformal calibration keeps the 80% ranges honest per route. A second model scores connection pairs with parsed minimum connection times. A FastAPI service answers `/risk`, `/connection`, `/inbound` and `/health`, and flags stale input.

## Results

All tests run on routes held out of training. Test block: 2026-10-10 to 2026-10-16. Intervals are 95% bootstrap CIs over service dates. GOAL.md defines each test.

| GOAL test | Result | Key numbers | Evidence |
|---|---|---|---|
| 1 Breadth | Met | 25 routes, 11 operators, 5 hubs, short, medium and long; 7 held-out routes | `config/routes.yaml`, `reports/stage1_coverage.csv` |
| 2 Accuracy | Met | MAE 2.22 (15 min) and 3.67 (60 min) against persistence 2.41 and 3.82 and historical 4.03; all paired CIs below zero | `reports/network_model/stage4/test_results.json`, run 905346cb (retrained clean as 1e197857) |
| 3 Ranges | Met on the second scoring | 80% coverage 0.803 overall [0.788, 0.817], worst route 0.791 (per-route ACI). Static CQR scored first and left bhm-liv at 0.58 | `reports/network_model/stage4b/second_scoring_results.json`, run 1e197857 |
| 4 Late risk | Met | Brier 0.021 and 0.040 against historical 0.051; ECE 0.013 and 0.012 | same file; calibration run c0a08ab4 |
| 5 Connections | Met after a label fix | Beats the gap-bucket baseline at BHM, MAN and BRI, all horizons, CIs below zero; ECE at most 0.029 | `reports/connections/stage5/test_relabel_comparison.md`, run cd4ac6e9 |
| 6a Out of time | Met | 11 of 13 metrics for tests 2 to 4 are within the test CIs, as GOAL defines 6a, and the other 2 are better than expected. 3 P(miss) ECE lines from test 5 fall outside the test CI on the worse side while staying at or under 0.05 (DECISIONS 2026-10-25) | `reports/serving/oot_table_6a.md`, runs 1e197857, c0a08ab4, cd4ac6e9 |
| 6b Live pipeline | Not met | The laptop capture lost data while the Mac slept; 54% to 80% of messages missing per day, measured on 17 to 23 October | `reports/capture_loss/` |
| 7 Data quality | Met with caveats | The same checks run on every route; no route-specific code | `reports/stage1_cleaning.csv` |
| 8 Trust | Met for the network service and this README | All 55 numeric and time fields in `/health`, `/risk`, `/connection`, `/inbound` and `/services` name their source in the response (run ids, MCT file and sequence, message clock, guard file); every README result number found in the file it cites; no Delay Repay amount is returned | `tests/test_traceability.py`, `scripts/audit_readme_numbers.py`, `reports/stage7_audit.md`; runs 1e197857, c0a08ab4, cd4ac6e9 |
| 9 Reliability | Met | p95 51 ms at 200 requests a second; capacity about 400 a second on one Mac; restart recovery 1.3 s; visible stale flag | `reports/serving/loadtest_w4/SUMMARY.md`, `recovery_after_sigkill.json`; same three runs. After the provenance block was added, a host run of the 4-worker service gave p95 13 ms at 200 requests a second with 0 errors (`reports/serving/loadtest_provenance_200rps.json`; a different setup from the Docker run, so not a like-for-like figure) |

Test 5 also beats a logistic-regression option on validation (Brier 0.043 against 0.059) and on the out-of-time week at BHM and MAN. At BRI the interval includes zero. A February 2026 winter stress run is reported on its own: adaptive coverage 0.801, worst route 0.797 (`reports/network_model/stage4b/second_scoring_results.json`).

## Final test

Both models the passenger website shows were scored once on 32 days from 2026-10-26 to 2026-12-21 that nothing had been fitted, tuned or checked on. The code, models, pass limits and list of days were frozen first (`reports/final_test/freeze.json`). GOAL tests 2 to 5 passed on all days together, the group named as the headline before the run (`reports/final_test/results.json`, runs c9049591 and 1e197857).

| GOAL test | Result on the 32 days | Key numbers |
|---|---|---|
| 2 Accuracy | Met | 7 unseen routes. MAE 2.341 (15 min) and 3.492 (60 min) against persistence 2.418 and 3.757 and historical 4.134 and 4.13; all paired CIs below zero |
| 3 Ranges | Met | 80% coverage 0.8003, worst route 0.7946 |
| 4 Late risk | Met | Brier 0.02015 and 0.03712, difference from historical -0.03769 and -0.0205, CIs below zero; ECE 0.0174 and 0.0157 |
| 5 Connections | Met | Trains or stations never trained on: Brier 0.04547 against 0.10342 for the gap-bucket rule, ECE 0.0066; passes at 19 of 20 stations |

What it does not show:

- 25 of the 57 days in that period are missing or have gaps in the archive on disk and were left out. On 23 of the 32 days only trains running between 05:00 and 21:00 were scored, because a neighbouring day was incomplete.
- On the 9 complete days alone, test 2 is not met: at 15 minutes the model's lead over persistence (2.28 against 2.312) could be chance, CI -0.13807 to 0.05859.
- At 15 minutes the gain over persistence is small everywhere, about 0.08 minutes.
- York is the station that did not pass: 108 predictions, too few to judge.
- At BHM, MAN and BRI the older connection model is slightly better than the website's, by 0.00086 Brier, CI 0.00054 to 0.00118.
- Only 5 of the days come after the December timetable change. All four tests passed on them too.

## How it was evaluated

Routes are split by group. Seven routes (lst-cbg, myb-bmo, bhm-liv, man-shf, glq-abd, bri-cdf, bri-wsm) are never used to fit or calibrate a model. Their validation days were used to choose between methods, so only the later test days are new in both ways. Two of the seven are less separate than they look: 97.5% of bhm-liv trains and 24% of bri-wsm trains up to 2026-10-09 also ran on a route that was trained on, because a train can serve several routes. The other five share under 5%. Dates are split in time: train 2025-12-01 to 2026-09-23, validation 2026-09-25 to 2026-10-08, test 2026-10-10 to 2026-10-16. The most recent archive week, 2026-10-17 to 2026-10-23, is kept out of everything and replayed through the service once. February 2026 is scored once and never tuned on. Differences against baselines are paired bootstrap intervals over service dates. The test week was read more than once: once each for the Stage 3 model, the Stage 4 ranges and the connection model, then again for the second scoring in test 3 and for the label fix in test 5. Each reading is recorded in DECISIONS.md. The days from 2026-10-26 were locked until the final test above, which can run only once.

## How it works

History comes from the community Darwin archive. DuckDB builds point-in-time snapshots from Parquet at 5 to 120 minutes before arrival, using only messages stamped before the forecast time; leakage tests rerun snapshots on real data. LightGBM predicts a residual over shrunk persistence. Conformal quantile regression sets the ranges, and adaptive conformal inference (ACI) updates them per route as outcomes arrive. An isotonic-calibrated classifier gives P(late). Connections use a LightGBM classifier with a physical estimate from the arrival quantiles as its main feature. MLflow tracks runs. The network service does not use the `champion` alias: it names the three frozen runs by id in `src/rail_risk/serving/artifacts.py` and serves a SQLite ledger of scores that the replay engine computed from them. Only the legacy two-route API loads its model by the `champion` alias. FastAPI serves the ledger in Docker. A freshness guard flags silent feeds and blends toward the gap-bucket baseline. Every response has a `provenance` block that names the source of each numeric field, and the service refuses (503) a ledger scored by other runs than the three it names, or a connection answer whose MCT file is unknown. GitHub Actions runs tests and lint. Spark builds features only for the older two-route model and the original API wiring; the network model, the connection model and the replay service use DuckDB.

## Limitations

- Incidents that start after the prediction cannot be foreseen. On the 18 services that ran 45 minutes or more late in one incident, coverage was 0.44.
- At 60 minutes the model only ties a route-history persistence baseline (difference -0.016 [-0.094, +0.058]).
- On the one real outage in the archive, the stale-data guard scored worse than no guard on raw labels (Brier 0.0861 against 0.0379). Many of those labels are "miss" only because the archive lacks the arrival.
- P(miss) calibration drifted out of time (ECE up to 0.035) but stayed under 0.05.
- It does not foresee a late outbound train saving a connection.
- Only three hubs were tested for connections on the test week. The passenger website's 20 stations were tested in the final test, where York had too few predictions to judge.
- Live capture is not proven (test 6b). My laptop capture lost 54% to 80% of messages per day, measured on 17 to 23 October, while the Mac slept, and no always-on host was run.

## In progress

I am capturing live train position from the Network Rail Train Describer feed. No result is claimed yet.

## Run it

You need Docker (Colima works). No keys, no data and no Java are needed for this path. From a fresh clone:

```
git clone https://github.com/GaganaGowda06/connection-risk-engine.git
cd connection-risk-engine
docker compose up --build api
curl -s localhost:8000/health
curl -s -X POST localhost:8000/risk -H 'content-type: application/json' -d '{"rid":"202610178700432"}'
curl -s -X POST localhost:8000/connection -H 'content-type: application/json' -d '{"in_rid":"202610176700683","out_rid":"202610176742156"}'
docker compose --profile api down
```

Stop anything already listening on port 8000 first. With Colima, clone under your home folder, because that is the only host path it shares with containers. This starts the Stage 6 network service, the SQLite-backed FastAPI with `/risk`, `/connection`, `/inbound`, `/health` and the freshness guard. If the real replay ledger (`data/interim/serve/state_oot`, built from your own RDM data by the stage scripts) is missing, it serves the committed sample ledger in `data/sample/`: derived scores for one replay hour (2026-10-17 18:00 to 19:00 UTC), about 2.5 MB, no raw Darwin or Train Describer data. Only services scored in that hour answer. `/health` and every response carry the run ids 1e197857 (arrival), c0a08ab4 (calibration) and cd4ac6e9 (P(miss)) and the `stale` flag. The passenger website is separate, below.

To test the code: `uv sync`, `cp .env.example .env`, `uv run pytest`. Java 17 is needed only for the legacy Spark code and the tests that cover it (`brew install openjdk@17` on a Mac); the network service and its image do not use it.

Rebuilding results needs your own RDM keys and data: `rail-risk evaluate-baselines`, `train-network`, `evaluate-network --run-id RUN`, then the scripts in `scripts/` (for example `stage4_calibrate.py`, `stage4_score_test.py`, `stage5_build.py`, `make_sample_state.py`). PLAN.md and DECISIONS.md record the order and the run ids.

## Passenger website

"Will I make my change?" answers with a chance, an arrival range and the next train if you miss it. It covers changes at 20 stations, starting 4 hours before the second train. To see it from a fresh clone, with made-up trains and no keys or data:

```
uv sync
uv run python -m rail_risk.passenger.demo
```

Then open http://localhost:8020. Every page says that the trains are made up, because real Darwin data may not be put in this repository. The chances come from the real model but mean nothing on invented trains. With your own parsed data the same site replays a recorded day minute by minute (`scripts/build_board.py`, then `python -m rail_risk.passenger.run`). It is not hosted and not live.

Results on the validation days 2026-09-25 to 2026-10-08 (run c9049591, `reports/passenger/model.json`). The model was not fitted or calibrated on these days, but they were used to choose its settings. The final result is the final test above:

| Minutes before the second train | Model error (Brier) | Simple rule | Model at 4 stations it never trained on | Simple rule there |
|---|---|---|---|---|
| 15 | 0.0725 | 0.2766 | 0.0616 | 0.2446 |
| 60 | 0.0278 | 0.0551 | 0.0262 | 0.0538 |
| 240 | 0.0468 | 0.0540 | 0.0472 | 0.0525 |

- The simple rule goes only by the gap between the trains. The model beats it at all 13 lead times.
- The first train's 80% range held 0.800 of arrivals, and between 0.780 and 0.815 at each station. Each station's range is sized from its previous seven days. That method was chosen on these same days.
- At BHM, MAN and BRI it is about level with the older connection model: 0.0225 against 0.0222, a difference that could be chance.

The site also does three things for a whole journey. The numbers are from validation days, not the final test:

- It warns when a train's vehicle is running too late on its previous trip, even while the feed still shows it on time. An hour before departure, 46% of 914 warned trains left 5 or more minutes late, against 4% of the others. It catches about 6% of late starts (`reports/passenger/turns.json`).
- It finds the latest journey that is there by a given time with the chance asked for. Picks asked to be 90% sure were in time 90% and 96% of the time on two pairs of days (`reports/passenger/trips.json`, `trips_2026-09-25.json`).
- It follows a journey and says when the plan should change. In 1,046 replayed journeys it suggested a quicker way 34 times, and 31 of those arrived sooner (`reports/passenger/following.json`). The page has to stay open.
- Live, it shows the railway's own messages about lines and lifts, how full each coach is where the company sends it, where the train is on a map, and journeys with several changes.
- When no platform has been given, it shows the one the train usually has. On 580,580 stops from October to December, each predicted from earlier days only, it had an answer for 88% and was right 98% of the time, but at big stations only 77% to 94% (`reports/passenger/platforms.json`, `scripts/passenger_platforms.py --check`).
- Somebody who needs longer can ask for 5 to 20 more minutes at every change. On two recorded days the stated chances stayed within 0.025 of what happened on average (`reports/passenger/extra_time.json`).

It works as an app: tabs, station boards, saved journeys, the nearest station, and it can be put on a phone's home screen. With no signal it shows the last times it had and says when they are from. There are no accounts and no payments. Tickets are marked as not valid for travel, and are there to show changes of train, refunds and claims. Saved journeys, tickets and location stay on the device; `#/privacy` on the site says what the server uses. Three pages come from past days (74 days, 2026-07-25 to 2026-10-07):
- Every train has its own record: on time, late or cancelled on the last weekdays, Saturdays or Sundays, with the reasons given, such as a shortage of train crew. `scripts/passenger_history.py` builds it.
- Every route shows how it runs hour by hour, with its most and least reliable trains.
- The last way home, and the one to aim for so that there is still a train behind it.

The site can also run live: `python -m rail_risk.passenger.run --live --go-live` fills the board from the feed as messages arrive and can alert a phone when the page is closed. This was tested on recorded days and connected to the real feed on Christmas morning 2026, when few trains ran. A normal weekday has not been tried live. `infra/HOSTING.md` has the steps for a server.

On a server, `/api/health` answers 503 when the train data has stopped or part of a day is missing, and `python -m rail_risk.passenger.backup` copies what can't be made again.

Refund amounts are shown only for companies whose own Delay Repay page was read, each with its address and date in `config/delay_repay.yaml`. For the others the site links to the company's page and gives no amount.

Reasons use National Rail's 2016 wording. Newer codes are shown as not named.

`scripts/passenger_upkeep.py` scores the served model day by day, lists what needs a person, promotes a new model only when it is clearly better than the current one, and goes back one step when asked.

## C# serving layer

The `dotnet/` folder holds a small ASP.NET Core service that is a port of the serving layer only. It reads the same precomputed ledger as the Python service and answers the same endpoints (`/health`, `/risk`, `/connection`, `/inbound`, `/services`) with the same fields, run ids and status codes. It does not run the model, build features or evaluate anything, and it is not used in production. The Python service, model, data and published numbers are unchanged. It is a port and I do not claim C# production experience from it. The places where it differs from the Python service are written down in [dotnet/DIVERGENCES.md](dotnet/DIVERGENCES.md).

How it was checked, all from the CI run of the `dotnet-port` branch: 87 xUnit unit and integration tests pass; 128 recorded Python requests and answers are replayed against the C# service in CI without Python; and a live comparison sends 4592 requests to both services, with 0 differences by value. No latency or capacity claim is made for the C# service.

To build and run it without Docker, from the repository root (needs the .NET 10 SDK):

```
dotnet test dotnet/RailRisk.sln
ASPNETCORE_URLS=http://127.0.0.1:8080 dotnet run --project dotnet/src/RailRisk.Api -c Release
curl -s localhost:8080/health
```

With Docker, build from the repository root and mount a ledger directory read-only:

```
docker build -f dotnet/Dockerfile -t rail-risk-dotnet .
docker run --rm -p 8080:8080 -v "$PWD/data/sample/state_oot:/state:ro" rail-risk-dotnet
curl -s localhost:8080/health
```

The service reads the ledger named by `RAIL_SERVE_STATE`, which defaults to the committed sample ledger.

## Legacy

The two-route model that came before the network rebuild is kept, and its reports are in `reports/legacy/`. Its Spark API and Streamlit page run under a compose profile: `docker compose --profile legacy up --build legacy-api legacy-ui`, with the API on port 8100 and the page on 8501. Its model is loaded by the MLflow `champion` alias. Its synthetic demo, which needs Java 17:

```
uv run rail-risk check
uv run python scripts/make_fixture_store.py /tmp/rail-demo
RAIL_DATA_DIR=/tmp/rail-demo/data RAIL_MLFLOW_DIR=/tmp/rail-demo/mlruns uv run rail-risk serve --port 8011
curl -s localhost:8011/health
```

The demo store is synthetic, so `/health` reports `degraded`.

## Data and licences

- Darwin Push Port under the RDM Open licence. Darwin may not be resold unmodified, so commercial users should check that condition.
- Historical archive: the community Darwin archive at ilovetrains.co.uk, credited here. It states no terms of its own.
- Powered by National Rail Enquiries, for the RDG timetable feed (minimum connection times).
- Station codes: NaPTAN (Open Government Licence) joined to the davwheat/uk-railway-stations list (ODbL).
- Network Rail open data (Train Describer): I have not read its licence text yet.
- No raw rail data is committed. Code is under the MIT licence.

## Delay Repay

The network service does not price Delay Repay and returns no money amounts. Only the legacy two-route API uses `src/rail_risk/repay.py`, which reads `config/delay_repay.yaml` and prices a payout as a share of the ticket price you enter, by minutes late at the final destination. Only Avanti West Coast is priced. Its rules were read from the operator's own page on 2026-10-15. West Midlands Railway's rules were also read that day, by hand, but they are not used: TOC code LM is shared with London Northwestern Railway, whose rules are unverified, and a TOC code cannot tell them apart, so LM answers "not priced: rules unverified". An unverified or unknown operator raises an error rather than a number. The rules were last checked on 2026-10-15 and are not re-checked until a service prices from them.
