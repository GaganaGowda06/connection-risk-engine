// The app's other pages: saved journeys, station boards, how a route usually runs, the last way
// home and trouble across the network. Everything saved stays in this browser.
import * as E from "./extra.js";
import {
  Problem, best, busList, busNote, chanceChip, clearAll, dated, get, go, h, hm, icon, live, main, maybe, mins, nowMs, offerLink, percent, platBadge, say, shortState, stateOf, stationField, store, timeOf, wakeNow,
} from "./app.js";

// ---- what is kept on this device

const same = (a, b) => a.from.crs === b.from.crs && a.to.crs === b.to.crs;
const both = (a, b) => same(a, b) || same(a, { from: b.to, to: b.from });
export const saved = () => store.get("journeys") || [];
export const isSaved = (j) => saved().some((x) => both(x, j));
export function save(j, on) {
  const rest = saved().filter((x) => !both(x, j));
  store.set("journeys", on ? [j, ...rest].slice(0, 8) : rest);
}
export function remember(j) {
  store.set("recent", [j, ...(store.get("recent") || []).filter((x) => !same(x, j))].slice(0, 5));
}

export function saveButton(j) {
  const words = () => (isSaved(j) ? "Saved" : "Save journey");
  const b = h("button", { type: "button", class: "plain small", "aria-pressed": String(isSaved(j)), onclick: () => {
    save(j, !isSaved(j));
    b.setAttribute("aria-pressed", String(isSaved(j)));
    b.replaceChildren(icon("save"), words());
  } }, icon("save"), words());
  return b;
}

const link = (path, j, extra = {}) => `#/${path}?${new URLSearchParams({ from: j.from.crs, to: j.to.crs, ...extra })}`;

// ---- a train's own record

// past days that ended a while ago are not "the last" ones
const isOld = (r) => nowMs() - Date.parse(`${r.last_day}T12:00:00Z`) > 14 * 864e5;

export function recordLine(r) {
  if (!r) return null;
  const v = trackRecord(r);
  return h("span", { class: "small runs" }, h("b", { class: v.tone }, v.word), h("span", { class: "soft" }, `${v.text}${isOld(r) ? `, up to ${shortDay(r.last_day)}` : ""}`));
}

// one word that can be read at a glance, then the count behind it as "days in 10"
export function trackRecord(r) {
  const good = r.on_time / r.days;
  const [word, tone] = good >= 0.85 ? ["Usually on time", "go"] : good >= 0.65 ? ["Mostly on time", "go"] : good >= 0.45 ? ["Often late", "care"] : ["Usually late", "stop"];
  const tens = Math.round(good * 10);
  const gone = r.cancelled / r.days;
  return { word: gone >= 0.15 ? "Often cancelled" : word, tone: gone >= 0.15 ? "stop" : tone,
    text: `On time ${tens === 0 ? "less than 1 day" : tens === 1 ? "1 day" : `${tens} days`} in 10${gone >= 0.08 ? `, cancelled 1 in ${Math.round(1 / gone)}` : ""}` };
}

const shortDay = (d) => new Intl.DateTimeFormat("en-GB", { weekday: "short", day: "numeric", month: "short" }).format(new Date(`${d}T12:00:00Z`));
const howLate = (d) => (d.cancelled ? "Cancelled" : d.late_min >= 5 ? `${mins(d.late_min)} late` : "On time");

export function recordCard(r, at) {
  if (!r) return null;
  const bars = r.strip.map((d) => {
    const bar = h("i", { class: d.cancelled ? "gone" : d.late_min >= 15 ? "very" : d.late_min >= 5 ? "slow" : "fine" });
    bar.style.height = d.cancelled ? "100%" : `${Math.max(8, Math.min(100, (100 * d.late_min) / 30))}%`;
    return bar;
  });
  const crew = r.cancelled_for_crew;
  const v = trackRecord(r);
  const counts = [["fine", r.on_time, "on time"], ["slow", r.late - r.very_late, "5 to 14 min late"], ["very", r.very_late, "15+ min late"], ["gone", r.cancelled, "cancelled"]].filter(([, n]) => n > 0);
  return h("section", { class: "card" }, h("h3", {}, "Is this train usually on time?"),
    h("p", { class: `big2 ${v.tone}` }, v.word),
    h("p", {}, r.usual_late_min >= 5 && `On a typical day it gets to ${at} about ${r.usual_late_min} minutes late. `, `The last ${r.days} ${r.day_kind}s we have went like this:`),
    h("div", { class: "stack tall", "aria-hidden": "true" }, counts.map(([k, n]) => { const i = h("i", { class: k }); i.style.width = `${(100 * n) / r.days}%`; return i; })),
    h("ul", { class: "tally" }, counts.map(([k, n, t]) => h("li", {}, h("i", { class: k }), h("b", {}, n), h("span", {}, t)))),
    crew > 0 && h("p", { class: "small soft" }, `${crew === r.cancelled ? (crew > 1 ? "All the cancellations were" : "The cancellation was") : `${crew} of the cancellations were`} for lack of crew.`),
    r.reasons.length > 0 && h("p", { class: "small" }, "Reasons given most: ", r.reasons.map((x) => `${x.text} (${x.n})`).join(", "), "."),
    h("details", {}, h("summary", {}, `Day by day, last ${r.strip.length}`), h("div", { class: "days", "aria-hidden": "true" }, bars), h("p", { class: "small soft daykey" }, h("span", {}, shortDay(r.strip[0].day)), h("span", {}, shortDay(r.strip.at(-1).day))), h("p", { class: "small soft" }, "Taller is later. Outlined is cancelled."), h("ul", { class: "plainlist small" }, [...r.strip].reverse().map((d) => h("li", {}, h("b", {}, shortDay(d.day)), ` ${howLate(d)}`, d.why && h("span", { class: "soft" }, `, because of ${d.why}`))))));
}

// ---- home: saved journeys with their next trains

// a commute shows the way back in the afternoon
const facing = (j) => (j.flip && Number(hm(new Date(nowMs()).toISOString()).slice(0, 2)) >= 13 ? { ...j, from: j.to, to: j.from } : j);

export async function nextTrains() {
  return Promise.all(saved().slice(0, 4).map(async (k) => {
    const j = facing(k);
    const ask = { from: j.from.crs, to: j.to.crs };
    const t = await maybe(get("trains", { ...ask, limit: 3 }));
    const c = t && !t.trains.length ? await maybe(get("changes", ask)) : null;
    return { j, trains: t?.trains || null, changes: c?.changes.slice(0, 3) || [] };
  }));
}

export function savedCard({ j, trains, changes }) {
  const row = (href, a, z, right) => h("li", {}, h("a", { href }, h("span", {}, h("b", {}, timeOf(a)), h("span", { class: "soft" }, ` to ${hm(best(z))}`)), h("span", { class: "small" }, right)));
  const none = trains === null ? "We can't reach the train data." : "Nothing in the next two hours.";
  return h("section", { class: "card go-card" },
    h("div", { class: "cardtop" }, h("h3", {}, h("a", { href: link("search", j) }, `${j.from.name} to ${j.to.name}`)),
      h("button", { type: "button", class: "plain icon", "aria-label": `Swap to ${j.to.name} to ${j.from.name}`, onclick: () => {
        store.set("journeys", saved().map((x) => (both(x, j) ? { ...x, from: j.to, to: j.from, flip: false } : x)));
        wakeNow();
      } }, icon("swap"))),
    trains?.length ? h("ul", { class: "next3" }, trains.map((t) => row(`#/train/${t.rid}?${new URLSearchParams({ from: j.from.crs, to: j.to.crs })}`, t.departure, t.arrival, [shortState(t.departure), platBadge(t.departure, true)])))
      : changes.length ? h("ul", { class: "next3" }, changes.map((c) => row(`#/change?${new URLSearchParams({ inbound: c.inbound_rid, outbound: c.outbound_rid, hub: c.hub.crs, from: j.from.crs, to: j.to.crs })}`, c.start, c.finish, c.chance_of_making_it === null ? `change at ${c.hub.name}` : `${percent(c.chance_of_making_it)} to make the change`)))
        : h("p", { class: "small soft" }, none));
}

export function recents() {
  const r = (store.get("recent") || []).filter((j) => !isSaved(j));
  return r.length > 0 && [h("h2", {}, "Recent searches"), h("ul", { class: "links" }, r.map((j) => h("li", {}, h("a", { href: link("search", j) }, `${j.from.name} to ${j.to.name}`))))];
}

// ---- the three views of one route

export function routeTabs(d, on) {
  const j = { from: d.from, to: d.to };
  return h("nav", { class: "views", "aria-label": "This journey" }, [["search", "Trains"], ["usual", "Usually"], ["last", "Last trains"]].map(([p, t]) => h("a", { href: link(p, j), "aria-current": p === on && "page" }, t)));
}

const bands = [["before 10:00", 4, 10], ["from 10:00 to 16:00", 10, 16], ["from 16:00 to 19:00", 16, 19], ["after 19:00", 19, 28]];
const oneIn = (p) => (p >= 0.4 ? `${Math.round(p * 100)} in 100` : `1 in ${Math.round(1 / p)}`);

// the sentence that the chart is there to show
function headline(hours) {
  const said = bands.map(([name, a, z]) => {
    const at = hours.filter((x) => { const k = x.hour < 4 ? x.hour + 24 : x.hour; return k >= a && k < z; });
    const n = at.reduce((s, x) => s + x.days, 0);
    return { name, n, bad: at.reduce((s, x) => s + x.very_late + x.cancelled, 0) / (n || 1) };
  }).filter((x) => x.n >= 40).sort((a, b) => b.bad - a.bad);
  if (said.length < 2 || said[0].bad < 0.03) return null;
  const [w, b] = [said[0], said.at(-1)];
  const start = w.name[0].toUpperCase() + w.name.slice(1);
  return `${start}, about ${oneIn(w.bad)} trains ${w.bad >= 0.4 ? "are" : "is"} cancelled or 15 or more minutes late. ${b.name[0].toUpperCase() + b.name.slice(1)} it's ${b.bad < 0.01 ? "fewer than 1 in 100" : `about ${oneIn(b.bad)}`}.`;
}

export async function usualPage(q) {
  await live(() => get("usual", { from: q.get("from"), to: q.get("to") }), (d) => {
    document.title = `${d.from.name} to ${d.to.name}: how it usually runs`;
    const top = [h("h1", {}, `${d.from.name} to ${d.to.name}`), routeTabs(d, "usual")];
    if (!d.trains.length) return [...top, h("p", {}, `We don't have enough past ${d.day_kind}s of direct trains here to say how it usually runs.`)];
    const share = (x, k) => (100 * x[k]) / x.days;
    const hour = (x) => {
      const parts = [["fine", share(x, "on_time")], ["slow", share(x, "late") - share(x, "very_late")], ["very", share(x, "very_late")], ["gone", share(x, "cancelled")]];
      const bar = h("span", { class: "stack", "aria-hidden": "true" }, parts.map(([k, v]) => { const i = h("i", { class: k }); i.style.width = `${v}%`; return i; }));
      return h("li", {}, h("b", {}, `${String(x.hour).padStart(2, "0")}:00`), bar, h("span", {}, `${Math.round(share(x, "on_time"))}%`, h("span", { class: "sr" }, ` on time, ${Math.round(share(x, "very_late"))}% 15 or more minutes late, ${Math.round(share(x, "cancelled"))}% cancelled`)));
    };
    const known = d.trains.filter((t) => t.record.days >= 20);
    const good = (t) => t.record.on_time / t.record.days;
    const ranked = [...known].sort((a, b) => good(b) - good(a));
    const row = (t) => h("li", {}, h("a", { href: `#/train/${t.rid}?${new URLSearchParams({ from: d.from.crs, to: d.to.crs })}` }, h("b", {}, `${hm(t.departure)} to ${hm(t.arrival)}`), h("span", { class: "small soft" }, t.operator), recordLine(t.record)));
    const say = headline(d.hours);
    return [...top,
      h("section", { class: "card" }, h("h2", {}, say || "Most trains here run close to time"),
        h("ul", { class: "hours" }, h("li", { class: "small soft" }, h("span", {}, "Leaves"), h("span", {}), h("span", {}, "On time")), d.hours.map(hour)),
        h("ul", { class: "key swatches" }, [["fine", "On time"], ["slow", "5 to 14 min late"], ["very", "15 or more late"], ["gone", "Cancelled"]].map(([k, t]) => h("li", {}, h("i", { class: k }), t))),
        h("p", { class: "small soft" }, `${d.journeys.toLocaleString("en-GB")} direct trains on ${d.day_kind}s from ${shortDay(d.first_day)} to ${shortDay(d.last_day)}, by when they got in. Less than 5 minutes late counts as on time.`)),
      d.reasons.length > 0 && h("section", { class: "card" }, h("h3", {}, "Reasons given for cancellations"), h("ul", { class: "plainlist" }, d.reasons.map((r) => h("li", {}, `${r.text[0].toUpperCase()}${r.text.slice(1)}`, h("span", { class: "soft" }, `, ${r.n}`))))),
      ranked.length >= 6 && [h("h2", {}, "Most reliable trains"), h("ul", { class: "links rich" }, ranked.slice(0, 4).map(row)), h("h2", {}, "Least reliable trains"), h("ul", { class: "links rich" }, ranked.slice(-4).reverse().map(row))],
      h("details", { class: "again" }, h("summary", {}, `All ${d.trains.length} trains`), h("ul", { class: "links rich" }, d.trains.map(row)))];
  });
}

export async function lastPage(q) {
  await live(() => get("last", { from: q.get("from"), to: q.get("to") }), (d) => {
    document.title = `Last trains, ${d.from.name} to ${d.to.name}`;
    const top = [h("h1", {}, `${d.from.name} to ${d.to.name}`), routeTabs(d, "last")];
    // naming a last train from an incomplete list could leave somebody stranded
    if (d.freshness.partial && !d.freshness.filled) return [...top, h("section", { class: "card" }, h("h2", {}, "We can't say which train is last today"), h("p", {}, "Our list of today's trains is incomplete. Ask station staff, or look at ", h("a", { href: "https://www.nationalrail.co.uk/", target: "_blank", rel: "noopener noreferrer" }, "National Rail"), "."))];
    if (!d.last.length) return [...top, h("p", {}, "We can't find a later way there today, direct or with one change. Ask station staff.")];
    const [end, before] = d.last;
    const row = (x) => h("li", {}, h("a", { href: offerLink(x, d.from.crs, d.to.crs) }, h("b", {}, timeOf(x.departure), ` to ${hm(best(x.arrival))}`),
      h("span", { class: "small soft" }, x.operators.join(", then "), x.hub ? `, changing at ${x.hub.name}` : ", direct"),
      x.hub && x.chance_of_making_it !== null && h("span", { class: "small" }, `${percent(x.chance_of_making_it)} to make the change`)));
    return [...top,
      h("section", { class: "card pick" }, h("h2", { class: "leave" }, "The last one leaves at ", timeOf(end.departure)),
        h("p", {}, end.hub ? `Change at ${end.hub.name}. ` : "It's direct. ", `Due in at ${hm(end.arrival.planned)}. We can't see another after it, so a cancellation or a missed change could leave you stuck.`),
        before && h("p", {}, h("b", {}, `Aim for the ${hm(before.departure.planned)}`), ` and you still have the ${hm(end.departure.planned)} to fall back on.`)),
      h("h2", {}, "The last trains today"), h("ul", { class: "links rich" }, d.last.map(row)),
      h("p", { class: "small soft" }, "Direct trains, and journeys with one change that should work at least 8 times in 10. Check with staff before you rely on the very last one."), h("p", {}, h("a", { href: "#/help?about=stranded" }, "If you can't get home: what the train company must do"))];
  });
}

// ---- station boards

export async function boardPage(q) {
  const code = q.get("station") || store.get("station")?.crs;
  const kind = q.get("kind") === "arr" ? "arr" : "dep";
  const to = (crs, k = kind, at) => `#/board?${new URLSearchParams({ station: crs, kind: k, ...(at ? { at } : {}) })}`;
  const field = stationField("station", "Station", store.get("station"), (s) => { store.set("station", s); go(to(s.crs)); });
  const form = h("form", { class: "one", novalidate: true, onsubmit: async (e) => { e.preventDefault(); try { await field.settle(); } catch (x) { field.error(x.message); } } }, field.el, h("button", { type: "submit" }, "Show"));
  if (!code) {
    document.title = "Station boards";
    return main.replaceChildren(h("h1", {}, "Station boards"), h("p", { class: "soft" }, "Every departure and arrival at any station in Great Britain."), form);
  }
  const at = q.get("at");
  await live(async () => { const [b, n] = await Promise.all([get("board", { station: code, kind, at }), at ? null : maybe(get("disruption", { station: code }))]); return { ...b, notes: n?.notes, near: (await E.stationFacts(b.station)).near }; }, (d) => {
    const dep = kind === "dep";
    document.title = `${d.station.name} ${dep ? "departures" : "arrivals"}`;
    store.set("station", d.station);
    if (!field.get() || field.get().crs !== d.station.crs) if (document.activeElement !== field.input) field.set(d.station);
    const next = d.trains.length >= 25 && d.trains.at(-1).stop.planned;
    return [h("h1", {}, d.station.name), { keep: form },
      h("nav", { class: "views", "aria-label": "Board" }, h("a", { href: to(code, "dep"), "aria-current": dep && "page" }, "Departures"), h("a", { href: to(code, "arr"), "aria-current": !dep && "page" }, "Arrivals")),
      noteCards(d.notes, "At this station now"),
      at && h("p", { class: "soft" }, `From ${hm(d.searched_from)}. `, h("a", { href: to(code) }, "Back to now")),
      d.trains.length ? h("ul", { class: "wall" }, d.trains.map((t) => {
        const off = t.stop.status === "cancelled";
        return h("li", {}, h("a", { href: `#/train/${t.rid}${dep ? `?${new URLSearchParams({ from: code })}` : ""}` },
          h("b", { class: off && "was" }, hm(t.stop.planned)),
          h("span", {}, h("b", {}, t.other_end.name), h("span", { class: "small soft" }, t.operator, t.number && `, train ${t.number}`, t.coaches && `, ${t.coaches} coaches`), t.why?.text && h("span", { class: "small soft" }, `Because of ${t.why.text}`)),
          h("span", { class: "right small" }, platBadge(t.stop, true), stateOf(t.stop))));
      })) : h("p", { class: "soft" }, d.buses.length ? "No trains in the next two hours." : "Nothing in the next two hours."),
      d.buses.length > 0 && [h("h2", {}, "Buses replacing trains"), busList(d.buses, true), h("p", { class: "small soft" }, busNote)],
      next && h("p", {}, h("a", { class: "button quiet", href: to(code, kind, next.slice(0, 16)) }, "Later trains")), E.stationCard(d.station, d.near)];
  });
}

// ---- trouble across the network

// ---- messages about lines and stations

const KINDS = { line: "On the line", lift: "Lifts and access", station: "At the station" };
const ukDate = (t) => new Intl.DateTimeFormat("en-GB", { timeZone: "Europe/London", day: "numeric", month: "long" }).format(new Date(t));
const saidAt = (t) => `at ${hm(t)}${ukDate(t) === ukDate(nowMs()) ? "" : ` on ${ukDate(t)}`}`;
export function noteCards(notes, title = "Right now") {
  if (!notes?.length) return null;
  const one = (n) => h("li", {}, h("b", { class: n.severe ? "stop" : n.kind === "line" ? "care" : "" }, n.at?.length ? `${KINDS[n.kind]}: ${n.at.join(", ")}` : KINDS[n.kind]),
    h("span", {}, n.text), h("span", { class: "small soft" }, `Said ${saidAt(n.said)}. `, n.url && h("a", { href: n.url, target: "_blank", rel: "noopener noreferrer" }, "More on National Rail")));
  const [main_, rest] = [notes.slice(0, 2), notes.slice(2)];
  return h("section", { class: "card notes" }, h("h2", {}, title), h("ul", {}, main_.map(one)),
    rest.length > 0 && h("details", {}, h("summary", {}, `${rest.length} more ${rest.length === 1 ? "message" : "messages"}`), h("ul", {}, rest.map(one))));
}

// ---- how full each coach is

export function coachCard(x) {
  if (!x) return null;
  const level = (n) => (n >= 80 ? "very" : n >= 50 ? "slow" : "fine");
  const bar = (n) => { const i = h("i", { class: level(n) }); i.style.height = `${Math.max(4, n)}%`; return i; };
  return h("section", { class: "card" }, h("h2", {}, "How full it is"),
    h("p", {}, h("b", {}, `${x.full}% full`), x.at && ` leaving ${x.at}`, x.quietest && [". ", h("b", { class: "go" }, `Coach ${x.quietest} has the most room`)], "."),
    x.coaches.length > 0 && h("ul", { class: "cars", "aria-label": "Each coach" }, x.coaches.map((c) => h("li", { class: c.coach === x.quietest && "best" }, h("span", { class: "tank", "aria-hidden": "true" }, bar(c.full)), h("b", {}, c.coach), h("span", { class: "small" }, `${c.full}%`), c.first && h("span", { class: "small soft" }, "First"), c.toilet && h("span", { class: "small soft" }, "Toilet")))),
    h("p", { class: "small soft" }, `From the train company at ${hm(x.said)}. It changes at each stop.`));
}

// ---- where the train is

let zoomed = true;
export async function mapPage(q) {
  const rid = q.get("rid") || "";
  places ||= (await get("places").catch(() => ({ places: [] }))).places;
  await live(() => get(`where/${encodeURIComponent(rid)}`), (d) => {
    document.title = `Map, ${d.title}`;
    return [h("p", { class: "back" }, h("a", { href: `#/train/${rid}?${new URLSearchParams(["from", "to"].filter((k) => q.get(k)).map((k) => [k, q.get(k)]))}` }, "Back to the train")),
      h("h1", {}, d.title), h("p", { class: "soft" }, d.operator), h("section", { class: "card says" }, h("p", { class: "big" }, h("b", {}, d.words))),
      drawMap(d),
      h("div", { class: "actions btns" }, h("button", { type: "button", class: "quiet", onclick: () => { zoomed = !zoomed; wakeNow(); } }, zoomed ? "Show the whole route" : "Zoom in on the train")),
      h("p", { class: "small soft" }, "Between reports we work out where it is from its times, along a straight line between stations. Faint dots are other stations.")];
  });
}

function drawMap(d) {
  const NS = "http://www.w3.org/2000/svg";
  const s = (tag, attrs, ...kids) => { const el = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v); el.append(...kids); return el; };
  const W = 640, H = 560, PAD = 60;
  // a degree of longitude is shorter than one of latitude this far north
  const k = Math.cos((d.at[0] * Math.PI) / 180);
  const flat = ([lat, lon]) => [lon * k, -lat];
  const here = flat(d.at);
  const next = d.stops.find((x) => !x.done);
  const near = zoomed ? [here, flat((next || d.stops.at(-1)).place), ...(d.stops.filter((x) => x.done).slice(-1).map((x) => flat(x.place)))] : d.track.map(flat);
  const xs = near.map((p) => p[0]), ys = near.map((p) => p[1]);
  const span = Math.max(Math.max(...xs) - Math.min(...xs), (Math.max(...ys) - Math.min(...ys)) * (W / H), 0.12);
  const [cx, cy] = [(Math.max(...xs) + Math.min(...xs)) / 2, (Math.max(...ys) + Math.min(...ys)) / 2];
  const z = (W - 2 * PAD) / span;
  const at = (p) => { const [x, y] = flat(p); return [W / 2 + (x - cx) * z, H / 2 + (y - cy) * z]; };
  const seen = ([x, y]) => x > -20 && x < W + 20 && y > -20 && y < H + 20;
  const mine = new Set(d.stops.map((x) => x.crs));
  const line = (ps, cls) => s("polyline", { class: cls, points: ps.map((p) => at(p).map((n) => n.toFixed(1)).join(",")).join(" ") });
  const el = s("svg", { viewBox: `0 0 ${W} ${H}`, class: "map", role: "img", "aria-label": `Map. ${d.words}` });
  for (const [crs, , lat, lon] of places) { const p = at([lat, lon]); if (!mine.has(crs) && seen(p)) el.append(s("circle", { class: "other", cx: p[0].toFixed(1), cy: p[1].toFixed(1), r: 2.5 })); }
  el.append(line(d.track, "way"));
  const taken = [];
  const free = (b) => taken.every((t) => b[0] > t[2] || b[2] < t[0] || b[1] > t[3] || b[3] < t[1]);
  const [tx, ty] = at(d.at);
  taken.push([tx - 16, ty - 16, tx + 16, ty + 16]);
  const order = [...d.stops.slice(0, 1), ...d.stops.slice(-1), ...(next ? [next] : []), ...d.stops];
  for (const x of d.stops) { const [a, b] = at(x.place); if (seen([a, b])) el.append(s("circle", { class: x.done ? "stop done" : "stop", cx: a.toFixed(1), cy: b.toFixed(1), r: 6 })); }
  for (const x of new Set(order)) {
    const [a, b] = at(x.place);
    if (!seen([a, b])) continue;
    const text = `${x.name} ${hm(x.time)}`, w = text.length * 9.2;
    const spot = [[a + 12, "start", a + 12], [a - 12, "end", a - 12 - w]].flatMap(([tx2, anchor, left]) => [6, 26, -14].map((dy) => ({ x: tx2, y: b + dy, anchor, box: [left, b + dy - 15, left + w, b + dy + 4] }))).find((p) => p.box[0] > 0 && p.box[2] < W && p.box[1] > 0 && p.box[3] < H && free(p.box));
    if (!spot) continue;
    taken.push(spot.box);
    el.append(s("text", { x: spot.x.toFixed(1), y: spot.y.toFixed(1), "text-anchor": spot.anchor }, text));
  }
  el.append(s("circle", { class: "halo", cx: tx.toFixed(1), cy: ty.toFixed(1), r: 18 }), s("circle", { class: "train", cx: tx.toFixed(1), cy: ty.toFixed(1), r: 10 }));
  return el;
}

export async function networkPage() {
  await live(async () => ({ ...(await get("network")), notes: (await maybe(get("disruption")))?.notes }), (d) => {
    const said = noteCards(d.notes, "Problems being reported");
    document.title = "Trains across the country";
    const pc = (n, of) => `${((100 * n) / (of || 1)).toFixed(n / (of || 1) < 0.1 ? 1 : 0)}%`;
    const bad = (x) => (x.cancelled + x.late) / x.trains;
    // the trains that reach us part way through a day are mostly the late and cancelled ones
    if (d.freshness.partial) return [h("h1", {}, "Across the country now"), said, h("section", { class: "card" }, h("p", {}, "Our list of today's trains is incomplete, so we can't say how many are late or cancelled. The full list comes in overnight."))];
    const big = d.companies.filter((x) => x.trains >= 10);
    const row = (x) => {
      const bar = h("span", { class: "stack", "aria-hidden": "true" }, [["fine", x.trains - x.late - x.cancelled], ["slow", x.late - x.very_late], ["very", x.very_late], ["gone", x.cancelled]].map(([k, v]) => { const i = h("i", { class: k }); i.style.width = `${(100 * v) / x.trains}%`; return i; }));
      return h("li", {}, h("b", {}, x.operator), bar, h("span", { class: `small ${bad(x) >= 0.25 ? "late" : "soft"}` }, x.cancelled ? `${x.cancelled} cancelled, ` : "", `${x.late} of ${x.trains} late`));
    };
    // a share of a handful of trains says nothing, as on Christmas Day or at three in the morning
    if (d.trains < 20) return [h("h1", {}, "Across the country now"), said, h("section", { class: "card" }, h("p", {}, d.trains === 0 ? "No trains are due to stop in the last hour or the next." : `Very few trains are running: ${d.trains} with a stop in the last hour or the next. ${d.late} ${d.late === 1 ? "is" : "are"} 5 or more minutes late and ${d.cancelled} cancelled.`), h("p", { class: "small soft" }, "This is usual in the middle of the night and on Christmas Day."))];
    return [h("h1", {}, "Across the country now"), said,
      h("section", { class: "card" }, h("dl", { class: "gap first" },
        h("div", {}, h("dt", {}, "Cancelled"), h("dd", {}, pc(d.cancelled, d.trains))), h("div", {}, h("dt", {}, "5 or more late"), h("dd", {}, pc(d.late, d.trains))), h("div", {}, h("dt", {}, "15 or more late"), h("dd", {}, pc(d.very_late, d.trains)))),
        h("p", { class: "small soft" }, h("br"), `Of ${d.trains.toLocaleString("en-GB")} trains with a stop in the last hour or the next. A train cancelled for part of its journey counts as cancelled.`)),
      d.reasons.length > 0 && h("section", { class: "card" }, h("h3", {}, "Reasons being given"), h("ul", { class: "plainlist" }, d.reasons.map((r) => h("li", {}, `${r.text[0].toUpperCase()}${r.text.slice(1)}`, h("span", { class: "soft" }, `, ${r.n} trains`.replace(", 1 trains", ", 1 train"))))),
        d.for_crew > 0 && h("p", { class: "small" }, `${d.for_crew} ${d.for_crew === 1 ? "train is" : "trains are"} cancelled or late because of train crew.`)),
      h("h2", {}, "By company"), h("ul", { class: "companies" }, big.map(row)),
      h("ul", { class: "key swatches" }, [["fine", "On time"], ["slow", "5 to 14 min late"], ["very", "15 or more late"], ["gone", "Cancelled"]].map(([k, t]) => h("li", {}, h("i", { class: k }), t)))];
  });
}

// ---- everything saved, and putting the app on the phone

let prompt = null;
addEventListener("beforeinstallprompt", (e) => { e.preventDefault(); prompt = e; if (location.hash === "#/saved") wakeNow(); });
const installed = () => matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;

function installCard() {
  if (installed()) return null;
  const apple = /iPhone|iPad/.test(navigator.userAgent);
  if (!prompt && !apple) return h("section", { class: "card" }, h("h3", {}, "Put this on your phone"), h("p", { class: "small" }, "Open this site on your phone, then choose Add to Home Screen from the browser's menu."));
  return h("section", { class: "card" }, h("h3", {}, "Put this on your home screen"),
    h("p", { class: "small" }, apple ? "Tap the Share button in Safari, then Add to Home Screen. It then opens like any other app." : "It opens like any other app, and shows the last times you saw when there's no signal."),
    prompt && h("button", { type: "button", onclick: async () => { await prompt.prompt(); prompt = null; wakeNow(); } }, "Install"));
}

export async function savedPage() {
  document.title = "Saved";
  await live(async () => ({ j: saved(), r: store.get("recent") || [], s: store.get("station"), f: store.get("follow"), p: !!prompt }), ({ j, r, s, f }) => [
    h("h1", {}, "Saved"),
    f && h("p", {}, h("a", { class: "button", href: `#/follow?${new URLSearchParams({ mine: f.mine, from: f.from, to: f.to })}` }, "Back to the journey you're following")),
    j.length ? j.map((x) => h("section", { class: "card" },
      h("div", { class: "cardtop" }, h("h3", {}, h("a", { href: link("search", x) }, `${x.from.name} to ${x.to.name}`)), h("button", { type: "button", class: "plain small", "aria-label": `Remove ${x.from.name} to ${x.to.name}`, onclick: () => { save(x, false); wakeNow(); } }, "Remove")),
      h("p", { class: "small views3" }, h("a", { href: link("usual", x) }, "How it usually runs"), h("a", { href: link("last", x) }, "Last trains")),
      h("label", { class: "tick" }, h("input", { type: "checkbox", checked: !!x.flip, onchange: (e) => { store.set("journeys", saved().map((y) => (both(x, y) ? { ...y, flip: e.target.checked } : y))); } }), "Show the way back after 13:00")))
      : h("p", { class: "soft" }, "Search for a journey and press Save. Its next trains then show on the first page."),
    r.length > 0 && [h("h2", {}, "Recent searches"), h("ul", { class: "links" }, r.map((x) => h("li", {}, h("a", { href: link("search", x) }, `${x.from.name} to ${x.to.name}`))))],
    installCard(),
    h("p", { class: "small soft" }, "This is kept on this device and nowhere else. There's no account. Alerts for a journey are the one exception, and only until you arrive."),
    h("p", { class: "small" }, "Clearing removes your saved journeys, searches, station, railcard and tickets from this device, and turns alerts off. It can't be undone."),
    h("button", { type: "button", class: "plain", onclick: async (e) => {
      const b = e.currentTarget;
      if (!b.dataset.sure) { b.dataset.sure = "1"; b.textContent = "Press again to clear everything"; return; }
      await clearAll();
      wakeNow();
      say("Everything saved on this device has been cleared.");
    } }, "Clear everything saved"),
    h("h2", {}, "More"), h("ul", { class: "links" }, h("li", {}, h("a", { href: "#/settings" }, "Your settings: extra change time, home station")), h("li", {}, h("a", { href: "#/help" }, "When things go wrong: your rights and who can help")), h("li", {}, h("a", { href: "#/network" }, "Trouble across the network now")), h("li", {}, h("a", { href: "#/scorecard" }, "How often our chances were right")), h("li", {}, h("a", { href: "#/about" }, "Where the numbers come from")), h("li", {}, h("a", { href: "#/privacy" }, "Privacy")))]);
}

// ---- the nearest stations, worked out here so that the position is never sent

let places = null;
const RAD = Math.PI / 180;
const apart = (a, b, x, y) => 12742 * Math.asin(Math.sqrt(Math.sin(((x - a) * RAD) / 2) ** 2 + Math.cos(a * RAD) * Math.cos(x * RAD) * Math.sin(((y - b) * RAD) / 2) ** 2));
// the stations around another one
export async function around(crs) {
  places ||= (await get("places")).places;
  const me = places.find((p) => p[0] === crs);
  return me ? places.filter((p) => p[0] !== crs).map(([c, name, x, y]) => ({ crs: c, name, km: apart(me[2], me[3], x, y) })).sort((p, r) => p.km - r.km).filter((p) => p.km < 8).slice(0, 4) : [];
}
export async function nearest() {
  if (!window.isSecureContext) throw new Problem("Phones only share your location with a secure (https) address. Type a station instead.");
  if (!("geolocation" in navigator)) throw new Problem("This browser can't tell us where you are.");
  const pos = await new Promise((yes, no) => { navigator.geolocation.getCurrentPosition(yes, no, { timeout: 10000, maximumAge: 60000 }); })
    .catch((e) => { throw new Problem(e.code === 1 ? "Location is switched off for this site. Type a station instead." : "We couldn't find where you are. Type a station instead."); });
  places ||= (await get("places")).places;
  if (!places.length) throw new Problem("We don't have station locations here. Type a station instead.");
  const { latitude: a, longitude: b } = pos.coords;
  const found = places.map(([crs, name, x, y]) => ({ crs, name, km: apart(a, b, x, y) })).sort((p, r) => p.km - r.km).slice(0, 5);
  if (found[0].km > 80) throw new Problem("There's no station near where you are. Type one instead.");
  return found;
}

// one screen earlier or later than the trains on show
export function moreTrains(d, journeys) {
  const from = Date.parse(d.searched_from);
  const text = (ms) => { const x = new Date(ms); return dated(hm(x.toISOString()), x); };
  const j = { from: d.from, to: d.to };
  const last = Math.max(...journeys.map((x) => Date.parse(x)));
  return h("p", { class: "pager" }, h("a", { class: "button quiet", href: link("search", j, { at: text(from - 3600000) }) }, "Earlier"),
    h("a", { class: "button quiet", href: link("search", j, { at: text(Number.isFinite(last) && last > from ? last + 60000 : from + 7200000) }) }, "Later"));
}
