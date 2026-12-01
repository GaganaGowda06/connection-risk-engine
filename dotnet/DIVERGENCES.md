# Where the C# service differs from the Python service

This file lists every known difference between the C# port in this folder and the Python service
in `src/rail_risk/serving`. The port reads the same committed sample ledger and is checked against
values the Python service computes. It does not score anything and it does not replace the Python
service. Parity is checked on values, not on the text of numbers.

1. The `fallback_w` column. The committed sample ledger has no `fallback_w` column in either the
   arrival or the pair table. The Python service reads a missing column as 0.0, and the port does the
   same. When a ledger does have the column, the port reads the stored value. Only the absent case
   has been tested, because the sample is the only ledger in this clone.

2. Ledgers with no `fresh` meta key. When that key is missing, the Python service falls back to
   reading an older state blob to find the data clock. The port does not do this. A ledger without
   the key reports "no data ingested yet" and is marked stale. The sample ledger and ledgers written
   by the current replay engine carry the key.

3. The MCT source. The Python service can fall back to `data/ref/mct.csv` when a ledger has no MCT
   stamp. The port reads only the stamp stored in the ledger. That CSV file is not committed. The
   sample ledger is stamped, so it is not affected. A ledger with no stamp reports that no MCT source
   exists, and a connection answer is then refused.

4. Order of rows that tie. Python sorts snapshots with pandas, whose sort is not guaranteed to be
   stable when two rows have the same time. The port orders by snapshot time and then by the order
   the rows were written to the ledger. The sample has one such tie, a service that appears on two
   routes at one snapshot time, and the port matches Python on it. The Python order for that case is
   checked against the real endpoint when the fixture is written. For the latest row of each inbound
   service on the inbound list, the port takes the last row in the same order. A different ledger
   could break a tie differently, and the live two-service comparison is where that would show.

5. Order of grouped rows. The Python queries that group rows rely on the order SQLite happens to
   return. The port states the order in the query. On the sample ledger the two give identical
   output. That is not proven for other ledgers.

6. Number text. JSON numbers can be written differently by the two services, for example 1 and
   1.0, or the case of an exponent. The comparisons parse both sides and compare values, so these
   are treated as equal. A client that compares raw text would see a difference.

7. The `uptime_s` field. It is the seconds since each process started, so it differs on every run.
   The comparisons leave it out.

8. The wording of 422 answers. For a malformed request both services answer 422 with a `detail`
   list, and both reject the same inputs: a rid that is not 15 digits, a hub other than BHM, MAN or
   BRI, a station code that is not three letters, a time not shaped YYYY-MM-DD[ T]HH:MM, and values
   outside the limits. The type, message and extra fields inside each item differ, because the
   Python text comes from its validation library. The one exception is a `/services` request with
   neither origin nor dest, where both services return the same sentence.

9. A missing ledger file. When the ledger file does not exist, the Python service creates an empty
   ledger and reports "no data ingested yet". The port opens the ledger read-only and never creates
   it, so every endpoint answers 503 with "state not ready" and the reason. A ledger that exists but
   holds no hours behaves as in Python.

10. Whole numbers in the query string. Settled by sending number forms to both services for
    `limit` and `window_min` on `/services` and for `limit` on `/inbound`. The Python service
    accepts surrounding spaces, a plus sign, leading zeros, a fraction of zeros only (5.0 and 5.00)
    and single underscores between digits (5_0 reads as 50). It rejects 5.5, 1e1, 0x5, 5., .5, an
    empty value, full-width digits, True, and anything below or above the limits. The first version
    of the port accepted only 5, +5 and 05. It now accepts and rejects exactly the same forms, and
    the live script sends all 19 forms to both services with no difference. The recorded fixtures
    pin the result, so CI keeps it without Python. Numbers too large for 64 bits were not sent, and
    both services are expected to answer 422 for them, which was not tested. The acceptance of
    surrounding spaces and underscores is the behaviour of Python's int(), copied so that the two
    services agree. It is not a designed feature of the API, and nothing relies on it.

How these differences are checked. `dotnet/parity/live_parity.py` starts the C# service and drives
the Python service in process, sends both the same requests on the sample ledger and on four
damaged copies and an empty ledger, and compares the answers by value. A 422 is compared on which
inputs it rejected, not on its message. It also checks that a missing ledger file gives Python 200
and the port 503, which is divergence 9. `dotnet/parity/record_fixtures.py` stores the Python
answers for 128 requests, and the C# test ReplayTests replays them without Python. Both use the
Python service with the MCT table path pointed at a file that does not exist, as the Python tests
do, so the fallback in divergence 3 is not exercised.
