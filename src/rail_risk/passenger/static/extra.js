// What makes a journey easier: your own settings, the way home, your usual train, when to set off,
// meeting somebody, reading aloud, sorting a list, and what you're entitled to when it goes wrong.
// Everything about the visitor stays in this browser.
import {
  Problem, best, get, go, h, hm, live, main, maybe, mins, nowMs, platBadge, say, stateOf, stationField, store, tell, wakeNow,
} from "./app.js";
import * as X from "./more.js";

// ---- settings

export const mine = () => store.get("you") || {};
const setMine = (what) => store.set("you", { ...mine(), ...what });
export const extraMin = () => mine().extra || 0;

function pickOne(id, label, options, value, use, note) {
  const el = h("select", { id, onchange: () => use(el.value) }, options.map(([v, t]) => h("option", { value: String(v) }, t)));
  el.value = String(value);
  return h("div", { class: "field" }, h("label", { for: id }, label), el, note && h("p", { class: "small soft" }, note));
}

export function settingsPage() {
  document.title = "Your settings";
  const home = stationField("home", "Your home station", mine().home || null, (s) => { setMine({ home: s }); say("Saved"); });
  const usual = store.get("usual") || [];
  main.replaceChildren(h("h1", {}, "Your settings"),
    h("section", { class: "card" }, h("h2", {}, "Time to change trains"),
      pickOne("extra", "Extra time you'd like at every change", [[0, "None, the official time is fine"], [5, "5 more minutes"], [10, "10 more minutes"], [15, "15 more minutes"], [20, "20 more minutes"]], extraMin(), (v) => { setMine({ extra: Number(v) || undefined }); say("Saved"); },
        "For bags, children, a wheelchair, or just less rushing. We then leave out changes that are too tight for you, and every chance we show includes your extra time.")),
    h("section", { class: "card" }, h("h2", {}, "Home"), home.el, h("p", { class: "small soft" }, "For the Take me home button."),
      mine().home && h("button", { type: "button", class: "plain small", onclick: () => { setMine({ home: undefined }); settingsPage(); } }, "Forget it")),
    usual.length ? h("section", { class: "card" }, h("h2", {}, "Your usual trains"), h("ul", { class: "links" }, usual.map((u) => h("li", { class: "cardtop" }, h("span", {}, h("b", {}, u.hm), ` ${u.from.name} to ${u.to.name}`, h("span", { class: "small soft" }, u.kind === "weekday" ? ", weekdays" : `, ${u.kind}s`)),
      h("button", { type: "button", class: "plain small", "aria-label": `Remove the ${u.hm} from ${u.from.name}`, onclick: () => { setUsual(u, false); settingsPage(); } }, "Remove"))))) : "",
    h("p", { class: "small soft" }, "These are kept on this device. Your extra time is sent with a search so that we can leave out tight changes, and nothing says who you are."));
}

// ---- your usual train: one card on the first page, on the days it runs for you

const dayKind = (iso) => { const d = new Date(`${iso.slice(0, 10)}T12:00:00Z`).getUTCDay(); return d === 0 ? "Sunday" : d === 6 ? "Saturday" : "weekday"; };
const sameTrain = (a, b) => a.hm === b.hm && a.kind === b.kind && a.from.crs === b.from.crs && a.to.crs === b.to.crs;
function setUsual(u, on) {
  const rest = (store.get("usual") || []).filter((x) => !sameTrain(x, u));
  store.set("usual", on ? [u, ...rest].slice(0, 6) : rest.length ? rest : null);
}

export function usualButton(t, from, to) {
  const [a, z] = [t.calls.find((c) => c.crs === from && c.departure), t.calls.findLast((c) => c.crs === to && c.arrival)];
  if (!a || !z) return null;
  const u = { hm: hm(a.departure.planned), kind: dayKind(a.departure.planned), from: { crs: from, name: a.name }, to: { crs: to, name: z.name } };
  const on = () => (store.get("usual") || []).some((x) => sameTrain(x, u));
  const words = () => (on() ? "Your usual train" : "This is my usual train");
  const b = h("button", { type: "button", class: "quiet", "aria-pressed": String(on()), onclick: () => { setUsual(u, !on()); b.textContent = words(); b.setAttribute("aria-pressed", String(on())); say(on() ? "Saved. It will be on the first page." : "Removed"); } }, words());
  return b;
}

export async function usualToday() {
  const day = new Intl.DateTimeFormat("en-CA", { timeZone: "Europe/London" }).format(new Date(nowMs()));
  const due = (store.get("usual") || []).filter((u) => u.kind === dayKind(day)).filter((u) => {
    const [a, b] = [u.hm, hm(new Date(nowMs()).toISOString())].map((x) => Number(x.slice(0, 2)) * 60 + Number(x.slice(3)));
    return a > b - 60; // one that left long ago is no use
  }).sort((a, b) => a.hm.localeCompare(b.hm)).slice(0, 2);
  return (await Promise.all(due.map(async (u) => {
    const d = await maybe(get("trains", { from: u.from.crs, to: u.to.crs, at: `${day}T${u.hm}`, window_min: 10 }));
    return d && { u, t: d.trains.find((t) => hm(t.departure.planned) === u.hm) || null, sure: !d.freshness.partial || d.freshness.filled };
  }))).filter(Boolean);
}

export function usualCard({ u, t, sure }) {
  const to = new URLSearchParams({ from: u.from.crs, to: u.to.crs });
  const off = t && (t.departure.status === "cancelled" || t.arrival.status === "cancelled");
  const tone = !t || off ? "stop" : (t.departure.late_min || 0) >= 3 ? "care" : "go";
  return h("a", { class: `card nextup ${tone}`, href: t ? `#/train/${t.rid}?${to}` : `#/search?${to}` },
    h("span", { class: "small soft" }, `Your usual ${u.hm}, ${u.from.name} to ${u.to.name}`),
    h("b", { class: "big3" }, !t ? (sure ? "Not in today's timetable" : "We can't find it yet") : off ? "Cancelled" : stateOf(t.departure)),
    t && !off ? h("span", {}, platBadge(t.departure), ` Gets in at ${hm(best(t.arrival))}`) : h("span", {}, "See what else is running"));
}

// ---- take me home

export async function homePage(q) {
  document.title = "Take me home";
  const to = mine().home;
  if (!to) {
    const f = stationField("home", "Your home station", null, (s) => { setMine({ home: s }); homePage(q); });
    main.replaceChildren(h("h1", {}, "Take me home"), h("p", {}, "Tell us your home station once. After that it's one tap, from wherever you are."), h("section", { class: "card" }, f.el));
    return;
  }
  const change = h("p", { class: "small" }, h("a", { href: "#/settings" }, "Change your home station"));
  const here = q.get("from") && { crs: q.get("from"), name: null };
  if (!here) {
    const f = stationField("from", "Where are you now?", null, (s) => go(`#/home?from=${s.crs}`));
    const note = h("p", { class: "soft", role: "status" }, "Finding the station nearest to you…");
    main.replaceChildren(h("h1", {}, `Take me home to ${to.name}`), note, h("section", { class: "card" }, f.el), change);
    try {
      const found = (await X.nearest()).filter((s) => s.crs !== to.crs);
      if (!note.isConnected) return; // they have gone to another page
      note.replaceWith(h("section", { class: "card" }, h("h2", {}, "Stations near you"), h("ul", { class: "links" }, found.slice(0, 4).map((s) => h("li", {}, h("a", { href: `#/home?from=${s.crs}` }, h("b", {}, s.name), h("span", { class: "soft" }, `, ${s.km.toFixed(1)} km away`)))))));
      say(`${found.length} stations near you`);
    } catch (e) { note.textContent = e instanceof Problem ? e.message : "We couldn't find where you are. Type a station instead."; }
    return;
  }
  if (here.crs === to.crs) { main.replaceChildren(h("h1", {}, "Take me home"), h("p", {}, `${to.name} is your home station.`), h("p", {}, h("a", { href: "#/home" }, "Start from somewhere else")), change); return; }
  const ask = { from: here.crs, to: to.crs };
  await live(async () => {
    const [t, c, l, w] = await Promise.all([get("trains", { ...ask, limit: 3 }), get("changes", ask), maybe(get("last", ask)), maybe(get("more-ways", ask))]);
    return { t, c, l, w };
  }, ({ t, c, l, w }) => {
    document.title = `Home from ${t.from.name}`;
    const j = { from: t.from, to: t.to };
    const none = !t.trains.length && !c.changes.length;
    const end = l?.last[0];
    const all = `#/search?${new URLSearchParams(ask)}`;
    return [h("h1", {}, `Home from ${t.from.name}`),
      none && w?.journeys.length ? h("section", { class: "card" }, h("h3", {}, `${t.from.name} to ${t.to.name}`), h("ul", { class: "links" }, w.journeys.slice(0, 3).map((x) => h("li", {}, h("a", { href: all }, h("b", {}, `${hm(x.departure)} to ${hm(x.arrival)}`), h("span", { class: "small soft" }, `, ${x.change}`)))))) : X.savedCard({ j, trains: t.trains, changes: c.changes.slice(0, 3) }),
      h("div", { class: "actions btns" }, h("a", { class: "button", href: all }, "See every way home"), h("a", { class: "button quiet", href: "#/home" }, "I'm somewhere else")),
      end && !(l.freshness.partial && !l.freshness.filled) && h("section", { class: "card" }, h("h3", {}, "Don't miss the last one"), h("p", {}, `The last way home we can see leaves at ${hm(best(end.departure))}${end.hub ? `, changing at ${end.hub.name}` : ""}. `, h("a", { href: `#/last?${new URLSearchParams(ask)}` }, "Last trains"))),
      h("p", {}, h("a", { href: "#/help?about=stranded" }, "Can't get home? What the train company must do")), change];
  });
}

// ---- when to set off

const SPARE_MIN = 3; // to find the platform
export function setOff(crs, name, s) {
  if (!crs || !s || s.actual || s.status === "cancelled") return null;
  const walks = mine().walk || {};
  const n = walks[crs];
  const id = `walk-${crs}`;
  const choose = pickOne(id, `How long it takes you to get to ${name}`, [["", "Choose"], ...[2, 5, 10, 15, 20, 25, 30, 40, 50, 60, 90].map((m) => [m, mins(m)])], n || "", (v) => { const w = { ...walks }; if (v) w[crs] = Number(v); else delete w[crs]; setMine({ walk: w }); wakeNow(); });
  if (!n) return h("details", { class: "again" }, h("summary", {}, "When should I set off?"), choose);
  const at = Date.parse(best(s)) - (n + SPARE_MIN) * 60000;
  const left = Math.floor((at - nowMs()) / 60000);
  const [word, tone] = left > 10 ? [`Set off by ${hm(new Date(at).toISOString())}`, "go"] : left > 0 ? [`Set off in ${mins(left)}`, "care"] : left > -SPARE_MIN ? ["Set off now", "stop"] : ["You should be on your way", "stop"];
  return h("section", { class: `card nextup ${tone}` }, h("b", { class: "big3" }, word), h("span", { class: "small" }, `${mins(n)} to get to ${name}, and ${SPARE_MIN} to find the platform. It moves if the train is late, but a late train can catch up.`), h("details", { class: "again" }, h("summary", {}, "Change how long it takes"), choose));
}

let nudged = "";
export function nudge(crs, name, s, key) {
  const n = (mine().walk || {})[crs];
  if (!n || !s || s.actual || s.status === "cancelled") return;
  const left = (Date.parse(best(s)) - (n + SPARE_MIN) * 60000 - nowMs()) / 60000;
  if (left > 0 || left < -5 || nudged === key) return;
  nudged = key;
  tell("Time to set off", `Your ${hm(best(s))} from ${name} is ${mins(n)} away.`);
}

// ---- read aloud, and keep the screen on

let aloud = false;
let spoken = "";
export function readOut(text) {
  if (!aloud || text === spoken || !("speechSynthesis" in window)) return;
  spoken = text;
  speechSynthesis.cancel();
  // times are read as times, and not as a score
  const u = new SpeechSynthesisUtterance(text.replace(/\b(\d{2}):00\b/g, "$1 hundred").replace(/\b0(\d):(\d{2})\b/g, "oh $1 $2").replace(/\b(\d{2}):(\d{2})\b/g, "$1 $2"));
  u.lang = "en-GB";
  speechSynthesis.speak(u);
}
export function quiet() { aloud = false; spoken = ""; if ("speechSynthesis" in window) speechSynthesis.cancel(); lock?.release().catch(() => null); lock = null; awake = false; }

let lock = null;
let awake = false;
async function hold() { try { lock = await navigator.wakeLock.request("screen"); } catch { awake = false; } }
document.addEventListener("visibilitychange", () => { if (awake && !document.hidden) hold(); });

export const helpers = () => h("div", { class: "actions left" },
  "speechSynthesis" in window && h("button", { type: "button", class: "plain", "aria-pressed": String(aloud), onclick: () => { aloud = !aloud; spoken = ""; if (!aloud) speechSynthesis.cancel(); wakeNow(); } }, aloud ? "Stop reading" : "Read it to me"),
  "wakeLock" in navigator && h("button", { type: "button", class: "plain", "aria-pressed": String(awake), onclick: async () => { awake = !awake; if (awake) await hold(); else { await lock?.release().catch(() => null); lock = null; } wakeNow(); } }, awake ? "Let the screen sleep" : "Keep the screen on"));

// ---- meeting somebody off a train

export const meetLink = (rid, at) => `#/meet?${new URLSearchParams({ rid, at })}`;
export async function meetPage(q) {
  const [rid, at] = [q.get("rid") || "", (q.get("at") || "").toUpperCase()];
  await live(async () => {
    const t = await get(`train/${encodeURIComponent(rid)}`, { to: at });
    const c = t.calls.findLast((x) => x.crs === at && x.arrival);
    if (!c) throw new Problem("That train doesn't stop there.");
    return { t, c };
  }, ({ t, c }) => {
    const s = c.arrival;
    const f = t.prediction.items.find((x) => x.destination === at);
    const off = s.status === "cancelled";
    const last = t.calls.filter((x) => x.departure?.actual || x.arrival?.actual).at(-1);
    document.title = off ? `Cancelled: ${c.name}` : `${hm(best(s))} at ${c.name}`;
    const left = Math.round((Date.parse(best(s)) - nowMs()) / 60000);
    return [h("h1", {}, `Meeting the ${hm(t.calls[0].departure?.planned)} from ${t.calls[0].name}`),
      h("section", { class: `card nextup ${off ? "stop" : (s.late_min || 0) >= 5 ? "care" : "go"}` },
        h("span", { class: "soft" }, off ? `It no longer stops at ${c.name}` : s.actual ? `It's in at ${c.name}` : `Due into ${c.name}${left > 0 ? ` in ${left < 90 ? mins(left) : `about ${Math.round(left / 60)} hours`}` : ""}`),
        h("b", { class: "big3" }, off ? "Cancelled" : hm(best(s))), h("span", {}, stateOf(s), " ", platBadge(s)),
        f && h("span", { class: "small" }, `8 times in 10 it gets in between ${hm(f.range80[0])} and ${hm(f.range80[1])}.`)),
      last && !s.actual && !off && h("p", {}, `Last seen at ${last.name} at ${hm((last.departure?.actual || last.arrival?.actual))}.`),
      !off && setOff(at, c.name, s),
      h("div", { class: "actions btns" }, h("a", { class: "button", href: `#/train/${rid}` }, "All its stops"), !off && h("a", { class: "button quiet", href: `#/map?rid=${rid}` }, "See it on the map")),
      h("p", { class: "small soft" }, "This page keeps itself up to date. Use the share button at the top to send it to somebody else who's waiting.")];
  });
}

// ---- sorting and filtering the trains of a search

const SORTS = [["leaves", "Leaves first"], ["there", "Gets there first"], ["short", "Shortest"], ["sure", "Most reliable"]];
let view = { sort: "leaves", direct: false };
const gone = (t) => t.departure.status === "cancelled" || t.arrival.status === "cancelled";
const ms = (x) => Date.parse(x);
const RULES = {
  leaves: () => 0,
  there: (t) => ms(best(t.arrival)),
  short: (t) => ms(best(t.arrival)) - ms(best(t.departure)),
  sure: (t) => (t.record ? 1 - t.record.on_time / t.record.days : 2),
};
export const directOnly = () => view.direct;
export function sorted(trains) {
  if (view.sort === "leaves") return trains;
  const key = RULES[view.sort];
  return [...trains].sort((a, b) => gone(a) - gone(b) || key(a) - key(b));
}
export function sortedChanges(list) {
  if (view.sort === "leaves") return list;
  const key = { there: (c) => ms(best(c.finish)), short: (c) => ms(best(c.finish)) - ms(best(c.start)), sure: (c) => (c.chance_of_making_it === null ? 2 : 1 - c.chance_of_making_it) }[view.sort];
  return [...list].sort((a, b) => key(a) - key(b));
}
export function sorter(trains) {
  const hasDirect = trains.length > 0;
  const el = h("select", { id: "sort", onchange: () => { view = { ...view, sort: el.value }; wakeNow(); } }, SORTS.map(([v, t]) => h("option", { value: v }, t)));
  el.value = view.sort;
  return h("div", { class: "sorter" }, h("label", { for: "sort", class: "sr" }, "Order"), el,
    hasDirect && h("label", { class: "tick" }, h("input", { type: "checkbox", checked: view.direct, onchange: (e) => { view = { ...view, direct: e.target.checked }; wakeNow(); } }), "Direct only"),
    view.sort === "sure" && hasDirect && !trains.some((t) => t.record) && h("p", { class: "small soft" }, "These trains are too new to have a record, so they're in time order."));
}

// ---- when things go wrong

export async function helpPage(q) {
  const open = q.get("about");
  document.title = "When things go wrong";
  await live(() => get("help"), (d) => {
    const dial = (n) => h("a", { class: "button", href: `tel:${n.replace(/ /g, "")}` }, `Call ${n}`);
    const one = (t) => h("details", { class: "card topic", id: `topic-${t.id}`, open: t.id === open }, h("summary", {}, h("b", {}, t.title)),
      h("p", {}, t.text), (t.phone || t.sms) && h("div", { class: "actions btns" }, t.phone && dial(t.phone), t.sms && h("a", { class: "button quiet", href: `sms:${t.sms}` }, `Text ${t.sms}`)), t.note && h("p", { class: "small soft" }, t.note),
      h("p", { class: "small soft" }, t.rule && `${t.rule}. `, h("a", { href: t.url, target: "_blank", rel: "noopener noreferrer" }, "Where this is from")));
    return [h("h1", {}, "When things go wrong"), h("p", {}, "What you're owed, and who can help. In an emergency call 999."),
      h("div", { class: "actions btns" }, h("a", { class: "button", href: "#/home" }, "Take me home"), h("a", { class: "button quiet", href: "#/tickets" }, "Refunds for delays")),
      d.topics.map(one),
      h("p", { class: "small soft" }, `In our own words, from the ${d.edition} and National Rail's pages. We last checked them on ${new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "long", year: "numeric" }).format(new Date(`${d.checked}T12:00:00Z`))}. The company's own terms are the ones that count.`)];
  });
}

// ---- about a station

export async function stationFacts(s) {
  const near = await X.around(s.crs).catch(() => []);
  return { near };
}
export function stationCard(s, near) {
  return h("section", { class: "card" }, h("h2", {}, "About this station"),
    s.change_min && h("p", {}, "Time to allow for a change here: ", h("b", {}, mins(s.change_min)), extraMin() > 0 && `, and your extra ${mins(extraMin())}`, "."),
    near.length > 0 && h("div", {}, h("p", { class: "small soft" }, "Other stations nearby"), h("div", { class: "chips" }, near.map((x) => h("a", { class: "button quiet small", href: `#/board?${new URLSearchParams({ station: x.crs, kind: "dep" })}` }, `${x.name}, ${x.km.toFixed(1)} km`)))),
    h("p", { class: "small" }, h("a", { href: "#/help?about=assist" }, "Help getting on and off"), ". ", h("a", { href: "https://www.nationalrail.co.uk/stations/", target: "_blank", rel: "noopener noreferrer" }, "Lifts, toilets and parking are on National Rail"), "."));
}
