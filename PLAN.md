# PLAN

Network-wide rebuild of the Connection Risk Engine. GOAL.md holds the nine pass/fail tests; every stage below says which it must pass. Current stage: **Stage 12 (final test) is done**, scored once on 2026-12-24; Stages 1 to 6 are closed, 8 to 11 are built.

## Approach (from Stage 0 research, decisions and evidence in DECISIONS.md)
- History: the community Darwin Push Port archive (ilovetrains.co.uk), mirrored to disk. It is unverified for licence and has no SLA, so everything needed is mirrored.
- Window: 2025-12-01 to 2026-02-28 (February held out as the winter stress test) and 2026-07-25 to 2026-10-23.
- Model: one route-agnostic LightGBM with quantiles 0.1, 0.5 and 0.9, a calibrated P(delay at least 15) and a P(miss) classifier. No route_id. Features: segment, station, network state, weather. Cross-conformal calibration on leave-route-group-out folds, with Mondrian groups only on transferable variables (length class, horizon, delay band). Fallback: a slack-recovery model.
- Minimum connection times: parse the RDG MSN and TSI files, never hard-code. BHM reads as 12 minutes in MSN, unverified until parsed.
- Weather: Met Office DataHub for live use; the 2026 history source is open. Hosting: Oracle Cloud Always Free (2 OCPU, 12 GB), moved forward to the Oracle capture host step so capture stops depending on the laptop. Keep resident memory above about 2.4 GB to avoid idle reclaim.
- Out-of-time week: 2026-10-17 to 2026-10-23 is split=oot_week. It is never trained, tuned or calibrated on (GOAL test 6a) and is replayed through the service in Stage 6.
- Capture stopgap: our own capture started on the Mac on 2026-10-24 and records the full GB Darwin feed (about 3.9 GB a day), with route filtering at parse time. Start `nohup caffeinate -i scripts/run_capture.sh > capture.log 2>&1 &`, check `pgrep -fl capture_darwin` and `tail logs/capture.log`, stop `pkill -INT -f scripts/capture_darwin.py`.

## Routes
The 25-route table below was set by me on 2026-10-25 and is written to config/routes.yaml, the single source (route codes appear nowhere else in src/). 11 operators run on 10 Darwin TOC codes: London Northwestern and West Midlands Railway both use LM. Three older ids (ast-eus-via-bhm, bhm-lds, bhm-glc) stay in the file flagged `legacy` for the two-route stepping-stone code; they are not part of the 25 and are left out of coverage.

| Hub | Route | Operator | Length | Set |
|---|---|---|---|---|
| London | EUS-MAN | Avanti West Coast | Long | Train |
| London | KGX-LDS | LNER | Long | Train |
| London | PAD-BRI | GWR | Medium | Train |
| London | EUS-WFJ | London Northwestern | Short | Train |
| London | LST-CBG | Greater Anglia | Medium | Held out |
| London | MYB-BMO | Chiltern | Long | Held out |
| Birmingham | BHM-EUS | Avanti West Coast | Medium | Train |
| Birmingham | AST-BHM | West Midlands Railway | Short | Train |
| Birmingham | BHM-MAN | CrossCountry | Medium | Train |
| Birmingham | BHM-BRI | CrossCountry | Medium | Train |
| Birmingham | BHM-LIV | London Northwestern | Medium | Held out |
| Birmingham | BHM-WVH | West Midlands Railway | Short | Train |
| Manchester | MAN-LDS | TransPennine Express | Medium | Train |
| Manchester | MCV-LIV | Northern | Medium | Train |
| Manchester | MAN-SHF | Northern | Medium | Held out |
| Manchester | MAN-MIA | Northern | Short | Train |
| Manchester | MAN-GLC | TransPennine Express | Long | Train |
| Glasgow | GLC-EUS | Avanti West Coast | Long | Train |
| Glasgow | GLQ-EDB | ScotRail | Medium | Train |
| Glasgow | GLC-PYG | ScotRail | Short | Train |
| Glasgow | GLC-AYR | ScotRail | Medium | Train |
| Glasgow | GLQ-ABD | ScotRail | Long | Held out |
| Bristol | BRI-CDF | GWR | Medium | Held out |
| Bristol | BRI-BTH | GWR | Short | Train |
| Bristol | BRI-WSM | GWR | Short | Held out |

Interchange pairs (also in config/routes.yaml): BHM (BRI-BHM CrossCountry into BHM-EUS; MAN-BHM CrossCountry into BHM-LIV), MAN (LDS-MAN TransPennine into MAN-MIA), BRI (PAD-BRI into BRI-CDF).

Held-out routes never enter training, tuning or calibration folds, and no feature is fitted on them.

## Stages

### Stage 1: data foundation (GOAL tests 1, 7, 8) - MET 2026-10-25
Scope: mirror the archive (1.1, in progress), parse Darwin XML v18 into per-stop tables with one set of cleaning checks and no route-specific code, parse MSN and TSI for minimum connection times, pick the 25 routes, load timetable and planned-closure information.
Split: all dates from 2026-10-17 to 2026-10-23 are marked split=oot_week in the clean tables and excluded from every fit; February 2026 is the winter hold-out.
Done means: at least 20 routes, 5 operators, short, medium and long journeys and a major hub in the clean tables (test 1); every route passes the same checks for types, timezones, station matching, and planned closure versus missing data (test 7); every source and licence is recorded (the licence part of test 8; the no-unsourced-number part is audited in Stage 7).
Progress (details and evidence in DECISIONS.md, 2026-10-24):
- 1.1 done: archive probe and mirror.
- 1.2 done: mirror of the whole window (4,342 files) plus six boundary and clock-change days, manifest and integrity check; network-wide streaming extraction to Parquet (schedules, schedule_points, stop_updates, stop_actuals, associations, deactivations) with the split column; TIPLOC to CRS from open files; one pandera cleaning module run on 187 service dates; coverage; HSP spot-check (730 of 730 arrivals and departures exact on 50 trains of three held-out routes); weather source recommendation (Open-Meteo, not ingested).
- 1.3 done (2026-10-25): 25-route table in config/routes.yaml; coverage (reports/stage1_coverage.csv); sequence-flag cause found and a general resolution rule applied (DECISIONS.md). MSN and TSI parsed in Stage 2 (data/ref/mct.csv). Still to do, not blocking: the rest of 2026-10-24, planned-closure and engineering information if a source is found.
- Stage 1 done-means, checked 2026-10-25:
  - Test 1 (breadth): MET. 25 routes, 11 operators (10 TOC codes), 5 hubs, short, medium and long, four interchange pairs; every route has trains in all 7 window months (reports/stage1_coverage.csv). Thin: mcv-liv (21 trains in its quietest month), man-glc (54).
  - Test 7 (data quality): MET with a caveat. The same pandera checks run on every route and the network (reports/stage1_cleaning.csv), a test fails on any CRS or route literal in the clean code. PLAN set no numeric pass threshold, so "passes" means checked and published; residual flags: duplicates 19,608 of 1.78 billion updates, station matching 100% on route services, impossible negative dwell 31,443 of 4.76 million stops network-wide (bri-wsm 175 of 7,864 is the highest route), 2.4% of passenger schedules are missing data.
  - Sources and licences recorded (part of test 8; test 8 itself stays open until the Stage 7 audit of on-screen numbers). Decision of 2026-10-25: accept the archive. The archive's own terms are unstated; the data is the RDM Darwin Push Port product under the RDM Open licence (already recorded), and the archive (ilovetrains.co.uk) is credited in the README and DECISIONS.md. An email to its owner is optional. Verified: station list ODbL 1.0, NaPTAN OGL, Open-Meteo CC-BY 4.0 non-commercial for development. MIDAS and Meteostat stay unverified and unused.
  - Stage 1 is met; GOAL.md's last line is Stage 2. The three legacy routes stay as they are.
Weather: Open-Meteo (ERA5) is the recommended history source (free for development, paid key before commercial use, newest 5 days null, modelled not observed); not ingested until Stage 3 needs it.
Extract layout: data/interim/pport/<table>/service_date=D/<hour file>.parquet, read model data only through rail_risk.ingest.pport_extract.train_pool_table (train_pool rows only).

### Oracle capture host (GOAL test 6b)
Status: DROPPED (2026-10-25): live capture is stopped for good, 6b is not run and the README says so. Earlier status: BLOCKED (2026-10-25). Oracle Cloud signup failed twice with a generic account-creation error. Mac capture continues as a free stopgap under launchd with a daily loss check; 6b fails by design while capture depends on the laptop. Reopens on a successful signup from my own device or another free always-on host.
Scope: provision Oracle Cloud Always Free (2 OCPU, 12 GB, resident memory above about 2.4 GB to avoid idle reclaim), run the Darwin capture there, and stop depending on the laptop.
Done means: capture running on Oracle; the Mac capture stopped only after an overlap check shows no hole at the switch; capture loss measured against the archive for the same hours and stated with the days observed (target 7 days, under 1% loss).
Open issues carried to 6b: the Mac capture on 2026-10-16 was short in hours 12 to 16 (message ratios 0.89, 0.32, 0.57, 0.74, 0.75 against the archive) and had 2.4 to 2.5 times the archive's messages in hours 17 and 18 (duplicates or redelivery, cause not checked). Both must be understood before the loss figure is trusted.

### Stage 2: baselines (supports tests 2 to 5) - MET 2026-10-25
Scope: persistence, historical route-hour baseline, shrunk persistence and gap-bucket baseline on every route or interchange pair, fitted on earlier dates only; split=oot_week and winter_test rows excluded.
Done means: baseline tables per route and horizon with bootstrap CIs by service date, reproducible from one command, so tests 2 to 5 have a fixed bar. Met: `rail-risk evaluate-baselines` writes reports/baselines/stage2_baselines.{csv,md,json} and stage2_gap_bucket.csv (run 8d3c1769aec3, commit 0e74539; restated 2026-10-25 as run 0e3633af27af on commit 664185a after a target fix, see DECISIONS.md).
Evidence (DECISIONS.md, 2026-10-25): DuckDB chosen over Polars and Spark; split train 2025-12-01 to 2026-09-23, validation 2026-09-25 to 2026-10-08, test 2026-10-10 to 2026-10-16; leakage check 0 mismatches on 894 real snapshots; MCT from RJTTF995.ZIP (BHM 12, MAN 10, BRI 10, no TSI overrides); gap-bucket Brier 0.085 (BHM), 0.096 (MAN), 0.052 (BRI) with the ECE of each recorded; shrunk persistence is the strongest point forecast at 60 minutes.
Caveats: the NRDP licence text as accepted was not readable (README and DECISIONS say so); the NRDP account needs a download by 2026-11-24 and the portal closes later in 2026; no inbound arrived early enough for the not-yet-arrived subset to differ from all pairs.

### Stage 3: route-agnostic LightGBM (test 2) - MET 2026-10-25
Scope: one model, no route_id, leave-route-group-out training; split=oot_week never used.
Done means: on held-out routes, arrival MAE beats persistence and the historical baseline at 15 and 60 minutes, paired 95% CI below zero, with run ids recorded. Met (and also against shrunk persistence, which I added at Stage 3): MLflow run 71d0bc8d7f8e4803963f9af3ecd8d1ed, `rail-risk train-network` then `rail-risk evaluate-network --run-id RUN`, reports/network_model/stage3_report.md. Test block, held-out routes: MAE 2.19 and 3.55 against persistence 2.41 and 3.82, shrunk persistence 2.41 and 3.69, historical 4.04; all six paired CIs below zero.
Note on PLAN vs Stage 3 scope: PLAN set persistence and historical as the bar; Stage 3 also gates on shrunk persistence (the stricter bar) and asks for coverage, Brier and ECE now. Both are reported.
Also found: test 3 NOT met by raw ranges (coverage 0.737 at 15 and 0.770 at 60; bhm-liv 0.500 at 15, bri-cdf 0.658 at 60), test 4 met on this block (Brier 0.021 and 0.039 against 0.051, ECE 0.014 and 0.015). Stage 4 carries test 3.
Caveats: a Stage 2 target defect (day-late duplicate rows) was found and fixed, the Stage 2 bar restated (DECISIONS.md); weather not used (not ingested); what-is-ahead features add only about 2 percent; the worst errors are incidents announced after T; myb-bmo is worse than shrunk persistence at 60 minutes; tuned at the grid edge.

### Stage 4: calibration (tests 3, 4, plus a separate February stress report) - MET 2026-10-25
Scope: out-of-route CQR ranges followed online per route (ACI, gamma 0.05, chosen on validation), calibrated P(delay at least 15); split=oot_week never used; February scored once for the stress report and never used to tune.
Done means: 80% ranges cover 0.78 to 0.82 on held-out routes overall and no route below 0.70 (test 3); P(delay at least 15) beats the historical Brier with ECE at or below 0.05 (test 4); February 2026 scored once. Met: model run 1e197857e96a41e8ad5d350d204307ed and calibration run c0a08ab4dfd8453380d3459a537ab27d (both from clean commits); test 3 met on the SECOND scoring of the test block (the first, static CQR, failed on bhm-liv): overall 0.803 [0.788, 0.817], lowest route 0.791 (bhm-liv); test 4 met (Brier 0.021 and 0.040 against 0.051, ECE 0.013 and 0.012); February adaptive overall 0.801, lowest route 0.797.
Cause of the earlier failure, tested: not seasonal drift outside the training dates. bhm-liv changed abruptly in mid-September together with mcv-liv (both end at Liverpool), trains gaining time, no retiming; lst-cbg is under-covered all winter including inside the train block.
Limits: the ranges need a live feed of arrival outcomes and a route's first day is the static CQR; an incident is followed, not anticipated; the model does not beat the history-aware shrunk persistence at 60 minutes on the test block; the Liverpool-end cause is unknown.
Also done: permanent target sanity check, adaptive leakage test on real data (0 of 360 reruns differ), failure tests, wider grid (no change).

### Stage 5: connections at BHM, MAN and BRI (test 5) - MET 2026-10-25
Scope: P(miss) classifier with parsed minimum connection times, on every timetabled passenger pair at the hub (MCT to 60 minutes), horizons counted back from the outbound's scheduled departure.
Done means: P(miss) beats the gap-bucket baseline on Brier at two or more hubs, ECE at or below 0.05 on pairs whose inbound has not yet arrived. Met: MLflow run cd4ac6e9d4fd4d999bb7216d450f600d (fit at clean commit 192ce92, test scored once at clean commit c9df23c). On held-out service groups, 3 of 3 hubs pass: not-yet-arrived Brier 0.048, 0.043 and 0.049 against 0.150, 0.127 and 0.150, CIs of the difference all below zero, ECE 0.004, 0.014 and 0.008. Leave-hub-out and February also pass at every hub.
Limits: no online recalibration ships (no gain on validation); the model does not foresee a late outbound saving a connection; it stays confident when the feed goes stale (Brier 0.019 to 0.377 in a missing hour); the held-out unit is a corridor.

### Stage 6: local service and out-of-time replay (tests 6a, 9; test 6b is not claimed) - CLOSED 2026-10-26 (6a and 9 met as GOAL defines them)
Scope (changed 2026-10-25): no Oracle host, no own capture (live capture stopped for good) and no Met Office weather (none is ingested and the models do not use it). A local Docker service (FastAPI: /risk, /connection, /inbound, /health) with a freshness guard, and an event-time replay of split=oot_week (2026-10-17 to 2026-10-23, plus 2026-10-24 hours 00 to 03 for trains crossing midnight) through it, one hour at a time, DuckDB memory_limit 8 GB, stopping above 4 GB. The archive is missing 2026-10-20 hours 10 and 11; that is treated as a real stale-data event.
Done means: 6a, the oot_week replay scored once (after the guard threshold was fixed on validation days), every metric reported as within or outside the 95% CI of the test-block result of tests 2 to 5; 9, p95 under 2 seconds at a stated request rate, the stale flag visible in /health and in responses during the gap hours, and automatic recovery after killing the container with state and ACI restored and no lost or double-counted outcome. Test 6b (own capture) and the README text about it are untouched.
Result (2026-10-26): 6a is met as GOAL defines it (tests 2 to 4): 11 of 13 metrics within the test-block CIs, the 2 outside both on the better side (Brier gain against historical at 15 and 60 minutes). The P(miss) ECE out of time (BHM 0.017, MAN 0.023, BRI 0.035, all under test 5's 0.05) is higher than the test block's and is recorded as a real out-of-time drift. Test 9 is met: with 4 uvicorn workers and a read-only SQLite connection per worker thread, p95 stays under 55 ms with 0 errors up to 300 requests a second (three repeats each), 82 to 127 ms at 400, and fails at 450 to 600 (the Docker VM itself went down); measured capacity on this Mac with the generator on the same machine: 400 requests a second. The stale flag shows in /health and responses; a killed worker is respawned, a killed server process restarts the container in 1.7 s with an identical answer. The freshness guard was redesigned on 28 simulated gaps (train and validation days) as a blend of model and gap-bucket that is the identity while the feed is fresh. On the held-out half of the simulated gaps it cuts the P(miss) Brier on affected rows from 0.285 to 0.044. The one labelled second look at the real 2026-10-20 window still scores worse than no guard on all pair rows (Brier 0.0861 against 0.0379) because 23.6 percent of the flagged rows are labelled "miss" only through inbound arrivals missing from the archive; on rows with the arrival recorded it is better (0.0289 against 0.0335), and P(delay >= 15) and coverage are unchanged. I closed the stage on 2026-10-26: the extra condition that the guard beats no guard on the real gap was not GOAL's, the raw-label result is kept as a stated limit, and the clean-label reading was not accepted as a pass. Test 6b is not claimed.

### Stage 7: traceability and demo (test 8)
Scope: every number on screen links to a model output or a verified rule; Delay Repay amounts only for verified operators. The screen is the network service's responses; the legacy Streamlit page is out of scope.
Done means: an audit of the demo with no untraced number, and the README states every GOAL test with evidence and run ids.

Result (2026-10-30): audit in reports/stage7_audit.md. All 41 numeric and time fields in /health, /risk, /connection and /inbound state their source in the response (tests/test_traceability.py, runs in CI); every README result number is found in the file it cites (scripts/audit_readme_numbers.py, 35 checks). The network service prices no Delay Repay, so its rules were not re-verified; they stay as checked on 2026-10-15. Break tests: missing MCT source, run id mismatch and stale feed each refuse or show the reason. Test 8 is met for the network service and the README; the demo UI was not built. Still open: test 6b, and the legacy path keys Delay Repay by TOC code.

## Passenger app (started 2026-12-23)
A free, no-login website that answers "Will I make my change?" with a chance, an arrival range and the next train. It is built on the network service above, whose five endpoints and ledger stay as they are. Live capture is parked. Recorded days play forward minute by minute instead, and every page says so.

### Stage 8: foundation - BUILT 2026-12-23
Scope: lock 2026-10-26 onward as split=fresh_test, check archive files day by day, replay a recorded day minute by minute, search from any station, UK times.
Done means: the locked months cannot be read before a freeze file exists; the replay never shows a message before it arrived; search works at any station; bad input gets a clear refusal; restart gives the same answers. Met on 2026-10-08 (validation day): 4,126 stop sides on 150 random trains and minutes match the raw messages (reports/passenger/checks.json).
Limits: one replay day is scored; the prediction model covers only the routes in config/routes.yaml, and changes only at BHM, MAN and BRI; forecasts come at 60 and 15 minutes before arrival, not continuously; an answer can lag the clock by up to 10 seconds.

### Stage 9: website - BUILT 2026-12-24
Scope: home, search results, train page, change page and an about page, served by the passenger API on October data, usable on a phone.
Done means: a passenger can go from two station names to a chance for a change at BHM, MAN or BRI; pages refresh on their own; every bad link, empty result, outage and replay state says so in words. Met on 2026-10-08 (reports/passenger/checks.json): 72 changes offered over three times of day, none wrong against the ledger; 220 requests a second with one worker, p95 51 ms, no errors.
Limits: the chance starts 60 minutes before the second train, so most journeys looked up early show a start time and not a number (7 of those 72 had one). One change only, at three stations. Not hosted anywhere: it runs on this machine.

### Stage 10: stronger features - BUILT 2026-12-24
Scope: a chance from 4 hours before the second train, worked out when asked and not at fixed times; next-train advice and a safer earlier start; 20 stations; a public scorecard.
Done means: on services and stations the model never trained on, the chance beats the gap-bucket rule at every lead time with the paired 95% CI below zero and ECE at or below 0.05 while the first train is still running; the live inputs equal the training inputs; advice and scorecard are on the site. Met on validation days 2026-09-25 to 10-08 (run 54439756242c401f95f2a07bf6b0bd3c, reports/passenger/model.json): beats the rule at all 13 lead times from 10 minutes after planned departure to 4 hours before, largest ECE 0.036 (139 rows, 10 minutes after) and 0.023 elsewhere. Unseen stations (RDG, NCL, DBY, LIV) at 60 minutes: Brier 0.0264 against 0.0538. Live inputs: 31,500 values checked, none different. 100 changes offered over three times of day, 92 with a chance (7 of 72 in Stage 9), none wrong; with 8 users at once p95 339 ms, no errors (reports/passenger/checks.json).
Limits: validation days, also used to set the model up, so not a final result. On the stations and times the frozen Stage 5 model covers, the new one is slightly worse (Brier 0.01987 against 0.01965, difference CI 0.00004 to 0.00048). The gain over the simple rule shrinks with distance: at 4 hours it is about 0.005 to 0.006 Brier. The first train's 80% range covers 0.746 to 0.772 up to 15 minutes before the second train and 0.782 to 0.791 from 20 minutes. Chances of 40 to 69% run about 5 points low. One change only; train pages still forecast at 60 and 15 minutes on 25 routes.

### Stage 11: upkeep and gap closing - BUILT 2026-12-24
Built: `scripts/passenger_upkeep.py` scores the served model by day, checks the site, disk and capture loss, retrains, promotes only when the paired 95% CI of the Brier difference is below zero with ECE at or below 0.05, and rolls back one step. The site picks up a new model without a restart. Rollback and promotion were run against the running site. No schedule is installed.
Model replaced: run c9049591ba094f1ba30f0d2bc274cf6b uses four times the training pairs and keeps validation days out of the fit and the calibration. Brier 0.03847 against 0.03863 for the Stage 10 run on 325,097 rows (difference CI -0.00024 to -0.00008). The old run was calibrated on those days, so it had the advantage. It beats the simple rule at all 13 lead times, also on new stations and where both trains are new. Largest ECE 0.013 over all rows; on the rows where both trains are new, 0.050 at 10 minutes after planned departure (14 rows only). Against the frozen Stage 5 model the difference CI now spans zero (-0.00006 to 0.00062). Chances of 40 to 69% said 0.571 and happened 0.583.
Ranges: with one width for all stations, unseen stations covered 0.710 to 0.786 from the planned departure to 4 hours before. Each station now follows its own previous seven days: 0.779 to 0.805 there, 0.800 overall. The method was chosen on the validation days.
Fixed on the site after an independent review: chances shown for cancelled or overdue trains, late trains hidden, cut-short trains dropped, empty days called "no trains", past arrival times, joining trains offered as a change, an untrue scorecard sentence, no request limit, unclear screen reader text.
Also: a demo day with made-up trains that CI starts and queries, a package audit in CI, and the test job split in two. All 8 checks passed on GitHub at commit 1991995.
Limit: the model was fitted from an uncommitted tree (model.json says git_dirty true).

### Stage 12: final test - DONE 2026-12-24
Result (reports/final_test/results.json, frozen at commit f568025, 32 days, none dropped, 0 parse errors): GOAL tests 2, 3, 4 and 5 pass on the headline group. Arrivals on 7 unseen routes: MAE 2.341 and 3.492 at 15 and 60 minutes against persistence 2.418 and 3.757; coverage 0.8003, worst route 0.7946; late-risk ECE 0.0174 and 0.0157. Changes on unseen trains or stations: Brier 0.04547 against 0.10342, ECE 0.0066, 19 of 20 stations pass.
Weak spots: on the 9 full days alone test 2 fails at 15 minutes (CI -0.13807 to 0.05859); York fails on 108 rows; at BHM, MAN and BRI the older connection model is better by 0.00086 (CI 0.00054 to 0.00118). After the December timetable change (5 days) all four pass.
GOAL check: 2 to 5 pass in the final test; 1, 6a, 7, 8 and 9 stand as in the README, 8 and 9 for the network service; 6b is not met.
Stronger option: use the older connection model at BHM, MAN and BRI at the times it covers. It must be judged on new days, because these are now used.
The sections below were written before the run.
Freeze commit, models and thresholds, then score split=fresh_test once. Report before and after the 2026-12-13 timetable change separately. No more data is downloaded (my decision, 2026-12-24). The test uses the 32 days that are complete on disk (reports/data_quality/days.csv): 9 with both neighbouring days, scored in full, and 23 without, scored on trains that start and end between 05:00 and 21:00 UK time (the same as UTC on every one of these days). The 18 days with gaps and the 7 missing days are left out, and the report says so. The two groups are reported separately and together.
Why daytime works without neighbours: most of a day's timetable is sent between 01:00 and 04:00 the same morning, so the day's own 24 files hold it.
Daytime rule, built and rehearsed on the 14 validation days (src/rail_risk/passenger/daytime.py, reports/passenger/daytime_rehearsal.json; limits set before the first run). The same 1,386,247 rows were scored from the day's own files and from all files: no outcome changed (limit 0.1%), Brier difference CI -0.00003 to 0.00006 (limit 0.0005), 80% range share moved by 0.0001 (limit 0.01), 0.07% of rows up to two hours ahead were lost (limit 3%). Control: on two days, outside the window 0.5% of outcomes change, which would fail. Daytime trains are a little easier than all trains (Brier 0.0382 against 0.0398), so the two groups must stay separate in the report.
Ranges on patchy days: with station widths taken only from earlier daytime days, coverage is 0.799 with every day there and 0.799 with every second day missing; new stations 0.800 and 0.806, against 0.754 and 0.759 with one width for all.
Limits of the rehearsal: the open days are in summer time and before the December timetable. An incomplete day and a locked day are refused.
Final test script, built and rehearsed on open days (scripts/passenger_final.py, src/rail_risk/passenger/final.py): it scores the change model (c9049591) and the arrival model of the train pages (1e197857) in the same opening, because the locked days open only once, with the older network change model as a reference. `freeze` writes reports/final_test/freeze.json with the commit, a fingerprint of every model and settings file, the limits and the days; `run` stops if anything differs, parses the files on disk from both folders, scores, and writes results only when every day is done; a second run is refused. The headline is all days together, with full and daytime days, and the weeks before and after 2026-12-13, beside it.
Rehearsal evidence: on five full validation days the change answers equal the stored ones with no difference; 5,856 arrival forecasts equal the earlier Stage 4 path with no difference; days parsed again from raw files split over two folders give identical rows. In a throwaway copy with two open days relabelled as locked, the real `run` was killed half way, resumed, finished, and refused to run again. Numbers on a mix of full and daytime validation days with gaps: reports/passenger/final_rehearsal.json (not a result: those days set the models up).
Known limits: the first locked day (2026-10-26) does not see reports from the night before, which changed the arrival error by 0.0006 minutes in the rehearsal. The freshness guard is not scored, because every scored day is complete. With only three days, GOAL test 4 failed at 60 minutes in one rehearsal (CI -0.019 to 0.002), so it is the test closest to failing. Expected run: about 45 minutes and 5 GB.
The run followed on the owner's go.

### Stage 13: retrain, and the next final test - RETRAIN DONE 2026-12-24, TEST WAITING FOR DATA
Retrain: `scripts/passenger_build_pairs.py --used`, then `scripts/passenger_fit.py --used`. With 22 more days (2026-10-26 to 2026-12-07) the change model was not better on the 10 used days kept out (Brier 0.04652 against 0.04635), so the site still serves c9049591. Rule and numbers are in DECISIONS.md.
Next final test: every complete day after 2026-12-21, Christmas week, weekends and bank holidays included, with holidays, weekends and weekdays reported beside the headline. Those days are closed in code. Needs: the new archive days on disk (nothing is downloaded without my go), a second freeze and gate, and the headline fixed before the freeze.

### Stage 14: whole-journey help on the passenger site - BUILT 2026-12-24
Built: when the whole journey ends with a missed change counted in; stay or switch; what to take under a cancelled train and whether the ticket is good on it; how often a change worked on past days; a claim ready to copy; typed questions answered from the train data. Build with `scripts/passenger_past.py` (about 40 s), check with `scripts/passenger_check_journeys.py`.
Evidence, one validation day, so not a final result (reports/passenger/journeys.json): 1,926 journeys with a change, 0.922 there by the time given as 9 in 10, mean error 7.79 minutes against 9.06 when a missed change is ignored.
Limits: past reliability counts days on disk since 2026-07-27, and only at the 20 change stations. Only Avanti's Delay Repay rules are read. The ranges are wider than 8 in 10. A demo with made-up trains shows no past days.
Next: last train warning, walking pace, journey alerts, the other companies' Delay Repay rules.

### Stage 15: early warning, be there by, follow a journey - BUILT 2026-12-25
Built: a warning when the vehicle for a train will be back too late from its previous trip, before the feed shows a delay (`turns.py`); the latest journey that still gets there by a time with the chance asked for (`/api/by`); a followed journey that moves along with the passenger and says once when the plan should change (`/api/watch`, both in `planner.py`). Fit with `scripts/passenger_turns.py`, check with `scripts/passenger_check_trips.py`. The board must be rebuilt once for the vehicle links.
Evidence, all on validation days, so not a final result: DECISIONS.md, 2026-12-25.
Limits: the warning catches about 1 late start in 18 an hour before departure. Following works while the page is open; messages to a closed phone need hosting. The planner's stated chances run high on disrupted days, so the page shows bands. A demo with made-up trains has no vehicle links, so it never warns.
Next: live feed and hosting; last way home; the change model does not use the vehicle link yet.

### Stage 16: the site becomes an app - BUILT 2026-12-25
Built: tabs, station boards, saved and recent journeys, the nearest station, a network page, installing on a phone and the last known times with no signal (`static/more.js`, `static/sw.js`); a record for every train with the reasons given (`history.py`, `scripts/passenger_history.py`); how a route runs hour by hour and the last way home (`pages.py`). The board must be rebuilt once for the reasons and coaches.
Evidence: DECISIONS.md, 2026-12-25. The records are counts of past open days, not a model result.
Limits: a replay, not live. The reasons use 2016 wording, so newer codes are not named. Alerts need the page open. Not tried on a real phone.
Next: live feed and hosting; National Rail's current reason wording.

### Stage 17: ready to go live - BUILT AND CONNECTED FOR A CHECK 2026-12-25
Built: the live board (`live.py`), the feed that fills it (`feed.py`), alerts to a closed phone (`push.py`), one command that runs all three (`run --live --go-live`), a container and hosting steps (`infra/HOSTING.md`).
Evidence: recorded days, and the real feed on Christmas morning (83 trains). DECISIONS.md, 2026-12-25.
Open: the live site on a normal weekday, a real iPhone, a server and a domain.
Added the same day: records to 2026-12-21 and a nightly step for new days, a crowd test, a self-check. Demo tickets with refund answers in the chat, and the chat on its own page.
Next: an end date for the kept days, so that the nightly step can add them; current reason wording from the feed's reference file.

### Stage 18: fit to open to the public - BUILT 2026-12-30
Built: a credit to National Rail on every page, a privacy page, `/api/health` for an outside checker, messages to an address of the owner's choice when something is wrong, a backup and its restore, a limit on alerts for each visitor, one button that really clears everything on the device, and a CI job that builds and starts the site's container.
Evidence: DECISIONS.md, 2026-12-30.
Open: a server and a domain, the name and address for the privacy page, National Rail's logo and their answer on showing our ranges beside Darwin's times, the timetable file's terms, a real iPhone.
Added 2026-12-31: disruption, lift and station messages, how full each coach is, a train map, journeys of today with more than one change, and a day filled from the timetable when its list was missed.

Added the same day, second round: usual platforms, extra time at changes, via and avoid for today, sorting, take me home, usual train, when to set off, meeting somebody, reading aloud, a calendar entry for today, and rights and help on a page and in the chat.

Next: a chance for journeys with two changes; step-free routes; Delay Repay rules of the companies whose pages could not be read.
