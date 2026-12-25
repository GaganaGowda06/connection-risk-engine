# ruff: noqa: E501
"""Answers typed questions from the same facts the pages show.

`read` turns a question into what is asked, which stations and which time, by fixed rules. `reply`
looks the answer up. It never writes a sentence that is not filled from the train data or from a
rule somebody has read, and when it can't tell what is meant or doesn't know, it says so.
"""

import re
from dataclasses import dataclass, field
from datetime import datetime

from fastapi import HTTPException

from rail_risk.passenger import journeys as J
from rail_risk.passenger import pages as G
from rail_risk.passenger.clock import LONDON

# the first that matches is what the question is about
ABOUT = [
    ("claim", r"refund|compensat|delay ?repay|money back|claim|reimburse"),
    ("ticket", r"\b(use|valid|accept\w*|allowed|travel|take|get on|board|good|work)\b.*\bticket|\bticket\b.*\b(use|valid|accept\w*|allowed|good|work|another|other|different|next)\b|(allowed|can i|could i|am i able).*\b(take|board|get on|catch|use|travel)\b.*\b(another|other|different|next|avanti|lnr|northwestern|crosscountry|company|operator)\b"),
    ("booking", r"\bbook(ing|ings|ed)?\b|reserv|\bseats?\b|e-?ticket|railcard|\bfares?\b|\bprices?\b|\bcost\b|how much|\bpay(ment)?\b|\bbuy\b|collect|\btickets?\b|receipt"),
    ("why", r"\bwhy\b|reason|what('s| is) (wrong|happening|going on)|what happened"),
    ("switch", r"switch|quicker|faster|sooner|should i (stay|wait|take|get|change to)|better (train|option)|another (train|way|route)|other (train|option|way|route)s?|alternativ|which train|earlier train|swap"),
    ("change", r"\b(make|miss|missed|catch|get)\b.*\b(change|connection|connecting|second train|next train|it)\b|connection|\bmy change\b|time to change|enough time"),
    ("cancelled", r"cancel|\brunning\b|still going"),
    ("platform", r"platform"),
    ("next", r"next (train|one|service)|trains? (from|to|between)\b|when('s| is) the (next|first|last)|what trains|list"),
    ("arrive", r"arriv|reach|get (there|in|to)|\beta\b|\bdue\b|\blate\b|delay|on time|how long|what time|when (will|do|does|is|are)|\bland\b"),
    ("where", r"\bwhere\b|how far|which station|location|\bnow\b|track"),
    ("ends", r"destination|final stop|last stop|terminat|end up|going to"),
    ("stops", r"\bstops?\b|\bcall(s|ing)?\b|stations"),
]  # fmt: skip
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


def _title(api, t: dict) -> str:
    a, z = t["calls"][0], t["calls"][-1]
    return f"the {_hm(a['dep'] or a['arr'])} {api.operator(t['toc'])} train from {_name(a)} to {_name(z)}"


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
    return f"the {_hm(x['departure']['planned'])} {' then '.join(x['operators'])} train{via}, arriving about {_hm(when)}"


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


def reply(api, text: str, page: dict) -> dict:
    now = api.clock().now()
    q = read(text, api.all_stations())
    s = Asked(api, q, page, now)
    out = {
        "about": q.about,
        "answer": None,
        "links": [],
        "page": {},
        "freshness": api.freshness(now),
    }

    def done(answer: str, *links: dict) -> dict:
        page = {
            "mine": s.ident or (s.trains[0]["rid"] if len(s.trains) == 1 else None),
            "from": s.o,
            "to": s.d,
        }
        out.update(answer=answer, links=[x for x in links if x], page=page)
        return out

    if q.about is None:
        return done(NO_IDEA)
    if q.about == "booking":
        return done(CANT_SEE)
    if q.unsure and not (q.origin and q.dest) and not s.trains:
        return done(q.unsure)
    t = s.train()
    if s.many:
        ends = " or ".join(sorted({_name(c) for c in s.many}))
        return done(
            f"More than one train leaves at {q.clock}. Which do you mean, the one to {ends}?"
        )
    if q.clock and s.o and not t:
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
        found = api.find_trains(s.o, s.d, None, 120, now, 3)
        names = api.board().station_name(s.o), s.d and api.board().station_name(s.d)
        if not found:
            if s.d:
                said, pick = _switch(s)
                return done(said, pick and _link(pick, s.o, s.d))
            return done(f"I can't find a train from {names[0]} in the next 2 hours.")
        bits = []
        for x, a, z in found:
            how = (
                "cancelled"
                if a["cancelled"] or z["cancelled"]
                else f"arriving {_hm(api.best(z, 'arr'))}"
                + (f", platform {a['dep_plat']}" if a["dep_plat"] else "")
            )
            bits.append(f"{_hm(api.best(a, 'dep'))} to {_name(x['calls'][-1])} ({how})")
        return done(f"Next from {names[0]}{' to ' + names[1] if s.d else ''}: {'; '.join(bits)}.",
                    s.d and {"text": "See all of them", "href": f"#/search?from={s.o}&to={s.d}"})  # fmt: skip
    if q.about == "claim":
        if not t:
            return done(
                "You may be owed money if you arrived late. Claim from the company whose train made you late. Open your train here and I'll work out the delay for you."
            )
        o, d = s.o or t["calls"][0]["crs"], s.d or s.trains[-1]["calls"][-1]["crs"]
        c = api.claim(mine=s.ident or t["rid"], origin=o, dest=d)
        head = (
            f"You got to {c['to']} {c['late_min']} minutes late. "
            if c["late_min"] is not None
            else "The journey isn't finished, so I don't know the delay yet. "
        )
        return done(
            head + c["rule"]["text"],
            c["rule"]["url"]
            and {"text": f"{c['rule']['company']}'s claim page", "href": c["rule"]["url"]},
        )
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
    return done(_arrive(s, t) if q.about == "arrive" else _where(s, t))


def answer(api, text: str, page: dict) -> dict:
    try:
        return reply(api, text, page)
    except HTTPException as e:  # a refusal from the train data is an answer too
        return {
            "about": None,
            "answer": str(e.detail),
            "links": [],
            "page": page,
            "freshness": api.freshness(api.clock().now()),
        }
