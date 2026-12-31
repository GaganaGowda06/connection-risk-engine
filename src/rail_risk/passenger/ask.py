# ruff: noqa: E501
"""Answers typed questions from the same facts the pages show.

`read` turns a question into what is asked, which stations and which time, by fixed rules. `reply`
looks the answer up. It never writes a sentence that is not filled from the train data or from a
rule somebody has read, and when it can't tell what is meant or doesn't know, it says so.
"""

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from fastapi import HTTPException

from rail_risk.passenger import journeys as J
from rail_risk.passenger import pages as G
from rail_risk.passenger import rights as W
from rail_risk.passenger import tickets as T
from rail_risk.passenger import today as Y
from rail_risk.passenger.clock import LONDON

# the first that matches is what the question is about
ABOUT = [
    ("claim", r"refund|compensat|delay ?repay|money back|claim|reimburse|\bowed?\b|entitled|how much (will|do|can|would|could|did) (i|we) get"),
    ("ticket", r"\b(use|valid|accept\w*|allowed|travel|take|get on|board|good|work)\b.*\bticket|\bticket\b.*\b(use|valid|accept\w*|allowed|good|work|another|other|different|next)\b|(allowed|can i|could i|am i able).*\b(take|board|get on|catch|use|travel)\b.*\b(another|other|different|next|avanti|lnr|northwestern|crosscountry|company|operator)\b"),
    ("booking", r"\bbook(ing|ings|ed)?\b|reserv|\bseats?\b|e-?ticket|railcard|\bfares?\b|\bprices?\b|\bcost\b|how much|\bpay(ment)?\b|\bbuy\b|collect|\btickets?\b|receipt"),
    ("why", r"\bwhy\b|reason|what('s| is) (wrong|happening|going on)|what happened"),
    ("switch", r"switch|quicker|faster|sooner|should i (stay|wait|take|get|change to)|better (train|option)|another (train|way|route)|other (train|option|way|route)s?|alternativ|which train|earlier train|swap"),
    ("change", r"\b(make|miss|missed|catch|get)\b.*\b(change|connection|connecting|second train|next train|it)\b|connection|\bmy change\b|time to change|enough time"),
    ("cancelled", r"cancel|\brunning\b|still going"),
    ("platform", r"platform"),
    ("next", r"next (train|one|service)|\b(first|last) (train|one|service)|trains? (from|to|between)\b|when('s| is) the (next|first|last)|what trains|list"),
    ("arrive", r"arriv|reach|get (there|in|to)|\beta\b|\bdue\b|\blate\b|delay|on time|how long|what time|when (will|do|does|is|are)|\bland\b"),
    ("where", r"\bwhere\b|how far|which station|location|\bnow\b|track"),
    ("ends", r"destination|final stop|last stop|terminat|end up|going to"),
    ("stops", r"\bstops?\b|\bcall(s|ing)?\b|stations"),
]  # fmt: skip
MISSED = r"\b(i('ve| have)?|we('ve| have)?|just) (just )?missed (my|the|a|our) (\S+ )?(train|bus)\b"
# what we have no data for, and who does
NOT_HERE = [
    (r"\bbusy\b|crowded|how full|packed|get a seat|find a seat", "I don't know how full that train is. Some companies tell us, and only while it's running."),
    (r"toilet|wi-?fi|\bplug|socket|step.?free|wheelchair|accessib|\blifts?\b|parking|\bbikes?\b|bicycle|\bcafe\b|\bfood\b|luggage|\bdogs?\b|\bpets?\b", "I don't have details of what's on the train or at the station."),
    (r"\bfares?\b|\bprices?\b|\bcost\b|how much (is|are|does|would) .*(ticket|train|travel|go|get to)|cheap", "I don't have ticket prices."),
]  # fmt: skip
FULL = (
    NOT_HERE[0][0]
    + r"|(emptiest|quietest|least busy) (coach|carriage)|(which|what) (coach|carriage)"
)
LIFTS = r"\blifts?\b|escalator"
TROUBLE = r"disrupt|engineering work|line (is |been )?(closed|blocked|shut)|\b(any|are there|what) (\w+ )?(problems?|issues?|trouble)\b|\bproblems? (on|with|between|at) "
# "the one after that": the train after the last one spoken of
LAST = r"\blast (direct )?(train|one|service|way home)\b"
LATER = r"\b(ones?|trains?) (right |just |straight )?after (that|this|it|them|those)\b|^(and |what about )?after that( one)?\W*$|\b(later|following) (ones?|trains?)\b"
NEARBY = r"\b(nearest|closest)\b.*\bstations?\b|\bstations?\b.*\bnear (me|here)\b"
OFF_TOPIC = r"\b(pubs?|bars?|restaurants?|hotels?|weather|taxis?|uber|shops?|supermarkets?)\b"
WEEK = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
FEASTS = {r"christmas eve": (12, 24), r"christmas day": (12, 25), r"boxing day": (12, 26), r"new year'?s eve": (12, 31), r"new year'?s day": (1, 1)}  # fmt: skip


def day_asked(low: str, today: date) -> date | None:
    """The day a question names, when it is not today."""
    if re.search(r"day after tomorrow", low):
        return today + timedelta(days=2)
    if re.search(r"\btomorrow\b", low):
        return today + timedelta(days=1)
    named = next((md for rule, md in FEASTS.items() if re.search(rule, low)), None)
    month = "|".join(MONTHS)
    m = re.search(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?(?: of)? ({month})[a-z]*\b", low)
    w = re.search(rf"\b({month})[a-z]* (\d{{1,2}})(?:st|nd|rd|th)?\b(?!:)", low)
    if m or w:
        named = (MONTHS.index(m[2]) + 1, int(m[1])) if m else (MONTHS.index(w[1]) + 1, int(w[2]))
    if named:
        try:
            on = date(today.year, *named)
            on = on if on >= today else date(today.year + 1, *named)
        except ValueError:
            return None
        return None if on == today else on
    for i, name in enumerate(WEEK):
        if re.search(rf"\b{name}\b", low):
            ahead = (i - today.weekday()) % 7
            return today + timedelta(days=ahead) if ahead else None
    return None


# where the question is really "where does it go", not "where is it"
ENDS = r"where (is|does|will).*(going|go|end|terminat)|(what|which)('s| is)? (the |its |my |our )?(final |last )?(destination|stop)\b"
ARRIVE_AT_END = r"destination.*(time|when|reach|arriv)|(time|when|reach|arriv).*destination"
WAY = r"(?P<way>from|leaving|leaves|to|towards|for|reach|reaching|into|at|via|between|and)\s+(the\s+)?$"
# station names that are also ordinary words: only taken with a capital letter
WORDS = {"deal", "hope", "march", "battle", "wool", "ash", "ware", "lee", "rye", "stone", "hook", "lake", "ford", "sandy",
         "sale", "street", "par", "sway", "flint", "fleet", "reading", "bugle", "manors", "poole", "ore", "wick", "dent", "stow"}  # fmt: skip
CITY = {"birmingham": "BHM", "new street": "BHM", "manchester": "MAN", "piccadilly": "MAN", "euston": "EUS", "bristol": "BRI",
        "cardiff": "CDF", "edinburgh": "EDB", "paddington": "PAD", "kings cross": "KGX", "king's cross": "KGX", "waterloo": "WAT",
        "victoria": "VIC", "liverpool": "LIV", "st pancras": "STP", "wolverhampton": "WVH"}  # fmt: skip
LONDON_WHICH = (
    "London has several main stations. Which one: Euston, Kings Cross, Paddington, or another?"
)
# the way back on a return ticket
BACK = r"\b(back|home|homeward|return|returning)\b(?! (my |the )?money)"
GOOD_FOR = r"\bvalid|expire|run(s)? out|\buntil\b|\bhow long\b.*\b(good|got|have|last|use)|\b(which|what|any) (trains?|days?)\b.*\b(can|could|use|take|get|good)\b|\bwhen can i\b"
NUMBER = r"\b\d[a-z]\d\d\b"
CANT_SEE = "I can't see your booking, seat or payment. The company you bought the ticket from can: look for its email, or its app."


@dataclass
class Question:
    about: str | None
    origin: str | None = None
    dest: str | None = None
    place: str | None = None  # a station named without a direction
    clock: str | None = None  # HH:MM
    second: bool = False
    unsure: str | None = None
    half: bool = False  # "7:15", which could be morning or evening
    number: str | None = None  # a train number, like 1A17
    text: str = field(default="", repr=False)


def _names(stations: list[dict]) -> dict[str, str]:
    """Lower-case ways of saying a station, longest first."""
    out = {}
    for s in stations:
        name = re.sub(r"\s*\(.*\)", "", s["name"]).lower()
        out.setdefault(name, s["crs"])
        if name.startswith("london "):
            out.setdefault(name[7:], s["crs"])
    codes = {s["crs"] for s in stations}
    out.update({k: v for k, v in CITY.items() if v in codes})
    out.pop("london", None)
    return dict(sorted(out.items(), key=lambda x: -len(x[0])))


def _clock(text: str) -> str | None:
    m = re.search(r"\b([01]?\d|2[0-3])[:.]([0-5]\d)\s*(am|pm)?\b", text) or re.search(r"\b(1[0-2]|[1-9])()\s*(am|pm)\b", text)  # fmt: skip
    if not m:
        return None
    hour = int(m[1])
    if m[3] and hour <= 12:
        hour = hour % 12 + (12 if m[3] == "pm" else 0)
    return f"{hour:02d}:{m[2] or '00'}"


def read(text: str, stations: list[dict]) -> Question:
    raw = " ".join(text.replace("\u2019", "'").split())
    low = raw.lower()
    rest, found = low, []
    codes = {s["crs"] for s in stations}
    for m in re.finditer(r"\b[A-Z]{3}\b", raw):
        if m[0] in codes and raw != raw.upper():
            found.append((m.start(), m[0]))
            rest = rest[: m.start()] + "#" * 3 + rest[m.end() :]
    for name, crs in _names(stations).items():
        if name not in rest:  # most of 2,590 names stop here
            continue
        for m in re.finditer(rf"(?<![\w']){re.escape(name)}(?![\w'])", rest):
            way = re.search(WAY, low[: m.start()])
            if (name in WORDS or len(name) < 5) and not (way and raw[m.start()].isupper()):
                continue
            found.append((m.start(), crs))
            rest = rest[: m.start()] + "#" * len(name) + rest[m.end() :]
    q = Question(None, clock=_clock(low), text=low)
    q.half = bool(q.clock) and bool(
        re.search(r"(?<![\d:.])([1-9]|1[0-2])[:.][0-5]\d(?!\d|\s*(am|pm))", low)
    )
    m = re.search(NUMBER, low)
    q.number = m and m[0].upper()
    for at, crs in sorted(found):
        way = re.search(WAY, low[:at])
        way = way["way"] if way else None
        if way in ("from", "leaving", "leaves", "between") and not q.origin:
            q.origin = crs
        elif way in ("to", "towards", "for", "reach", "reaching", "into", "and") and not q.dest:
            q.dest = crs
        else:
            q.place = q.place or crs
    if re.search(r"\blondon\b", rest):
        q.unsure = LONDON_WHICH
    q.second = bool(
        re.search(r"second train|other train|next train|connecting train|my connection", low)
    )
    if re.search(ARRIVE_AT_END, low):
        q.about = "arrive"
    elif re.search(ENDS, low):
        q.about = "ends"
    else:
        q.about = next((k for k, rule in ABOUT if re.search(rule, low)), None)
    if q.about is None and (q.origin or q.dest):
        q.about = "next"
    return q


# ---------------------------------------------------------------- answers


def _hm(t) -> str:
    if t is None:
        return "?"
    return (
        datetime.fromisoformat(t) if isinstance(t, str) else datetime.fromtimestamp(t, LONDON)
    ).strftime("%H:%M")


def _late(call: dict, ev: str, api) -> str:
    m = api.stop_state(call, ev)["late_min"]
    return (
        ""
        if m is None
        else ", on time"
        if m == 0
        else f", {abs(m)} minute{'s' if abs(m) != 1 else ''} {'late' if m > 0 else 'early'}"
    )


def _name(call: dict) -> str:
    return call["name"] or call["tpl"]


def _ends(t: dict) -> tuple[dict, dict]:
    """Its first and last stops that have a proper name; a few places are only codes to us."""
    named = [c for c in t["calls"] if c["name"]]
    return (named[0], named[-1]) if len(named) > 1 else (t["calls"][0], t["calls"][-1])


def _title(api, t: dict) -> str:
    a, z = _ends(t)
    who = api.operator(t["toc"])
    kind = "service" if who.endswith(("Trains", "Railway")) else "train"
    return f"the {_hm(a['dep'] or a['arr'])} {who} {kind} from {_name(a)} to {_name(z)}"


class Asked:
    """What one question may look at: the page's train or journey, and the stations it named."""

    def __init__(self, api, q: Question, page: dict, now: int):
        self.api, self.q, self.now = api, q, now
        self.ident = page.get("mine")
        self.o, self.d = page.get("from"), page.get("to")
        named = q.origin and (q.dest or q.clock)
        if named or (q.about == "next" and (q.origin or q.dest)):
            self.ident = None
            self.o, self.d = q.origin or self.o, q.dest or (None if q.origin else self.d)
        self.many = []
        part = self.ident.upper().split("-") if self.ident else []
        self.trains = [t for t in (api.known_train(r, now) for r in part[:2]) if t]
        self.hub = part[2] if len(part) == 3 else None
        if q.clock and self.o and not self.trains:
            same = self._at(q.clock)
            if q.half:  # "7:15" is the one nearest to now
                hour = (int(q.clock[:2]) + 12) % 24
                later = f"{hour:02d}{q.clock[2:]}"
                gap = lambda t: abs(next(c["dep"] for c in t["calls"] if c["crs"] == self.o and c["dep"]) - now)  # noqa: E731,E501  # fmt: skip
                other = self._at(later)
                if other and (not same or min(map(gap, other)) < min(map(gap, same))):
                    same, q.clock = other, later
            self.trains = same if len(same) == 1 else []
            self.many = [x["calls"][-1] for x in same] if len(same) > 1 else []

    def _at(self, clock: str) -> list[dict]:
        day = datetime.fromtimestamp(self.now, LONDON).date()
        lo = int(datetime.fromisoformat(f"{day}T{clock}").replace(tzinfo=LONDON).timestamp())
        if not self.o:
            return []
        out = []
        for rid in self.api.board().candidates(self.o, "dep", lo, lo + 60, self.now):
            t = self.api.known_train(rid, self.now)
            if not t:
                continue
            i = next(
                (
                    k
                    for k, c in enumerate(t["calls"])
                    if c["crs"] == self.o and c["dep"] and lo <= c["dep"] < lo + 60
                ),
                None,
            )
            if i is not None and (
                not self.d or any(c["crs"] == self.d for c in t["calls"][i + 1 :])
            ):
                out.append(t)
        return out

    def train(self) -> dict | None:
        """The one meant: on a change, the first train until it gets to the change."""
        if not self.trains:
            return None
        if len(self.trains) == 1:
            return self.trains[0]
        a, z = self.trains
        there = next((c for c in a["calls"] if c["crs"] == self.hub and c["arr"]), None)
        return z if self.q.second or (there and there["arr_actual"]) else a


def _around(s: Asked, mid: int, half: int) -> list[tuple[dict, dict, dict]]:
    """Direct trains between the two places planned within `half` seconds of a time."""
    out = []
    for rid in s.api.board().candidates(s.o, "dep", mid - half, mid + half, s.now):
        t = s.api.known_train(rid, s.now)
        leg = t and s.api.leg_of(t, s.o, s.d, mid - half, mid + half, None)
        if leg:
            out.append((t, *leg))
    return out


def _nearest_time(s: Asked) -> list[tuple[dict, dict, dict]]:
    """The two trains nearest to a time that no train leaves at."""
    day = datetime.fromtimestamp(s.now, LONDON).date()
    at = int(datetime.fromisoformat(f"{day}T{s.q.clock}").replace(tzinfo=LONDON).timestamp())
    times = [at, at + 43200] if s.q.half else [at]
    if len(times) > 1:  # "7:15" is more likely the one still to come
        times = [t for t in times if t > s.now - 1800] or times
    rows = [(abs(x[1]["dep"] - m), x) for m in times[:1] for x in _around(s, m, 2400)]
    near = [x for _, x in sorted(rows, key=lambda r: r[0])[:2]]
    return sorted(near, key=lambda x: x[1]["dep"])


def _gets_in(api, ticket: dict, now: int) -> int | None:
    """When a ticket's journey should end, while it is still to end."""
    t = api.known_train(ticket["mine"].split("-")[-2 if "-" in ticket["mine"] else 0], now)
    c = t and next((c for c in t["calls"] if c["crs"] == ticket["to"] and c["arr"]), None)
    if not c or c["cancelled"] or c["arr_actual"] is not None:
        return None
    return api.best(c, "arr")


def _where(s: Asked, t: dict) -> str:
    api, done = s.api, None
    for c in t["calls"]:
        for ev, verb in (("arr", "arrived at"), ("dep", "left")):
            if c[f"{ev}_actual"] is not None:
                done = (c, ev, verb)
    title = _title(api, t)
    if all(c["cancelled"] for c in t["calls"]):
        return f"It isn't running: {title} is cancelled."
    if done is None:
        first = t["calls"][0]
        return f"{title[0].upper()}{title[1:]} hasn't left yet. It's expected to leave at {_hm(api.best(first, 'dep'))}{_late(first, 'dep', api)}."
    c, ev, verb = done
    after = next(
        (x for x in t["calls"][t["calls"].index(c) + 1 :] if x["arr"] and not x["cancelled"]), None
    )
    text = f"It {verb} {_name(c)} at {_hm(c[f'{ev}_actual'])}{_late(c, ev, api)}."
    if after is None:
        return f"{text} That was its last stop."
    return f"{text} Next stop: {_name(after)}, expected {_hm(api.best(after, 'arr'))}. I only know what it reports at stations, not where it is between them."


def _arrive(s: Asked, t: dict) -> str:
    want = s.q.dest or s.q.place or s.d
    if s.hub and re.search(r"first train|\bchange\b", s.q.text):
        want, t = s.q.dest or s.q.place or s.hub, s.trains[0]
    if len(s.trains) > 1 and want == s.d and s.d:
        me = s.api._mine(s.ident, s.o, s.d, s.now)
        end = s.trains[1]
        call = next((c for c in end["calls"] if c["crs"] == s.d and c["arr"]), None)
        if call and call["arr_actual"] is None and me["trip"]:
            v = s.api.trip_out(me["trip"], call["arr"])
            top = f"at {_hm(v['likely'])}" if v["likely"] else "on a later train than planned"
            by = (
                f" Allowing for a missed change, 9 times in 10 you'd be there by {_hm(v['range80'][1])}."
                if v["range80"][1]
                else " If you miss the change it could be much later."
            )
            return f"You'll most likely reach {_name(call)} {top}. The timetable says {_hm(call['arr'])}.{by}"
        t = end
    calls = [c for c in t["calls"] if c["arr"] is not None]
    call = (
        next((c for c in reversed(calls) if c["crs"] == want), None)
        if want
        else calls[-1]
        if calls
        else None
    )
    if call is None:
        return (
            f"{_title(s.api, t).capitalize()} doesn't stop at {s.api.board().station_name(want)}."
        )
    if call["cancelled"]:
        return f"It won't get to {_name(call)}: that stop is cancelled."
    if call["arr_actual"] is not None:
        return f"It got to {_name(call)} at {_hm(call['arr_actual'])}{_late(call, 'arr', s.api)}."
    v = s.api.arrival_view(t, call, s.now)
    return f"Most likely {_hm(v['likely'])} at {_name(call)}. At least 8 times in 10 it's between {_hm(v['range80'][0])} and {_hm(v['range80'][1])}. The timetable says {_hm(call['arr'])}."


def _option(x: dict) -> str:
    via = f", changing at {x['hub']['name']}" if x["hub"] else ""
    when = (x["trip"] or {}).get("likely") or x["arrival"]["expected"] or x["arrival"]["planned"]
    end = f"arriving about {_hm(when)}"
    if x["trip"] and not x["trip"].get("likely"):
        end = f"due {_hm(when)}, but only if you make a tight change"
    if x["departure"].get("timetable_only"):
        end += " by the timetable, with no live report yet"
    return f"the {_hm(x['departure']['planned'])} {' then '.join(x['operators'])} train{via}, {end}"


def _switch(s: Asked) -> tuple[str, dict | None]:
    api = s.api
    o, d = s.o, s.d
    mine = s.ident
    if s.trains and len(s.trains) == 1:
        t = s.trains[0]
        o, d, mine = o or t["calls"][0]["crs"], d or t["calls"][-1]["crs"], t["rid"]
    r = api.options(origin=o, dest=d, mine=mine)
    said = r["advice"]
    if said is None:
        if mine:
            return (
                "Your train has already left, so I can't compare it with others from where you started.",
                None,
            )
        if not r["others"]:
            return (
                f"I can't find a train from {r['from']['name']} to {r['to']['name']} in the next 2 hours.",
                None,
            )
        return f"The soonest to arrive is {_option(r['others'][0])}.", r["others"][0]
    pick = said["pick"]
    if said["say"] == "stay":
        return (
            "Stay with the one you have. I can't find another that would clearly get you there sooner.",
            None,
        )
    if said["say"] == "too_early":
        return (
            "It's too early to say. I can compare them once your chance of making the change is worked out.",
            None,
        )
    if pick is None:
        return (
            "Your train is cancelled, and I can't find another in the next 2 hours. Ask station staff.",
            None,
        )
    if said["say"] == "switch":
        return f"Yes: {_option(pick)}. {pick['ticket']['text']}", pick
    return f"Yours is cancelled. Next, take {_option(pick)}. {pick['ticket']['text']}", pick


def _link(x: dict, o: str, d: str) -> dict:
    if x["hub"]:
        a, z = x["rids"]
        return {
            "text": "See this journey",
            "href": f"#/change?inbound={a}&outbound={z}&hub={x['hub']['crs']}&from={o}&to={d}",
        }
    return {"text": "See this train", "href": f"#/train/{x['rids'][0]}?from={o}&to={d}"}


NEEDS_TRAIN = "Which train? Tell me the stations and time, like \u201cthe 09:20 from Birmingham New Street to London Euston\u201d."
NO_IDEA = "I can't answer that one. I can tell you where a train is, when it will arrive, whether you'll make a change, what else you could catch, and how to claim for a delay."


def _span(t: dict) -> tuple[int, int]:
    """When a train sets off and finishes, by the timetable."""
    a, z = t["calls"][0], t["calls"][-1]
    return a["dep"] or a["arr"], z["arr"] or z["dep"]


def _numbered(api, number: str, now: int) -> list[dict]:
    """The trains with a number, those running now first and then the nearest in time."""
    today = datetime.fromtimestamp(now, LONDON).date()
    days = [f"{today - timedelta(days=k):%Y%m%d}" for k in (0, 1)]
    found = [api.known_train(r, now) for r in api.board().numbered(number, days, now)]
    found = [t for t in found if t and t["headcode"] == number and sum(bool(c["crs"]) for c in t["calls"]) > 1]  # fmt: skip
    # yesterday's only count while they are still out
    found = [t for t in found if t["rid"][:8] == days[0] or _span(t)[1] > now - 3600]
    away = lambda t: max(_span(t)[0] - now, now - _span(t)[1], 0)  # noqa: E731
    return sorted(found, key=lambda t: (away(t), _span(t)[0], t["rid"]))


def _numbered_name(t: dict) -> str:
    a, z = _ends(t)
    return f"{t['headcode']}, {_hm(a['dep'] or a['arr'])} from {_name(a)} to {_name(z)}"


def _which(api, q: Question, page: dict, tickets: list[dict], now: int) -> list[dict]:
    """The train a number means: one picked from a list, on a ticket, or between the places named."""
    found = _numbered(api, q.number, now)
    said = [t for t in found if _numbered_name(t).lower() == q.text]
    mine = {r for x in (*tickets, page) for r in (x.get("mine") or "").upper().split("-")}
    if said or len(found) < 2:
        return said or found
    for o, d in ((q.origin, q.dest or q.place), (page.get("from"), page.get("to"))):
        if not (o or d):
            continue
        fits = []
        for t in found:
            at = [c["crs"] for c in t["calls"]]
            i = at.index(o) if o in at else None
            if (not o or i is not None) and (not d or d in at[(i or 0) :]):
                fits.append(t)
        if q.clock and fits:
            fits = [t for t in fits if any(c["dep"] and _hm(c["dep"]) == q.clock for c in t["calls"])] or fits  # fmt: skip
        if len(fits) == 1 or (fits and (q.origin or q.dest or q.place)):
            return fits
    return [t for t in found if t["rid"] in mine][:1] or found


def _day(d: date) -> str:
    return f"{d:%A} {d.day} {d:%B}"


def _way_back(q: Question, page: dict, tickets: list[dict], today: date) -> dict | None:
    """The return ticket with no train chosen yet that a question is about, if it is about one."""
    opens = [t for t in tickets if not t["mine"]]
    trains = [t for t in tickets if t["mine"]]
    if not opens or q.number or (q.about == "claim" and not q.clock):
        return None
    ref = _by_ref(q, tickets)
    if ref:
        opens = [t for t in opens if t["ref"] == ref]
        if not opens or (any(t["ref"] == ref for t in trains) and not re.search(BACK, q.text)):
            return None
        return opens[0]
    named = {x for x in (q.origin, q.dest, q.place) if x}
    fits = [t for t in opens if named <= {t["from"], t["to"]} and q.origin in (None, t["from"])]
    fits.sort(key=lambda t: (not t["opens"] <= today <= t["until"], t["until"]))
    if not fits:
        return None
    if re.search(BACK, q.text) and not any(t["part"] == "back" for t in trains):
        return fits[0]
    on_page = page.get("mine") or any(t["dep"] == q.clock for t in trains)
    if q.clock and not q.origin and not on_page:
        return fits[0]
    here = page.get("from") == fits[0]["from"] and page.get("to") == fits[0]["to"]
    asks = q.about in ("where", "arrive", "why", "platform", "cancelled", "switch", "next") or re.search(GOOD_FOR, q.text)  # fmt: skip
    return fits[0] if asks and not page.get("mine") and (not trains or here) else None


def _by_ref(q: Question, tickets: list[dict]) -> str | None:
    words = set(re.findall(r"[a-z0-9]{6}", q.text))
    return next((t["ref"] for t in tickets if t.get("ref") and t["ref"].lower() in words), None)


def _ticket_name(api, t: dict) -> str:
    if not t["mine"]:
        ends = f"from {api.board().station_name(t['from'])} to {api.board().station_name(t['to'])}"
        if t["opens"] == t["until"]:
            return f"the way back {ends} on {_day(t['until'])}"
        return f"the open return {ends}, good until {_day(t['until'])}"
    return f"the {t['dep']} from {api.board().station_name(t['from'])} to {api.board().station_name(t['to'])}"


def _claim(s: Asked, o: str, d: str, mine: str, ticket: dict | None) -> tuple[str, list[dict]]:
    c = s.api.claim(mine=mine, origin=o, dest=d)
    end = s.api._mine(mine, o, d, s.now)["finish"]
    late = None if end["arr_est"] is None else round((end["arr_est"] - end["arr"]) / 60)
    return T.said(c, ticket, late)


def _way_asked(s: Asked) -> str | None:
    """A third station that they want to go through, or keep away from."""
    q = s.q
    if not q.place or not (s.o and s.d) or q.place in (s.o, s.d):
        return None
    if re.search(
        r"\bavoid|without (going|passing|changing)|\bnot (going )?(via|through)\b", q.text
    ):
        return f"avoid-{q.place}"
    return f"via-{q.place}" if re.search(r"\b(via|through)\b", q.text) else None


def _by_way(s: Asked, way: str) -> tuple[str, dict]:
    """Today's journeys that go that way, by the live times."""
    api = s.api
    name = api.board().station_name
    said = f"{name(s.o)} to {name(s.d)} {'via' if way[0] == 'v' else 'avoiding'} {name(way[-3:])}"
    link = {"text": "See them", "href": f"#/search?from={s.o}&to={s.d}&way={way}"}
    rows = Y.more_ways(api, s.o, s.d, s.now, s.now + 4 * 3600, s.now, way)
    if not rows:
        return f"I can't find a way from {said} in the next 4 hours.", {**link, "text": "See every route", "href": f"#/search?from={s.o}&to={s.d}"}  # fmt: skip
    one = lambda j: f"{_hm(j['departure'])}, arriving {_hm(j['arrival'])} ({j['change'] or 'direct'})"  # noqa: E731,E501  # fmt: skip
    return f"{said}: {'; '.join(one(j) for j in rows[:3])}.", link


def _ahead(api, s: Asked, on: date) -> tuple[str, dict | None]:
    """Trains on a day to come: the first, the last, or the next few from the time asked."""
    q = s.q
    day = f"{on:%A} {on.day} {on:%B}"
    if q.origin and not q.dest and q.place not in (None, s.o):
        s.d = q.place  # "in London Euston by 11"
    if not (s.o and s.d):
        return f"Tell me both stations and I'll look at {day}.", None
    days = api.ahead_days(s.now)
    if not days or not days["first"] <= str(on) <= days["last"]:
        return f"I don't have the trains for {day}.", None
    by = q.clock if q.clock and re.search(r"\b(by|before)\s+(about |around )?\d", q.text) else None
    way = _way_asked(s)
    r = api.ahead(origin=s.o, dest=s.d, on=on, at=q.clock or "00:00", by=by, way=way)
    link = {"text": "See that day", "href": f"#/ahead?from={s.o}&to={s.d}&on={on}" + (f"&way={way}" if way else "")}  # fmt: skip
    names = f"{r['from']['name']} to {r['to']['name']}"
    if way:
        names += f" {'via' if way[0] == 'v' else 'avoiding'} {api.board().station_name(way[-3:])}"
    if r["first"] is None:
        said = f"I can't find a way from {names} on {day}, direct or with up to two changes."
        if r["next_day"]:
            then = date.fromisoformat(r["next_day"])
            said += f" The next day I can find one is {then:%A} {then.day} {then:%B}."
            link = {"text": "See that day", "href": f"#/ahead?from={s.o}&to={s.d}&on={then}"}
        return said, link

    def one(j: dict) -> str:
        bus = " by bus" if all(x["bus"] for x in j["legs"]) else ", part of it by bus" if any(x["bus"] for x in j["legs"]) else ""  # fmt: skip
        via = f" ({j['change']})" if j["change"] else ""
        return f"{_hm(j['departure'])}, arriving {_hm(j['arrival'])}{via}{bus}"

    note = f" That's the timetable from {_date(r['made'])}, so check again nearer the time."
    if by:
        link["href"] += f"&by={by}"
        if not r["journeys"]:
            return f"I can't find a way from {names} that gets there by {by} on {day}.{note}", link
        j = r["journeys"][0]
        t = j["in_time"]
        past = f" That train was in time for {by} on {t['made']} of the last {t['days']} {t['day_kind']}s." if t else ""  # fmt: skip
        return f"To get from {names} by {by} on {day}, the latest one leaves at {one(j)}.{past}{note}", link  # fmt: skip
    if re.search(r"\blast\b", q.text):
        every = api.plan_ahead(s.o, s.d, on, 0, 28 * 60, way)
        return f"The last one from {names} on {day} leaves at {one(every[-1])}.{note}", link
    if re.search(r"\bfirst\b", q.text) or not r["journeys"]:
        every = api.plan_ahead(s.o, s.d, on, 0, 28 * 60, way)
        return f"The first one from {names} on {day} leaves at {one(every[0])}.{note}", link
    if not q.clock:
        r = api.ahead(origin=s.o, dest=s.d, on=on, at="06:00", by=None, way=way)
        span = f"From {_hm(r['first'])} to {_hm(r['last'])}. "
        few = r["journeys"][:2]
        return f"Yes, trains run from {names} on {day}. {span}For example: {'; '.join(one(j) for j in few)}.{note}", link  # fmt: skip
    return f"{names} on {day}: {'; '.join(one(j) for j in r['journeys'][:3])}.{note}", link


def _last(s: Asked) -> tuple[str, dict]:
    """The last way there today. Never named from an incomplete list: it could strand somebody."""
    fresh = s.api.freshness(s.now)
    if fresh["partial"] and not fresh["filled"]:
        return (
            "I can't say which train is last today, because our list of today's trains is incomplete. Ask station staff, or look at National Rail.",
            {"text": "National Rail", "href": "https://www.nationalrail.co.uk/"},
        )
    see = {"text": "See the last trains", "href": f"#/last?from={s.o}&to={s.d}"}
    r = s.api.last_trains(s.o, s.d)
    names = f"{r['from']['name']} to {r['to']['name']}"
    if not r["last"]:
        return f"I can't find a later way from {names} today, direct or with one change. Ask station staff.", see  # fmt: skip
    end, *before = r["last"]
    said = f"The last way from {names} today is {_option(end)}."
    if before:
        said += f" Aim for the {_hm(before[0]['departure']['planned'])} if you can, so there's still one after it."
    return said, see


def _date(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d.day} {d:%B}"


def reply(api, text: str, page: dict, tickets: list[dict] = (), again: str | None = None, after: int | None = None) -> dict:  # fmt: skip
    now = api.clock().now()
    q = read(text, api.all_stations())
    named = {x for x in (q.origin, q.dest, q.place) if x}
    if again in dict(ABOUT) and (q.about is None or (q.about == "next" and named)):
        q.about = again  # the answer to "which ticket?"
    ticket, many, numbered, told = None, [], None, ""
    held, today = tickets, datetime.fromtimestamp(now, LONDON).date()
    way_back = _way_back(q, page, held, today)
    tickets = [t for t in held if t["mine"]]
    ref = _by_ref(q, tickets)
    if ref:
        tickets = [t for t in tickets if t["ref"] == ref]
        q.about = "where" if q.about in (None, "booking", "next") else q.about
    if re.search(BACK, q.text) and q.about != "claim" or ref:
        side = [t for t in tickets if (t["part"] == "back") == bool(re.search(BACK, q.text))]
        tickets = side or tickets
    if q.number:
        q.about = "where" if q.about in (None, "next", "booking") else q.about
        same = _which(api, q, page, tickets, now)
        numbered = same[0] if len(same) == 1 else None
    if numbered:
        rid = numbered["rid"]
        ticket = next((t for t in tickets if rid in t["mine"].upper().split("-")), None)
        ends = {"from": q.origin, "to": q.dest} if q.origin else {}
        if ticket and (ticket["mine"].upper() == rid or q.about in ("claim", "change", "switch", "ticket")):  # fmt: skip
            page = {k: ticket[k] for k in ("mine", "from", "to")}
        else:
            ticket, page = None, {"mine": rid, **ends}
        if q.origin:
            q.origin = q.dest = None
        q.clock = None
    elif q.number:
        page = {}
        q.clock = None
    elif way_back:
        page = {"mine": None, "from": way_back["from"], "to": way_back["to"]}
        q.origin = q.dest = q.place = None
        if q.about in (None, "booking", "ticket", "stops", "ends") or not q.clock:
            q.about = "next" if not q.clock else "where"
    elif tickets and q.about not in (None, "next", "booking"):
        fits = T.pick(tickets, page.get("mine"), named, q.clock)
        if len(fits) > 1 and q.about != "claim" and not named and not q.clock:
            now_on = [t for t in fits if t["current"]]  # the one they're using is the one they mean
            if len(now_on) == 1:
                fits, told = now_on, f"For {_ticket_name(api, now_on[0])}: "
        ticket, many = (fits[0], []) if len(fits) == 1 else (None, fits)
        if ticket:
            page = {k: ticket[k] for k in ("mine", "from", "to")}
            q.origin = q.dest = q.clock = None  # they named the ticket, and it says the rest
    s = Asked(api, q, page, now)
    out = {
        "about": q.about,
        "answer": None,
        "links": [],
        "page": {},
        "after": None,  # when the last train spoken of leaves
        "freshness": api.freshness(now),
    }

    def done(answer: str, *links: dict) -> dict:
        if numbered and q.about != "ends":
            title = _title(api, numbered)
            for again_said in (title, title[0].upper() + title[1:]):  # say which train only once
                answer = answer.replace(again_said, "it" if again_said == title else "It")
            answer = f"{q.number} is {title}. {answer}"
            links = links or ({"text": "See this train", "href": f"#/train/{numbered['rid']}"},)
        answer = told + answer
        page = {
            "mine": s.ident or (s.trains[0]["rid"] if len(s.trains) == 1 else None),
            "from": s.o,
            "to": s.d,
        }
        out.update(answer=answer, links=[x for x in links if x], page=page)
        return out

    if way_back:
        name = _ticket_name(api, way_back)
        see = {"text": "Choose your train back", "href": "#/tickets"}
        if today > way_back["until"]:
            return done(f"You can't use {name} any more.", {"text": "See your tickets", "href": "#/tickets"})  # fmt: skip
        if re.search(GOOD_FOR, q.text) and not q.clock and not day_asked(q.text, today):
            days = f"on {_day(way_back['until'])}" if way_back["opens"] == way_back["until"] else f"from {_day(way_back['opens'])} to {_day(way_back['until'])}"  # fmt: skip
            return done(f"You have {name}. You can take a train back {days}. An Off-Peak ticket is only good outside the busy times.", see)  # fmt: skip
        on = day_asked(q.text, today)
        if on and not way_back["opens"] <= on <= way_back["until"]:
            return done(f"That day is outside your ticket: it's {name}.", see)
        if on is None and today < way_back["opens"]:
            on = way_back["opens"]
            told = f"Your ticket back starts on {_day(on)}. "
        if on:
            said, link = _ahead(api, s, on)
            return done(said, link)
        out_ = next((t for t in held if t["mine"] and t["ref"] and t["ref"] == way_back["ref"]), None)  # fmt: skip
        there = out_ and not q.clock and _gets_in(api, out_, now)
        if there:  # no use telling them of trains that leave before they get there
            rows = [x for x in _around(s, there + 1800, 1800) if not x[1]["cancelled"]][:3]
            if rows:
                list_ = "; ".join(f"{_hm(api.best(a, 'dep'))} (arriving {_hm(api.best(z, 'arr'))})" for _, a, z in rows)  # fmt: skip
                return done(f"You should get to {api.board().station_name(s.o)} at about {_hm(there)}. Trains back after that: {list_}.", see)  # fmt: skip
        if len(s.trains) == 1:  # they named the train they'll take
            c = next(x for x in s.trains[0]["calls"] if x["crs"] == s.o and x["dep"])
            ticket = {**way_back, "mine": s.trains[0]["rid"], "dep": _hm(c["dep"])}
    if q.number and not (q.origin and q.dest) and day_asked(q.text, datetime.fromtimestamp(now, LONDON).date()):  # fmt: skip
        numbered = None
        return done("I can only look up a train number on the day it runs. For another day, tell me where you're going from and to.")  # fmt: skip
    if q.number and not numbered:
        if not same:
            return done(f"I can't find a train numbered {q.number} today. Check the number, or tell me the time it leaves and where from.")  # fmt: skip
        out.update(again=q.about, choices=[_numbered_name(t) for t in same[:6]])
        return done(f"{len(same)} trains have the number {q.number} today, in different places or at different times. Which one is yours?")  # fmt: skip
    if re.search(FULL, q.text) and s.trains and (x := Y.coaches(api, s.trains[0]["rid"], now)):
        said = f"It was {x['full']}% full" + (f" leaving {x['at']}" if x["at"] else "") + f", at {_hm(x['said'])}."  # fmt: skip
        if x["quietest"]:
            said += f" Coach {x['quietest']} had the most room."
        return done(said, {"text": "See every coach", "href": f"#/train/{s.trains[0]['rid']}"})
    at = q.place or q.origin or q.dest or (s.o if not q.dest else None)
    if re.search(LIFTS, q.text) and at:
        name, got = api.board().station_name(at), [n["text"] for n in Y.notes(api, now) if n["kind"] == "lift" and at in n["stations"]]  # fmt: skip
        see = {"text": f"{name} now", "href": f"#/board?station={at}&kind=dep"}
        if got:
            return done(" ".join(got[:2]), see)
        return done(f"I haven't been told of a lift fault at {name}, but I may not have every message. If you need the lift, check with the station first.", {"text": "National Rail", "href": "https://www.nationalrail.co.uk/stations/"})  # fmt: skip
    if re.search(TROUBLE, q.text):
        ends = [x for x in (s.o, s.d) if x] or [x for x in (at,) if x]
        got = Y.notes(api, now)
        if len(ends) == 2:
            got = Y.notes_for(api, now, ends, tuple(ends))
        elif ends:
            got = [n for n in got if ends[0] in n["stations"]]
        else:
            got = [n for n in got if n["kind"] == "line"]
        names = " and ".join(api.board().station_name(x) for x in ends)
        see = {"text": "Across the country now", "href": "#/network"}
        if len(ends) == 2:  # what the trains themselves say comes first
            see = {"text": "See the trains", "href": f"#/search?from={ends[0]}&to={ends[1]}"}
            rows = api.find_trains(*ends, None, 120, now, 30)
            off = sum(bool(a["cancelled"] or z["cancelled"]) for _, a, z in rows)
            if off:
                said = f"{off} of the {len(rows)} direct trains in the next 2 hours {'is' if off == 1 else 'are'} cancelled."
                return done(" ".join([said, *(n["text"] for n in got[:2])]), see)
        if not got:
            return done(f"I haven't been told of any problems{f' for {names}' if names else ''} right now. Your own train can still be late, so check it before you go.", see)  # fmt: skip
        more = f" There {'is' if len(got) == 3 else 'are'} {len(got) - 2} more." if len(got) > 2 else ""  # fmt: skip
        return done(" ".join(n["text"] for n in got[:2]) + more, see)
    # what they are entitled to, or who can help. Money for a delay has its own, exact answer
    if (w := W.about(q.text)) and not (q.about == "claim" and w["id"] not in ("complaint", "giveup")):  # fmt: skip
        by = " ".join(x for x in (w["phone"] and f"Call {w['phone']}.", w["sms"] and f"Text {w['sms']}.", w["note"]) if x)  # fmt: skip
        more = {"text": "Get me home", "href": "#/home"} if w["id"] == "stranded" else {"text": "Your rights and who can help", "href": f"#/help?about={w['id']}"}  # fmt: skip
        if w["id"] == "assist" and at and re.search(r"step.?free|\blifts?\b|\bramp|access", q.text):  # fmt: skip
            name = api.board().station_name(at)
            slug = re.sub(r"[^a-z0-9]+", "-", re.sub(r"\s*\(.*\)|'", "", name.lower())).strip("-")
            see = {"text": f"{name} on National Rail", "href": f"https://www.nationalrail.co.uk/stations/{slug}/"}  # fmt: skip
            return done(f"I don't have details of the way to each platform at {name}, but National Rail does. {w['text']} {by}", see, more)  # fmt: skip
        return done(" ".join(x for x in (w["text"], by) if x), more, {"text": f"Where this is from{f' ({w["rule"]})' if w['rule'] else ''}", "href": w["url"]})  # fmt: skip
    missing = next((said for rule, said in NOT_HERE if re.search(rule, q.text)), None)
    if missing and q.about in (None, "booking", "where", "arrive", "next"):
        at = q.place or q.origin or q.dest
        name = at and api.board().station_name(at)
        slug = name and re.sub(r"[^a-z0-9]+", "-", re.sub(r"\s*\(.*\)|'", "", name.lower())).strip(
            "-"
        )
        where = "https://www.nationalrail.co.uk/" + (f"stations/{slug}/" if slug and "station" in missing else "stations/" if "station" in missing else "journey-planner/")  # fmt: skip
        return done(f"{missing} National Rail may.", {"text": "National Rail", "href": where})
    on = day_asked(q.text, datetime.fromtimestamp(now, LONDON).date())
    if on and q.about not in ("claim", "ticket", "booking"):
        if q.unsure and not (q.origin and q.dest):
            return done(q.unsure)
        said, link = _ahead(api, s, on)
        return done(said, link)
    if way := _way_asked(s):
        return done(*_by_way(s, way))
    if re.search(NEARBY, q.text):
        return done("On the Plan page, tap the target in the From box and I'll list the stations near you.", {"text": "Plan a journey", "href": "#/"})  # fmt: skip
    if re.search(OFF_TOPIC, q.text) and not s.trains and not (q.origin or q.dest):
        return done(NO_IDEA)
    if re.search(LATER, q.text) and s.o and s.d and (after or s.trains):
        if s.trains:
            mine = next((c for c in s.trains[0]["calls"] if c["crs"] == s.o and c["dep"]), None)
            after = api.best(mine, "dep") if mine else after
        after = min(max(after or now, now), now + 86400)
        see = {"text": "See all of them", "href": f"#/search?from={s.o}&to={s.d}"}
        rows = api.find_trains(s.o, s.d, None, (after - now) // 60 + 180, now, 60)
        x = next((x for x in rows if api.best(x[1], "dep") > after), None)
        if x is None:
            return done("I can't find another direct train in the 3 hours after that.", see)
        t2, a2, z2 = x
        leaves = api.best(a2, "dep")
        if a2["cancelled"] or z2["cancelled"]:
            said = f"After that is the {_hm(leaves)}, but it's cancelled. Ask again for the one after it."
        else:
            plat = f", platform {a2['dep_plat']}" if a2["dep_plat"] else ""
            said = f"After that is the {_hm(leaves)}{plat}, arriving {_hm(api.best(z2, 'arr'))}."
        s.ident, s.trains = None, []
        done(said, {"text": "See this train", "href": f"#/train/{t2['rid']}?from={s.o}&to={s.d}"})
        return {**out, "after": leaves}
    if re.search(LAST, q.text) and q.about in (None, "next", "arrive") and s.o and s.d:
        return done(*_last(s))
    if re.search(MISSED, q.text):
        if not (s.o and s.d):
            return done("Tell me where you're going from and to, and I'll find the next train.")
        found = [x for x in api.find_trains(s.o, s.d, None, 120, now, 4) if not x[1]["cancelled"] and x[0]["rid"] != (s.ident or "")[:15]]  # fmt: skip
        see = {"text": "See all of them", "href": f"#/search?from={s.o}&to={s.d}"}
        if not found:
            return done("I can't find another direct train in the next 2 hours. Look at journeys with a change.", see)  # fmt: skip
        t2, a2, z2 = found[0]
        plat = f", platform {a2['dep_plat']}" if a2["dep_plat"] else ""
        out["after"] = api.best(a2, "dep")
        return done(
            f"The next one leaves at {_hm(api.best(a2, 'dep'))}{plat} and gets in about {_hm(api.best(z2, 'arr'))}. Some tickets only work on the train you booked, so show yours to staff before you get on. If another late or cancelled train made you miss it, tell them that.",
            see,
        )
    if q.about is None:
        return done(NO_IDEA)
    if q.about == "booking":
        if not held:
            return done(CANT_SEE)
        n = len(held)
        return done(
            f"You have {n} ticket{'s' if n > 1 else ''}: {'; '.join(_ticket_name(api, t) for t in held)}. Tickets here aren't valid for travel. I can't see tickets you bought anywhere else.",
            {"text": "See your tickets", "href": "#/tickets"},
        )
    if len(many) > 1:
        out.update(again=q.about, choices=[f"{_ticket_name(api, t)[4:]}" for t in many])
        return done("Which ticket do you mean?")
    if q.unsure and not (q.origin and q.dest) and not s.trains:
        return done(q.unsure)
    t = s.train()
    if s.many:
        ends = " or ".join(sorted({_name(c) for c in s.many}))
        return done(
            f"More than one train leaves at {q.clock}. Which do you mean, the one to {ends}?"
        )
    if q.clock and s.o and not t:
        near = _nearest_time(s) if s.d else []
        if near:
            say = " and ".join(f"the {_hm(a['dep'])}, arriving {_hm(api.best(z, 'arr'))}" for _, a, z in near)  # fmt: skip
            return done(f"There's no {q.clock.lstrip('0') + ', morning or evening,' if q.half else q.clock} from {api.board().station_name(s.o)} to {api.board().station_name(s.d)} today. The nearest: {say}. Tell me which one you mean.")  # fmt: skip
        return done(
            f"I can't find a {q.clock} from {api.board().station_name(s.o)} today. Check the time, or ask for the next trains."
        )
    if q.about == "ticket":
        rule = J.acceptance()
        gone = t and any(c["cancelled"] for x in s.trains for c in x["calls"])
        text = (f"If your train is cancelled, you can use your ticket on any company in the National Rail scheme, up to {rule['hours']} hours before or after your train was due to leave. "
                "You must have bought it before then. The rule doesn't set any minimum notice, so a last-minute cancellation counts too.")  # fmt: skip
        if t and not gone:
            text += " Yours isn't cancelled, and the scheme doesn't cover delays, so check with staff before you take a different company's train."
        return done(text, {"text": "National Rail's rule", "href": rule["source_url"]})
    if q.about == "next" or (
        q.about in ("switch", "cancelled", "platform", "arrive", "where")
        and not s.trains
        and s.o
        and s.d
    ):
        if not s.o:
            return done("From which station?")
        if s.d and re.search(r"\blast (train|one|service)", q.text):
            end = (
                api.uk_time(f"{datetime.fromtimestamp(now - 4 * 3600, LONDON).date()}T04:00")
                + 86400
            )
            rows = api.board().timetable(s.o, s.d, now, end, now)
            if rows:
                x = max(rows, key=lambda r: r["dep"])
                return done(f"The last direct train today is the {_hm(x['dep'])}, due in at {_hm(x['arr'])}. The page also shows ways with a change.", {"text": "Last trains", "href": f"#/last?from={s.o}&to={s.d}"})  # fmt: skip
        found = api.find_trains(s.o, s.d, None, 120, now, 3)
        names = api.board().station_name(s.o), s.d and api.board().station_name(s.d)
        buses = api.buses_out(s.o, s.d, now, now + 7200, now)
        if not found and buses:
            when = ", ".join(f"{_hm(x['departure'])} to {x['to']}" for x in buses[:3])
            return done(
                f"No direct trains in the next 2 hours, but buses are replacing them from {names[0]}: {when}. Buses send no live times, so leave extra time.",
                s.d and {"text": "See all of them", "href": f"#/search?from={s.o}&to={s.d}"},
            )
        if not found:
            if s.d:
                said, pick = _switch(s)
                days = api.ahead_days(now)
                if pick is None and days:
                    said += " Ask me about another day, like “tomorrow”."
                return done(said, pick and _link(pick, s.o, s.d))
            return done(f"I can't find a train from {names[0]} in the next 2 hours.")
        bits = []
        out["after"] = api.best(found[-1][1], "dep")
        for x, a, z in found:
            how = (
                "cancelled"
                if a["cancelled"] or z["cancelled"]
                else f"arriving {_hm(api.best(z, 'arr'))}"
                + (f", platform {a['dep_plat']}" if a["dep_plat"] else "")
            )
            bits.append(f"{_hm(api.best(a, 'dep'))} to {_name(x['calls'][-1])} ({how})")
        return done(f"Next from {names[0]}{' to ' + names[1] if s.d else ''}: {'; '.join(bits)}."
                    + (" Buses are replacing some trains here too." if buses else ""),
                    s.d and {"text": "See all of them", "href": f"#/search?from={s.o}&to={s.d}"})  # fmt: skip
    if q.about == "claim":
        if not t:
            return done(
                "You may be owed money if you arrived late. Claim from the company whose train made you late. Open your train here and I'll work out the delay for you."
            )
        o, d = s.o or t["calls"][0]["crs"], s.d or s.trains[-1]["calls"][-1]["crs"]
        said, links = _claim(s, o, d, s.ident or t["rid"], ticket)
        return done(said, *links)
    if q.about == "switch" and s.o and s.d or (q.about == "switch" and t):
        said, pick = _switch(s)
        return done(said, pick and s.o and s.d and _link(pick, s.o, s.d))
    if not t:
        return done(NEEDS_TRAIN)
    if q.about == "why":
        said = G.why(t)
        if said and said["text"] is None:
            return done(
                f"The train company gave a reason, but we don't have the wording for it. {_where(s, t)}"
            )
        if said:
            return done(
                f"The train company says it's {said['for']} because of {said['text']}. {_where(s, t)}"
            )
        return done(f"The train company hasn't given a reason. {_where(s, t)}")
    if q.about == "change":
        if len(s.trains) < 2:
            return done(
                "I need to know both trains. Search for your journey and open the one with your change."
            )
        a, z = s.trains
        c = api.change(inbound=a["rid"], outbound=z["rid"], hub=s.hub, origin=s.o, dest=s.d)
        p = c["chance_of_making_it"]
        if p is None:
            return done(c["why_none"] or "I can't work out that change.")
        name = c["hub"]["name"]
        n = f"{p:.0%}" if 0.01 <= p <= 0.99 else "more than 99%" if p > 0.99 else "less than 1%"
        then = c["if_missed"][0] if c["if_missed"] else None
        return done(f"Your chance of making the change at {name} is {n}. You'd have {c['expected_gap_min']} minutes, and the timetable allows {c['minutes_needed']:g}."
                    + (f" If you miss it, the next train leaves at {_hm(then['departure']['expected'] or then['departure']['planned'])}." if then else ""))  # fmt: skip
    if q.about == "cancelled":
        lost = [c for c in t["calls"] if c["cancelled"]]
        if not lost:
            return done(f"No, it's not cancelled. {_where(s, t)}")
        if len(lost) < len(t["calls"]):
            return done(
                f"It's running, but not to every stop. Cancelled at: {', '.join(_name(c) for c in lost)}."
            )
        said, pick = _switch(s)
        return done(said, pick and s.o and s.d and _link(pick, s.o, s.d))
    if q.about == "platform":
        want = q.origin or q.dest or q.place or (s.hub if s.hub else s.o)
        c = (
            next((c for c in t["calls"] if c["crs"] == want), None)
            if want
            else next((c for c in t["calls"] if not c["dep_actual"]), None)
        )
        if c is None:
            return done("It doesn't stop there.")
        plat = c["dep_plat"] or c["arr_plat"]
        if not plat and (u := c.get("usual")):
            return done(f"It hasn't been given yet. It's usually platform {u['platform']} at {_name(c)}: it was on {u['used']} of the last {u['days']} days I have. Check the boards before you go to it.")  # fmt: skip
        return done(
            f"Platform {plat} at {_name(c)}, as far as I know now. Check the boards, because it can change."
            if plat
            else f"No platform has been given for {_name(c)} yet."
        )
    if q.about == "ends":
        end = t["calls"][-1]
        return done(
            f"It goes to {_name(end)}. {_arrive(Asked(api, Question('arrive'), {'mine': t['rid']}, now), t)}"
        )
    if q.about == "stops":
        left = [
            c
            for c in t["calls"]
            if not c["cancelled"] and c["dep_actual"] is None and c["arr_actual"] is None
        ]
        if q.place or q.dest:
            hit = next((c for c in t["calls"] if c["crs"] == (q.place or q.dest)), None)
            return done(
                f"Yes, it stops at {_name(hit)}, expected {_hm(api.best(hit, 'arr' if hit['arr'] else 'dep'))}."
                if hit and not hit["cancelled"]
                else "No, it doesn't stop there."
            )
        return done(
            "Still to come: "
            + ", ".join(
                f"{_name(c)} {_hm(api.best(c, 'arr' if c['arr'] else 'dep'))}" for c in left
            )
            + "."
            if left
            else "It has finished its journey."
        )
    text = _arrive(s, t) if q.about == "arrive" else _where(s, t)
    if ticket:
        c = api.claim(mine=ticket["mine"], origin=ticket["from"], dest=ticket["to"])
        if c["rule"]["share"]:  # they may not know that they can ask
            text += " That's late enough to claim for. Ask me about a refund and I'll work it out."
    return done(text)


def answer(api, text: str, page: dict, tickets: list[dict] = (), again: str | None = None, after: int | None = None) -> dict:  # fmt: skip
    try:
        return reply(api, text, page, tickets, again, after)
    except HTTPException as e:  # a refusal from the train data is an answer too
        return {
            "about": None,
            "answer": str(e.detail),
            "links": [],
            "page": page,
            "freshness": api.freshness(api.clock().now()),
        }
