# ruff: noqa: E501
"""Be there by a time, and stay with somebody until they are.

`arrive_by` finds the latest journey that still gets there by a deadline with the chance asked
for, counting late trains, missed changes and trains cancelled after we looked. `watch` says where
somebody is on the journey they follow and whether their plan should change now.
Both read trains and chances through the API module, `A`, so they know only what is known now.
"""

from rail_risk.passenger import journeys as J

SLICE_MIN, SLICES = 90, 6  # how far back from the deadline to look, and in what steps
# Share of stops cancelled later than this many hours before departure (every sixth train day)
CANCEL = ((0.5, 0.007), (1.5, 0.016), (3, 0.022), (8, 0.028), (1e9, 0.035))
HOPELESS = 0.05  # not worth offering below this
STOPS_AHEAD = 4  # change stations to look at from a moving train
UNLIKELY = 0.4  # below this the change is planned as missed


def paper_chance(A, c, now: int) -> float:
    """The chance of a change too far ahead for the change model: the first train's usual spread of
    arrivals against the second train's planned departure."""
    trip = J.Trip([(1.0, A.ends_at(c.a, c.ca, now))])
    return trip.by(c.cz["dep"] - c.need * 60)


def cancel_chance(A, trains: list[dict], now: int) -> float:
    """That any of these trains is cancelled between now and leaving."""
    stays = 1.0
    for t in trains:
        first = next(c for c in t["calls"] if c["dep"] is not None)
        if first["dep_actual"] is not None:
            continue
        w = A.turn(t, now)
        ahead = max(0, first["dep"] - now) / 3600
        stays *= 1 - (w["cell"]["cancelled"] if w and w["cell"] else next(p for h, p in CANCEL if ahead <= h))  # fmt: skip
    return 1 - stays


def arrive_by(A, o: str, d: str, deadline: int, now: int, sure: float) -> dict:
    """The latest journey that is there by `deadline` with chance `sure`, and its neighbours. When
    a journey is cancelled its passengers move to the best one that leaves after it."""
    seen: dict[str, dict] = {}
    for k in range(SLICES):
        lo = deadline - (k + 1) * SLICE_MIN * 60
        at = max(lo, now)
        minutes = (lo + SLICE_MIN * 60 - at) // 60
        if minutes > 0:
            live = A.iso(at)[:16] if lo > now else None  # from now on, a late train still counts
            for x in A.options_for(o, d, now, live, minutes, ahead=True):
                if not x["cancelled"] and x["trip"] and x["start"]["dep"] < deadline:
                    seen.setdefault(x["id"], x)
        found = chances(A, list(seen.values()), deadline, now)
        good = [x for x in found if x["by"] >= sure]
        if (good and found[0] is not good[0]) or lo <= now:
            break
    pick = max(good, key=lambda x: (x["leaves"], x["by"]), default=None)
    safest = max(
        (x for x in found if x["by"] >= HOPELESS),
        key=lambda x: (x["by"], x["leaves"]),
        default=None,
    )
    top = pick or safest
    after = [x for x in found if top and x["leaves"] > top["leaves"] and x["by"] >= HOPELESS
             and x["by"] == max(y["by"] for y in found if y["start"]["dep"] == x["start"]["dep"])]  # fmt: skip
    before = [x for x in found if top and x["leaves"] < top["leaves"] and x["by"] >= top["by"]]
    return {
        "pick": pick,
        "safest": safest,
        "later": after[:3],
        "earlier": before[-1:],
        "found": found,
    }


def chances(A, found: list[dict], deadline: int, now: int) -> list[dict]:
    """The journeys in order of leaving, each with the chance of being there in time (by)."""
    found = sorted(found, key=lambda x: (x["leaves"], x["id"]))
    for i in range(len(found) - 1, -1, -1):
        x = found[i]
        trains = [A.known_train(r, now) for r in x["id"].split("-")[:2]]
        x["off"] = cancel_chance(A, trains, now)
        gone = set(x["id"].split("-")[:2])
        rest = [y["by"] for y in found[i + 1 :] if not gone & set(y["id"].split("-")[:2])]
        x["by"] = (1 - x["off"]) * x["trip"].by(deadline) + x["off"] * max(rest, default=0.0)
    return found


# ---------------------------------------------------------------- following a journey


def from_train(A, t: dict, d: str, start: dict, now: int) -> list[dict]:
    """Ways on for somebody sitting on `t`: stay to `d` when it goes there, or change at one of the
    next covered stations."""
    out, tried = [], 0
    for call in t["calls"]:
        if call["arr"] is None or call["seq"] <= start["seq"] or call["cancelled"]:
            continue
        if call["arr_actual"] is not None or call["crs"] is None:
            continue
        if call["crs"] == d:
            out.append({**_base(t, start, call), "id": t["rid"], "kind": "direct", "hub": None, "tocs": [t["toc"]],
                        "chance": None, "trip": J.Trip([(1.0, A.ends_at(t, call, now))])})  # fmt: skip
            break
        if call["crs"] not in A.scorer().hubs or tried == STOPS_AHEAD:
            continue
        tried += 1
        lo = min(call["arr"], A.best(call, "arr"))
        hi = A.best(call, "arr") + A.scorer().max_gap * 60
        ways = [A.Change(t, call, z, cz, call["crs"], start, end) for z, cz, end in A.trains_between(call["crs"], d, lo, hi, now)
                if z["rid"] != t["rid"] and not (cz["cancelled"] or end["cancelled"]) and cz["dep_actual"] is None]  # fmt: skip
        ways = sorted((c for c in ways if c.fits()), key=lambda c: c.finish["arr"])[:3]
        later = [[x for x in A.later_changes(c, d, now)] for c in ways]
        said = iter(A.judge([*ways, *(x for xs in later for x in xs)], now))
        got = [next(said) for _ in ways]
        for c, g, xs in zip(ways, got, later, strict=True):
            trip = A.whole_trip(c, g, [(x, next(said)) for x in xs], now)
            if trip and trip.at(0.5):
                out.append({**_base(t, start, c.finish), "id": f"{t['rid']}-{c.z['rid']}-{c.hub}", "kind": "change",
                            "hub": c.hub, "tocs": [t["toc"], c.z["toc"]], "chance": g["chance_of_making_it"], "trip": trip,
                            "at_hub": c.cz})  # fmt: skip
    for x in out:
        x["likely"], x["late"] = x["trip"].at(0.5), x["trip"].at(0.9)
    return out


def _base(t: dict, start: dict, finish: dict) -> dict:
    return {"start": start, "finish": finish, "cancelled": False, "past": None, "leaves": start["dep"]}  # fmt: skip


def watch(A, mine: str, o: str, d: str, now: int) -> dict:
    """Where they are, what to do next, and at most one change of plan."""
    me = A._mine(mine, o, d, now)
    part = mine.upper().split("-")
    a = A.known_train(part[0], now)
    start = me["start"]
    out = {"me": me, "from": o, "mine": mine.upper(), "alert": None, "train": a, "board": start}
    if me["finish"]["arr_actual"] is not None and me["kind"] == "direct":
        return {**out, "stage": "arrived"}
    if start["dep_actual"] is None and _still_waiting(a, start):
        return {**out, "stage": "waiting", **_waiting(A, me, o, d, now)}
    if me["hub"]:
        hub, z = me["hub"], A.known_train(part[1], now)
        ca, cz = _at(a, hub, "arr", start), _at(z, hub, "dep")
        if ca["arr_actual"] is None:
            return {**out, "stage": "riding", "next": ca, "then": cz, **_riding(A, me, a, z, start, d, now)}  # fmt: skip
        ready = ca["arr_actual"] + (A.minutes_needed(hub, a["toc"], z["toc"]) or 0) * 60
        if cz["dep_actual"] is not None and ready <= cz["dep_actual"]:  # they were in time for it
            return watch(A, z["rid"], hub, d, now)
        others = [x for x in A.options_for(hub, d, now) if not x["cancelled"] and x["leaves"] >= max(ready, now) and x["likely"]]  # fmt: skip
        others = [x for x in others if x["id"].split("-")[0] != z["rid"]]
        out |= {"stage": "changing", "board": cz, "train": z, "at": hub}
        if cz["dep_actual"] is not None:
            pick = min(others, key=lambda x: x["likely"], default=None)
            return {**out, "alert": {"code": "missed", "pick": pick, "from": hub}}
        rest = {**me, "start": {"dep": ready}, "cancelled": bool(cz["cancelled"] or me["finish"]["cancelled"])}  # fmt: skip
        return {**out, "alert": _alert(J.advise(rest, others), hub)}
    others = [x for x in from_train(A, a, d, start, now) if x["id"] != a["rid"]]
    said = J.advise(me, others)
    end = next((c for c in a["calls"] if c["crs"] == d and c["arr"] is not None and c["seq"] > start["seq"]), None)  # fmt: skip
    return {**out, "stage": "riding", "next": end, "alert": _alert(said, o)}


def _still_waiting(t: dict, start: dict) -> bool:
    """No departure report can also mean that nobody sent one: a report from further on settles it."""
    return not any(c["seq"] > start["seq"] and (c["arr_actual"] or c["dep_actual"]) for c in t["calls"])  # fmt: skip


def _waiting(A, me: dict, o: str, d: str, now: int) -> dict:
    first = me["id"].split("-")[0]
    others = [x for x in A.options_for(o, d, now) if not x["cancelled"] and x["id"].split("-")[0] != first and x["likely"]]  # fmt: skip
    alert = _alert(J.advise(me, others), o)
    return {"alert": alert}


def _riding(A, me: dict, a: dict, z: dict, start: dict, d: str, now: int) -> dict:
    """On the first train of two: another way on, or the next train when this change looks lost."""
    others = [x for x in from_train(A, a, d, start, now) if x["id"] != me["id"]]
    said = J.advise(me, others)
    alert = _alert(said, None)
    if alert is None and me["chance"] is not None and me["chance"] < UNLIKELY:
        # worth knowing, but nothing to do yet: they may still make it, so the plan stays
        after = [c for c in A.later_changes(A.Change(a, _at(a, me["hub"], "arr", start), z, _at(z, me["hub"], "dep"), me["hub"], start, me["finish"]), d, now)]  # fmt: skip
        alert = {"code": "unlikely", "pick": None, "then": min(after, key=lambda c: c.finish["arr"], default=None), "from": None}  # fmt: skip
    return {"alert": alert}


def _at(t: dict, crs: str, ev: str, after: dict | None = None) -> dict:
    return next(c for c in t["calls"] if c["crs"] == crs and c[ev] is not None and (after is None or c["seq"] > after["seq"]))  # fmt: skip


def _alert(said: dict, frm: str | None) -> dict | None:
    if said["say"] not in ("switch", "cancelled"):
        return None
    return {"code": said["say"], "pick": said["pick"], "from": frm}
