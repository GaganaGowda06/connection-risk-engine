# ruff: noqa: E501
"""Demo tickets: what a ticket's journey is owed when it runs late, and late trains to try one on.

A demo ticket is kept in the browser. It can't be used to travel and no money is taken. The train
times, the delay and the rules behind an answer are the real ones, and a sum of money is only given
when the company's own rules have been read and the price was typed in.
"""

import threading
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

LOOK_BACK_S = 2 * 3600
# minutes late: one too short to claim for, then one for each step of the usual rules
STEPS = ((10, 15), (15, 30), (30, 60), (60, 180))
REFUND = "https://www.nationalrail.co.uk/help-and-assistance/compensation-and-refunds/"
_lock = threading.Lock()
_late: dict = {}


def owed(share: dict | None, kind: str | None, price: float | None) -> Decimal | None:
    if not share or not kind or not price:
        return None
    return (Decimal(str(price)) * Decimal(str(share[kind]))).quantize(
        Decimal("0.01"), ROUND_HALF_UP
    )


def _percent(x: float) -> str:
    return f"{x * 100:g}%"


def _minutes(n: int) -> str:
    return f"{n} minute{'' if n == 1 else 's'}"


def said(c: dict, ticket: dict | None, expected_late: int | None) -> tuple[str, list[dict]]:
    """What to tell somebody who asks for their money back, from the claim facts `c`."""
    rule, late = c["rule"], c["late_min"]
    kind, price = (ticket or {}).get("type"), (ticket or {}).get("price")
    page = [{"text": f"Claim from {p['name']}", "href": p["url"]} for p in rule["pages"]]
    refund = [{"text": "National Rail's refund rule", "href": REFUND}]
    if c["cancelled"] and late is None:
        back = f"your £{price:.2f}" if price else "the price of an unused ticket"
        return (
            f"Your train is cancelled, so you have two choices. If you don't travel, whoever sold you the ticket gives back {back}, with no fee. "
            f"If you take another train and get to {c['to']} late, claim for the delay instead. {rule['text']}"
        ), refund + page  # fmt: skip
    if late is None:
        now = (
            "I don't have an arrival time for it yet."
            if expected_late is None
            else f"It's expected {_minutes(expected_late)} late at {c['to']}."
            if expected_late > 0
            else f"It's expected at {c['to']} on time."
        )
        chance = c["p_15_late"]
        odds = (
            ""
            if chance is None
            else f" The chance of it being 15 or more minutes late is {'under 1%' if chance < 0.01 else 'over 99%' if chance > 0.99 else f'{chance:.0%}'}."
        )
        return f"Not yet, because the journey isn't finished. {now}{odds} {rule['text']}", page
    head = f"You got to {c['to']} {_minutes(late)} late" if late else f"You got to {c['to']} on time"  # fmt: skip
    if c["counted_on"] == "next_train":
        head += ", counting the next train after you missed your change"
    if not rule["checked"]:
        if late < 15:
            return f"Unfortunately not. {head}. Train companies pay from 15 or 30 minutes late, so you're not eligible for this one.", []  # fmt: skip
        return f"You may be eligible. {head}. {rule['text']}", page
    if rule["share"] is None:
        short = rule["from_min"] - late
        near = f" It was {_minutes(short)} short." if 0 < short <= 5 else ""
        return f"Unfortunately not. {head}. {rule['company']} pays from {rule['from_min']} minutes late, so you're not eligible for this one.{near}", []  # fmt: skip
    if kind is None:
        return f"Yes, you're eligible. {head}. {rule['text']}{_by(c)}", page
    money = owed(rule["share"], kind, price)
    pays = f"{rule['company']} pays {_percent(rule['share'][kind])} of a {kind} ticket"
    sum_ = f"so you can claim £{money} of the £{price:.2f} you paid" if money is not None else "so you can claim"  # fmt: skip
    return f"Yes, you're eligible. {head}. {pays}, {sum_}.{_by(c)} You send the claim yourself, on its own page, with your ticket.", page  # fmt: skip


def _by(c: dict) -> str:
    days = c["rule"]["claim_within_days"]
    if not days:
        return ""
    last = date.fromisoformat(c["travel_day"]) + timedelta(days=days)
    return f" Claim by {last.day} {last:%B}."


def pick(
    tickets: list[dict], mine: str | None, stations: set[str], clock: str | None
) -> list[dict]:
    """The tickets a question could be about."""
    if mine and not stations and not clock:
        return [t for t in tickets if t["mine"] == mine]
    return [t for t in tickets if stations <= {t["from"], t["to"]} and clock in (None, t["dep"])]


def ran_late(A, now: int) -> list[dict]:
    """Trains that reached their last stop late in the last two hours, a few for each step."""
    at = now - now % 60
    with _lock:  # the same for everybody: work it out once a minute
        if _late.get("at") != (A.BOARD, at):
            _late.update(at=(A.BOARD, at), found=_ran_late(A, at))
        return _late["found"]


def _ran_late(A, now: int) -> list[dict]:
    rows = A.board()._all(
        """
        WITH v AS MATERIALIZED (SELECT rid, max(arr) AS arr FROM visits
             WHERE arr BETWEEN ? AND ? AND seen <= ? GROUP BY rid)
        SELECT v.rid, max(e.actual) - v.arr AS late FROM v JOIN events e ON e.rid = v.rid
          AND e.event = 'arr' AND e.arr = v.arr AND e.actual IS NOT NULL AND e.t <= ?
        GROUP BY v.rid HAVING late BETWEEN ? AND ? ORDER BY v.arr DESC""",
        (now - LOOK_BACK_S, now, now, now, STEPS[0][0] * 60, STEPS[-1][1] * 60),
    )
    groups: dict[tuple, list] = {s: [] for s in STEPS}
    for r in rows:
        late = r["late"] // 60
        step = next((s for s in STEPS if s[0] <= late < s[1]), None)
        if step is None or len(groups[step]) >= 6:
            continue
        t = A.known_train(r["rid"], now)
        if not t or any(c["cancelled"] for c in t["calls"]):
            continue
        a, z = t["calls"][0], t["calls"][-1]
        if not (a["crs"] and z["crs"] and a["dep"] and z["arr_actual"]) or a["crs"] == z["crs"]:
            continue
        late = (z["arr_actual"] - z["arr"]) // 60
        if step[0] <= late < step[1]:
            groups[step].append((t, a, z, late))
    out = []
    for step in STEPS:
        # first those whose rules we have read, so that there is a sum to work out
        known = sorted(groups[step], key=lambda x: not A.J.claim_rule(x[0]["toc"], "", None)["checked"])  # fmt: skip
        out += [
            {"mine": t["rid"], "operator": A.operator(t["toc"]), "late_min": late,
             "from": {"crs": a["crs"], "name": a["name"]}, "to": {"crs": z["crs"], "name": z["name"]},
             "departure": A.iso(a["dep"]), "arrival": A.iso(z["arr"])}
            for t, a, z, late in known[:2]
        ]  # fmt: skip
    return out
