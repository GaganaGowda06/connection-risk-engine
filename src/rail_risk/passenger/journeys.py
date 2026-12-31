# ruff: noqa: E501
"""What the numbers mean for a whole journey: when it ends, whether to switch, and what a ticket or
a delay entitles somebody to. Pure functions: the API gives them trains and chances.
"""

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np
import yaml

from rail_risk.passenger.past import LEVELS
from rail_risk.repay import RepayError, load_rules

ACCEPTANCE = Path("config/ticket_acceptance.yaml")
REPAY = Path("config/delay_repay.yaml")
CLAIM_PAGES = Path("config/claim_pages.yaml")
CLEARLY_S = 300  # another train must still win by this much when it runs late
LATE_S = 900


@dataclass
class Trip:
    """When a journey ends: arrivals (epoch seconds at LEVELS) with the chance of each. Chances
    that add up to less than one leave the rest to a later train nobody has worked out."""

    parts: list[tuple[float, np.ndarray]]

    def by(self, t: float) -> float:
        """The chance of having arrived by the end of second `t`."""
        total = 0.0
        for w, q in self.parts:
            x = q + np.arange(len(q)) * 1e-3  # equal quantiles are allowed
            total += w * float(np.interp(t + 1, x, LEVELS, left=0.0, right=1.0))
        return total

    def at(self, p: float) -> int | None:
        """The earliest whole minute by which the journey has ended with chance `p`."""
        lo = int(min(q[0] for _, q in self.parts) // 60)
        hi = int(max(q[-1] for _, q in self.parts) // 60) + 1
        if self.by(hi * 60) < p:
            return None
        while lo < hi:
            mid = (lo + hi) // 2
            if self.by(mid * 60) >= p:
                hi = mid
            else:
                lo = mid + 1
        return hi * 60


def onward_weights(chances: list[float], arrivals: list[float]) -> list[float]:
    """The chance of ending up on each onward train, in order of departure, when the passenger
    takes the first one they can reach that is not overtaken. Reaching one means reaching every
    later one too, so the chances may only rise."""
    keep = [
        i for i, t in enumerate(arrivals)
        if i == 0 or not any(u <= t for u in arrivals[i + 1 :])
    ]  # fmt: skip
    out, had = [0.0] * len(chances), 0.0
    for i in keep:
        now = max(had, chances[i])
        out[i] = now - had
        had = now
    return out


def advise(mine: dict, others: list[dict]) -> dict:
    """Switch only when another journey would still arrive clearly sooner on a bad day than this
    one is likely to. Each has likely and late (epoch seconds, or None when not worked out).
    A train that leaves before this one was due to is not news to somebody who chose this one, and
    after a cancellation they may not be there in time for it."""
    after = [o for o in others if o["leaves"] >= mine["start"]["dep"]]
    if mine["cancelled"]:
        best = min(
            after or others, key=lambda o: (o["likely"] is None, o["likely"] or 0), default=None
        )
        return {"say": "cancelled", "pick": best}
    if mine["likely"] is None or mine["late"] is None:
        return {"say": "too_early", "pick": None}
    top = mine["likely"] - CLEARLY_S
    better = [o for o in after if o["late"] is not None and o["late"] <= top]
    if better:
        return {"say": "switch", "pick": min(better, key=lambda o: o["likely"])}
    return {"say": "stay", "pick": None}


# ---------------------------------------------------------------- tickets


@lru_cache(maxsize=1)
def acceptance() -> dict:
    return yaml.safe_load(ACCEPTANCE.read_text())


def ticket_note(cancelled: dict | None, toc: str, dep: int) -> dict:
    """Whether a ticket for one train is good for another leaving at `dep`. `cancelled` is the
    lost train as {dep}, or None when nothing was cancelled."""
    rule = acceptance()
    if cancelled is None:
        return {
            "code": "check",
            "text": "Only if your ticket allows it. An Advance ticket is normally for the booked train only.",
        }
    if toc not in rule["operators"]:
        return {
            "code": "ask",
            "text": "This company isn't in the National Rail scheme. Ask staff before you board.",
        }
    if abs(dep - cancelled["dep"]) > rule["hours"] * 3600:
        return {
            "code": "ask",
            "text": f"This is more than {rule['hours']} hours from your cancelled train. Ask staff before you board.",
        }
    return {"code": "accepted", "text": "You can use the ticket for your cancelled train, if you bought it before that train was due to leave."}  # fmt: skip


# ---------------------------------------------------------------- delay compensation


@lru_cache(maxsize=1)
def repay_rules():
    return load_rules(REPAY)


@lru_cache(maxsize=1)
def claim_pages() -> dict:
    return yaml.safe_load(CLAIM_PAGES.read_text())["pages"]


def claim_rule(toc: str, name: str, late_min: int | None) -> dict:
    """The share of the ticket price the company's own page gives for a delay, when we have read
    that page. Never an amount, and never a guess for a company we have not checked."""
    pages = [{"name": n, "url": u} for n, u in claim_pages().get(toc, [])]
    try:
        op = repay_rules().operator(toc)
    except RepayError:
        return {"checked": False, "company": name, "url": pages[0]["url"] if len(pages) == 1 else None, "pages": pages, "claim_within_days": None, "share": None, "from_min": None,
                "text": f"We haven't checked the rules for {name}. Some companies pay from 15 minutes late and some from 30, so look at the company's Delay Repay page."}  # fmt: skip
    first = op.tiers[0].from_min
    tier = next((t for t in reversed(op.tiers) if late_min is not None and late_min >= t.from_min), None)  # fmt: skip
    if late_min is None:
        text = f"{op.name} pays from {first} minutes late."
    elif tier is None:
        text = f"{op.name} pays from {first} minutes late, so this isn't enough to claim."
    else:
        text = f"For {late_min} minutes late, {op.name} pays {tier.share('single'):.0%} of a single ticket or {tier.share('return'):.1%} of a return.".replace(".0%", "%")  # fmt: skip
    return {"checked": True, "company": op.name, "url": op.source_url, "pages": [{"name": op.name, "url": op.source_url}], "claim_within_days": op.claim_window_days, "from_min": first,
            "share": None if tier is None else {"single": tier.share("single"), "return": tier.share("return")}, "text": text}  # fmt: skip
