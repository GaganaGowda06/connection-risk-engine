// Demo tickets: booked like any other but without paying, kept in this browser, and tied to their
// trains, so that a ticket says where its train is, what to do when it goes wrong and what is owed.
import { Problem, aheadLink, best, callRow, claimCard, dayName, followLink, get, go, h, hm, live, looking, main, maybe, mins, nowMs, percent, platform, reason, say, stateOf, stationField, store, timeOf, wakeNow } from "./app.js";
import { trackRecord } from "./more.js";
import { CARDS, cardOff, cardStop, voucherOff } from "./money.js";

const REFUND = "https://www.nationalrail.co.uk/help-and-assistance/compensation-and-refunds/";
const NOT_REAL = "Demo ticket. You can't travel with it, and no money was taken.";
const KINDS = { advance: ["Advance", "For the booked train only"], offpeak: ["Off-Peak", "Any train outside the busy times"], anytime: ["Anytime", "Any train that day"] };
const SEATS = { any: ["Any seat"], window: ["Window"], aisle: ["Aisle"], none: ["No seat needed"] };
const EXTRAS = { forward: "Facing forward", table: "At a table", quiet: "Quiet coach", power: "Power socket", toilet: "Near a toilet", luggage: "Near the luggage rack" };
const MOST = 20;

// what was asked for, in words
const seatWords = (w) => (!w ? null : w.place === "none" ? "No seat needed" : [w.place === "any" ? "Any seat" : `${SEATS[w.place][0]} seat`, ...w.extras.map((k) => EXTRAS[k].toLowerCase())].join(", "));

// made-up seats side by side, the first at the window or the aisle as asked. No train company is told.
function seatsFor(want, people, name) {
  if (!want || want.place === "none") return null;
  const n = [...name].reduce((k, c) => (k * 31 + c.charCodeAt(0)) >>> 0, 7);
  const order = want.place === "aisle" ? "BACD" : "ABCD"; // A and D are at the windows
  const row = 3 + ((n >>> 4) % 12);
  return `Coach ${"ABCDE"[n % 5]}, seat${people > 1 ? "s" : ""} ${Array.from({ length: people }, (_, i) => `${row + Math.floor(i / 4)}${order[i % 4]}`).join(", ")}`;
}

export const tickets = () => (store.get("tickets") || []).map((t) => (t.legs ? t : { // kept by an earlier version of this page
  ...t, ref: t.id, kind: "anytime", cls: "standard", adults: 1, children: 0, legs: legsOf(t.mine, t.from, t.to, t.dep, t.arr, t.ops) }));
const keep = (list) => store.set("tickets", list.length ? list.slice(0, MOST) : null);
const change = (id, what) => keep(tickets().map((t) => (t.id === id ? { ...t, ...what } : t)));
const pounds = (n) => `£${n.toFixed(2)}`;
const dayOf = (iso) => iso.slice(0, 10);
const day = (iso) => new Intl.DateTimeFormat("en-GB", { timeZone: "Europe/London", weekday: "short", day: "numeric", month: "short" }).format(new Date(iso));
const span = (n) => (n < 60 ? mins(n) : `${Math.floor(n / 60)} h${n % 60 ? ` ${n % 60} min` : ""}`);
const minutes = (a, z) => Math.round((Date.parse(z) - Date.parse(a)) / 60000);
const show = (...parts) => main.replaceChildren(...parts.flat(9).filter(Boolean));
// ---- days, and tickets with no train chosen yet

const today = () => new Intl.DateTimeFormat("en-CA", { timeZone: "Europe/London" }).format(new Date(nowMs()));
const addDays = (d, n) => new Date(Date.parse(`${d}T12:00:00Z`) + n * 864e5).toISOString().slice(0, 10);
function addMonths(d, n) { // the same date, or the last one of a shorter month
  const [y, m, dd] = d.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1 + n, Math.min(dd, new Date(Date.UTC(y, m + n, 0)).getUTCDate()), 12)).toISOString().slice(0, 10);
}
export const trips = () => tickets().filter((t) => !t.pass);
const openWords = (o) => (o.from === o.until ? `Any train on ${day(o.from)}` : `Any day until ${day(o.until)}`);
const tripWords = (t) => (t.open && t.open.from !== t.open.until ? "open return" : t.type);
const when = (t) => (t.dep ? Date.parse(t.dep) : Date.parse(`${t.open.until}T23:59:00Z`));

const query = (t) => ({ mine: t.mine, from: t.from.crs, to: t.to.crs });
const rides = (t) => t.legs.filter((x) => !x.how);
const people = (t) => [`${t.adults} adult${t.adults === 1 ? "" : "s"}`, t.children && `${t.children} child${t.children === 1 ? "" : "ren"}`].filter(Boolean).join(", ");

function legsOf(mine, from, to, dep, arr, ops = []) {
  const [a, z, hub] = mine.split("-");
  const leg = (rid, f, t, i) => ({ rid, from: f, to: t, dep: i ? null : dep, arr, operator: ops[i] || ops[0], bus: false, how: null });
  return z ? [leg(a, from, { crs: hub }, 0), leg(z, { crs: hub }, to, 1)] : [leg(a, from, to, 0)];
}

// one id for a journey the rest of the site can follow: a train, or two with one change between them
function mineOf(legs) {
  if (legs.some((x) => x.how || x.bus || !x.rid)) return null;
  if (legs.length === 1) return legs[0].rid;
  return legs.length === 2 && legs[0].to.crs === legs[1].from.crs ? `${legs[0].rid}-${legs[1].rid}-${legs[0].to.crs}` : null;
}

// what the chat is told about them
export function forChat() {
  const list = trips().filter((t) => t.mine || !t.dep).slice(0, 8);
  // the one being used now, or the next within 3 hours, is the one a question most likely means
  const on = list.filter((t) => t.mine && Date.parse(t.arr) + 45 * 60000 > nowMs() && Date.parse(t.dep) - nowMs() < 3 * 3600000).sort((a, b) => Date.parse(a.dep) - Date.parse(b.dep))[0];
  return list.map((t) => ({ mine: t.mine || null, from: t.from.crs, to: t.to.crs, dep: t.dep ? hm(t.dep) : null, type: t.type, price: t.price, ref: t.ref, part: t.part || null, current: t === on, ...(t.dep ? {} : { opens: t.open.from, until: t.open.until }) }));
}

// ---- money back

// whole pence, so that the chat and the page always give the same sum
export const owed = (c, t) => (c?.rule.share && t.price ? Math.round((Math.round(t.price * 100) * Math.round(c.rule.share[t.type] * 1000)) / 1000) / 100 : null);

// good news, bad news or not known yet, in a few words
export function verdict(c, t) {
  if (!c) return null;
  if (c.cancelled && c.late_min === null) return { tone: "stop", head: "Cancelled", text: `If you don't travel, the ticket seller refunds ${t.price ? `your ${pounds(t.price)}` : "the unused ticket"} with no fee.` };
  if (c.late_min === null) return { tone: "", head: "Not finished yet", text: "We'll check for a refund when it arrives." };
  const late = c.late_min ? `${mins(c.late_min)} late` : "On time";
  if (c.rule.share) return { tone: "go", head: t.price ? `You're eligible for ${pounds(owed(c, t))}` : "You're eligible for a refund", text: `${late}. ${c.rule.company} pays ${c.rule.share[t.type] * 100}% of a ${t.type}.`, claim: true };
  if (!c.rule.checked && c.late_min >= 15) return { tone: "care", head: "You may be eligible", text: `${late}. We haven't read ${c.rule.company}'s rules, so we can't give an amount.`, claim: true };
  return { tone: "soft", head: "Not eligible for a refund", text: `${late}. ${c.rule.checked ? `${c.rule.company} pays from ${c.rule.from_min} minutes.` : "Train companies pay from 15 or 30 minutes."}` };
}

// ---- the train behind a ticket

// a train that is no longer known is one thing, no answer at all is another
const known = (promise) => promise.catch((e) => { if (!(e instanceof Problem)) throw e; return e.code === 404 || e.code === 422 ? null : { down: true }; });
const isNear = (t) => !t.dep || Date.parse(t.dep) - nowMs() < 20 * 3600000;

// a ticket booked on an earlier day finds its trains once that day is loaded
async function attach(t) {
  if (rides(t).every((x) => x.rid) || !isNear(t)) return t;
  let loaded = false;
  const legs = await Promise.all(t.legs.map(async (x) => {
    if (x.how || x.rid) return x;
    const r = await known(get("ticket/find", { from: x.from.crs, to: x.to.crs, dep: x.dep, bus: x.bus }));
    loaded ||= !!r?.loaded;
    return r?.rid ? { ...x, rid: r.rid } : x;
  }));
  const now = { ...t, legs, mine: mineOf(legs), lost: loaded && legs.some((x) => !x.how && !x.rid) };
  change(t.id, { legs, mine: now.mine, lost: now.lost });
  return now;
}

// what is owed, counted from when the ticket was due to arrive, even after changing trains
async function claimFor(t, legs) {
  if (t.mine && !t.first) return maybe(get("claim", query(t)));
  const z = legs?.at(-1);
  if (!z) return null;
  const [due, toc] = t.first ? [t.first.arr, t.first.toc] : [t.arr, z.toc];
  const gone = legs.some((x) => x.cancelled);
  const at = z.arrival.actual;
  const late = at && !gone ? Math.max(0, Math.floor((Date.parse(at) - Date.parse(due)) / 60000)) : null;
  const rule = toc && await maybe(get("refund-rule", { toc, ...(late === null ? {} : { late }) }));
  return rule && { from: t.from.name, to: t.to.name, travel_day: dayOf(t.dep), planned_departure: t.dep, planned_arrival: due, actual_arrival: gone ? null : at, late_min: late, counted_on: "planned", cancelled: gone, p_15_late: null, trains: legs.map((x) => ({ operator: x.operator, toc: x.toc })), rule };
}

async function look(ticket) {
  if (!ticket.dep) return { t: ticket, legs: null, c: null, down: false };
  const t = await attach(ticket);
  const with_ = rides(t);
  const found = with_.every((x) => x.rid) ? await known(get("ticket", with_.map((x) => ["leg", `${x.rid}.${x.from.crs}.${x.to.crs}`]))) : null;
  const legs = found?.legs || null;
  const c = (await claimFor(t, legs)) || t.end || null;
  // the times of a day are dropped after a while, so how it ended is kept with the ticket
  if (c && (c.late_min !== null || c.cancelled) && JSON.stringify(c.late_min) + c.cancelled !== JSON.stringify(t.end?.late_min) + t.end?.cancelled) change(t.id, { end: { ...c, freshness: undefined } });
  return { t, legs, c, down: !!found?.down };
}
const isPast = ({ t, c }) => (!t.dep ? t.open.until < today() : (c && c.late_min !== null) || Date.parse(t.arr) + 3 * 3600000 < nowMs());
export const checked = (soon) => Promise.all(trips().filter((t) => !soon || isNear(t)).map(look));

// where somebody with this ticket is now, and what comes next
function status({ t, legs, c, down }) {
  if (!t.dep) return t.open.until < today() ? { tone: "soft", head: "Not used", text: `It was good until ${day(t.open.until)}.` } : { tone: "", head: openWords(t.open), text: "Choose your train back when you're ready." };
  if (c && c.late_min !== null) return { tone: c.late_min >= 5 ? "care" : "go", head: `Arrived${c.actual_arrival ? ` at ${hm(c.actual_arrival)}` : ""}`, text: c.late_min ? `${mins(c.late_min)} late.` : "On time." };
  if (down) return { tone: "care", head: `${hm(t.dep)} from ${t.from.name}`, text: "We can't reach the live times right now. This page keeps trying." };
  const wait = minutes(new Date(nowMs()).toISOString(), t.dep);
  if (!legs) {
    if (t.lost) return { tone: "care", head: "We can't find this train today", text: "The timetable may have changed since you booked. Check with National Rail before you leave." };
    if (wait > 0) { const n = Math.round((Date.parse(`${dayOf(t.dep)}T12:00:00Z`) - Date.parse(`${new Date(nowMs()).toISOString().slice(0, 10)}T12:00:00Z`)) / 864e5); return { tone: "", head: n < 1 ? `Today at ${hm(t.dep)}` : n === 1 ? `Tomorrow at ${hm(t.dep)}` : `In ${n} days`, text: `${dayName(dayOf(t.dep))}. Live times and the platform show here on the day.` }; }
    return { tone: "soft", head: "Finished", text: "We don't have this train's times any more." };
  }
  const gone = legs.find((x) => x.cancelled);
  if (gone) return { tone: "stop", head: `The ${hm(gone.departure.planned)} from ${gone.from.name} is cancelled`, text: "Choose another train below, or don't travel and get your money back.", gone };
  const over = (x) => x.arrival.actual || (x.bus && Date.parse(x.arrival.planned) < nowMs());
  const i = legs.findIndex((x) => !over(x));
  const x = legs[i < 0 ? legs.length - 1 : i];
  if (i < 0) return { tone: "", head: "Should have arrived", text: x.bus ? "Buses don't send live times." : "" };
  const left = x.departure.actual || (x.bus && Date.parse(x.departure.planned) < nowMs());
  if (!left) {
    const n = minutes(new Date(nowMs()).toISOString(), best(x.departure));
    const plat = x.bus ? "Buses don't send live times, so leave extra time." : platform(x.departure) ? `${platform(x.departure)}.` : "No platform yet.";
    const late = x.departure.late_min >= 1 || x.departure.status === "delayed_no_estimate";
    return { tone: late ? "care" : "go", head: `${i ? "Next: " : ""}${x.bus ? "Bus" : "Train"} leaves ${n > 0 ? `in ${span(n)}` : "now"}`, text: [x.bus ? "" : [stateOf(x.departure), ". "], plat], leg: x };
  }
  const next = x.stops.slice(1).find((s) => !s.arrival?.actual && (!x.bus || Date.parse((s.arrival || s.departure).planned) > nowMs())) || x.stops.at(-1);
  const at = next.arrival || next.departure;
  const late = x.arrival.late_min >= 5;
  return { tone: late ? "care" : "go", head: `On the way to ${x.to.name}`, text: [`Next stop ${next.name}, ${hm(best(at))}. `, x.bus ? "" : next.name === x.to.name ? "Get off there." : `Get off at ${x.to.name}, due ${hm(best(x.arrival))}.`], leg: x };
}
const says = (v) => v && h("div", { class: `verdict ${v.tone}` }, h("b", {}, v.head), h("span", {}, v.text));

// ---- on the first page

export function nextCard(list) {
  const x = list.filter((x) => !isPast(x)).sort((a, b) => when(a.t) - when(b.t))[0];
  if (!x) return null;
  const s = status(x);
  return h("a", { class: `following nextup ${s.tone}`, href: `#/ticket?id=${x.t.id}` }, h("span", { class: "small" }, `Your ticket: ${x.t.dep ? `${hm(x.t.dep)} ` : ""}${x.t.from.name} to ${x.t.to.name}`), h("b", {}, s.head), h("span", {}, s.text));
}
export const claimBanner = (list) => list.filter(({ t, c }) => verdict(c, t)?.claim).map(({ t, c }) => h("a", { class: "following owed", href: `#/ticket?id=${t.id}` }, h("b", {}, verdict(c, t).head), h("span", {}, `${hm(t.dep)} ${t.from.name} to ${t.to.name}, ${mins(c.late_min)} late`)));

// ---- booking: choose, check, done

const newRef = () => Array.from(crypto.getRandomValues(new Uint8Array(6)), (x) => "ABCDEFGHJKMNPQRSTUVWXYZ23456789"[x % 31]).join("");
const linkTo = (o) => `#/book?${new URLSearchParams(o)}`;
export const bookLink = (mine, from, to) => { const [a, z, hub] = mine.split("-"); return legsBook(z ? `${a}.${from}.${hub}~${z}.${hub}.${to}` : `${a}.${from}.${to}`); };
export const legsBook = (legs) => linkTo({ legs });
export const planBook = (from, to, on, id, way) => linkTo({ from, to, on, id, ...(way ? { way } : {}) });
export const hold = (j) => store.set("held", j);

// every kind of journey on the site, made into one shape
const shape = (legs, more = {}) => ({ from: legs[0].from, to: legs.at(-1).to, dep: legs[0].dep, arr: legs.at(-1).arr, legs, mine: mineOf(legs), ...more });
const fromPlan = (j, more) => shape(j.legs.map((x) => ({ rid: x.rid || null, from: x.from, to: x.to, dep: x.departure, arr: x.arrival, operator: x.operator, toc: x.toc, number: x.number, bus: x.bus, how: x.how, plat: x.platform })), { overtaken: j.overtaken, ...more });

async function journeyFor(q) {
  if (q.get("held")) { const j = store.get("held"); return j && fromPlan(j); }
  if (q.get("id")) {
    const ask = { from: q.get("from"), to: q.get("to"), on: q.get("on"), id: q.get("id"), ...(q.get("way") ? { way: q.get("way") } : {}) };
    const { journey: j } = await get("ahead/journey", ask);
    const notes = [];
    j.legs.forEach((x, i) => {
      if (x.wait_min !== null && x.needed_min !== null && !x.how && !j.legs[i + 1].how && x.wait_min - x.needed_min < 5) notes.push(["care", `Tight change at ${x.to.name}`, `You have ${mins(x.wait_min)} and the timetable allows ${mins(x.needed_min)}.`]);
      const r = x.record && trackRecord(x.record);
      if (r && r.tone !== "go") notes.push([r.tone, `The ${hm(x.departure)} is ${r.word.toLowerCase()}`, `${r.text}.`]);
    });
    return fromPlan(j, { plan: { on: ask.on, id: ask.id, ...(ask.way ? { way: ask.way } : {}) }, notes });
  }
  const { legs } = await get("ticket", (q.get("legs") || "").split("~").map((x) => ["leg", x]));
  const j = shape(legs.map((x) => ({ rid: x.rid, from: x.from, to: x.to, dep: x.departure.planned, arr: x.arrival.planned, operator: x.operator, toc: x.toc, number: x.number, bus: x.bus, how: null, plat: x.departure.platform })));
  const [w, ...trains] = await Promise.all([j.mine ? maybe(get("watch", query(j))) : null, ...legs.map((x) => (x.bus ? null : maybe(get(`train/${x.rid}`, { to: x.to.crs }))))]);
  j.notes = [];
  if (legs.at(-1).arrival.actual) j.notes.push(["", "This train has already arrived", "A real shop wouldn't sell it. Here you can, to see what a refund would be."]);
  else if (legs.some((x) => x.cancelled)) j.notes.push(["stop", "Cancelled", "Part of this journey is cancelled. You can still book it here to see what happens."]);
  else {
    if (legs[0].departure.actual) j.notes.push(["care", "This train has already left", "A real shop wouldn't sell it."]);
    const chance = w?.plan.chance_of_making_it;
    if (typeof chance === "number" && chance < 0.9) j.notes.push([chance < 0.4 ? "stop" : "care", `${percent(chance)} to make the change at ${w.plan.hub.name}`, "Look for an earlier first train if you can't be late."]);
    if (w?.alert?.code === "switch") j.notes.push(["care", "Another train should get you there sooner", "Go back to see it."]);
  }
  trains.forEach((t, i) => { const r = t?.record && trackRecord(t.record); if (r && r.tone !== "go") j.notes.push([r.tone, `The ${hm(legs[i].departure.planned)} is ${r.word.toLowerCase()}`, `${r.text}.`]); });
  return j;
}

const via = (t) => { const n = rides(t).length - 1; return n ? `${n} change${n > 1 ? "s" : ""}` : "Direct"; };
const openCard = (x) => h("section", { class: "card" }, h("p", { class: "small soft" }, "Coming back"), h("p", { class: "times" }, openWords(x.open)), h("p", {}, h("b", {}, `${x.from.name} to ${x.to.name}`)), h("p", { class: "small soft" }, "You choose the train later, on your ticket."));
const names = (t) => [...new Set(rides(t).map((x) => x.operator).filter(Boolean))].join(", then ");
const summary = (j, title) => h("section", { class: "card" }, title && h("p", { class: "small soft" }, title), h("p", { class: "times" }, `${hm(j.dep)} to ${hm(j.arr)}`), h("p", {}, h("b", {}, `${j.from.name} to ${j.to.name}`)), h("p", { class: "small soft" }, `${dayName(dayOf(j.dep))}. ${span(minutes(j.dep, j.arr))}, ${via(j).toLowerCase()}${rides(j).some((x) => x.bus) ? ", part by bus" : ""}. ${names(j)}`));

// trains home, from the live list for today and from the timetable for other days
async function waysBack(j, on, time) {
  const ask = { from: j.to.crs, to: j.from.crs };
  const s = await get("status");
  if (s.ahead && on >= s.ahead.first) return (await get("ahead", { ...ask, on, at: time })).journeys.slice(0, 8).map((x) => fromPlan(x, { plan: { on, id: x.id } }));
  const at = `${on}T${time}`;
  const [a, b] = await Promise.all([maybe(get("trains", { ...ask, at, limit: 6 })), maybe(get("changes", { ...ask, at }))]);
  const ends = { from: j.to, to: j.from };
  const direct = (a?.trains || []).filter((x) => x.departure.status !== "cancelled").map((x) => shape([{ ...ends, rid: x.rid, dep: x.departure.planned, arr: x.arrival.planned, operator: x.operator, toc: x.operator_code, number: x.number, bus: false, how: null }]));
  const two = (b?.changes || []).slice(0, 4).map((c) => shape([
    { from: ends.from, to: c.hub, rid: c.inbound_rid, dep: c.start.planned, arr: c.inbound.planned, bus: false, how: null }, { from: c.hub, to: ends.to, rid: c.outbound_rid, dep: c.outbound.planned, arr: c.finish.planned, bus: false, how: null }]));
  return [...direct, ...(direct.length ? [] : two)].slice(0, 6);
}

const field = (id, label, el) => h("div", {}, h("label", { for: id }, label), el);
const pick = (id, from, to, at) => { const el = h("select", { id }, Array.from({ length: to - from + 1 }, (_, i) => h("option", { value: from + i }, String(from + i)))); el.value = at; return el; };

// the price after a railcard and a voucher
function bill(full, card, code, who) {
  const stop = card ? cardStop(card, who) : null;
  const off = card && !stop ? cardOff(card, full, who) : 0;
  const v = voucherOff(code, full - off);
  return { full, card: card || null, stop, off, code: v?.code || null, less: v?.off || 0, badCode: !!code.trim() && !v, pay: Math.max(0.1, Math.round((full - off - (v?.off || 0)) * 100) / 100) };
}
const billRows = (m) => {
  const line = (k, v, c) => h("div", { class: c }, h("span", {}, k), h("span", {}, v));
  return [m.stop && h("p", { class: "care small" }, m.stop), m.off > 0 && line(CARDS[m.card].name, `-${pounds(m.off)}`), m.less > 0 && line(`Voucher ${m.code}`, `-${pounds(m.less)}`), (m.off > 0 || m.less > 0) && line("Demo price", pounds(m.pay), "total"), m.card && !m.stop && CARDS[m.card].note && h("p", { class: "small soft" }, CARDS[m.card].note)].filter(Boolean);
};

export async function bookPage(q) {
  document.title = "Book a demo ticket";
  const at = location.hash;
  show(h("h1", {}, "Choose your ticket"), h("p", { class: "soft" }, "Getting this train…"));
  let j = null;
  try { j = await journeyFor(q); } catch (e) { if (!(e instanceof Problem)) throw e; }
  if (location.hash !== at) return;
  if (!j) return show(h("h1", {}, "We can't find that train now"), h("a", { class: "button", href: "#/" }, "Search again"));
  const was = store.get("draft");
  const d = was?.at === at ? was : {}; // coming back from the next page keeps the answers
  const radio = (name, v, title, line, on) => h("label", { class: "kind" }, h("input", { type: "radio", name, value: v, checked: on }), h("span", {}, h("b", {}, title), line && h("span", { class: "small soft" }, line)));
  const adults = pick("adults", 1, 9, d.adults ?? 1), children = pick("children", 0, 9, d.children ?? 0);
  const price = h("input", { id: "price", type: "text", inputmode: "decimal", autocomplete: "off", maxlength: "7", value: d.price ? d.price.toFixed(2) : "50.00" });
  const wrong = h("p", { class: "stop small", role: "alert" });
  const last = addMonths(dayOf(j.dep), 1); // National Rail: the way back is good for a month
  const on = h("input", { id: "backday", type: "date", min: dayOf(j.arr), max: last, value: d.trip === "return" ? d.back.open.from : dayOf(j.arr) });
  const card = h("select", { id: "card" }, h("option", { value: "" }, "No railcard"), Object.entries(CARDS).map(([k, c]) => h("option", { value: k }, c.name)));
  card.value = (d.at ? d.card : store.get("railcard")) || "";
  const code = h("input", { id: "code", type: "text", autocomplete: "off", spellcheck: "false", maxlength: "12", placeholder: "Try DEMO10", value: d.code || "" });
  const sum = h("div", { class: "sum", "aria-live": "polite" });
  const extras = h("div", { class: "extras", hidden: d.seat?.place === "none" }, h("p", { class: "small" }, "Anything else? Choose as many as you like."), h("div", { class: "picks" }, Object.entries(EXTRAS).map(([k, name]) => h("label", { class: "kind" }, h("input", { type: "checkbox", name: "extra", value: k, checked: !!d.seat?.extras.includes(k) }), h("span", {}, name)))), h("p", { class: "small soft" }, "You'll get a made-up seat number. No seat is really held, and on some real trains you can't book one."));
  const oneDay = h("div", {}, field("backday", "Day you come back", on), h("p", { class: "small soft" }, "Take any train that day. You choose which one later, on your ticket."));
  const anyDay = h("p", { class: "small soft" }, `Come back any day until ${day(last)}. You choose the train later, on your ticket.`);
  const trip = () => form.elements.trip.value;
  const paidNow = () => { const x = price.value.trim().replace(/^£/, ""); return /^\d{1,4}(\.\d{1,2})?$/.test(x) && Number(x) > 0 && Number(x) <= 2000 ? Number(x) : null; };
  const who = () => ({ adults: Number(adults.value), children: Number(children.value), cls: form.elements.cls.value, dep: j.dep });
  const money = () => bill(paidNow(), card.value, code.value, who());
  // everything that depends on another answer
  const settle = () => {
    oneDay.hidden = trip() !== "return"; anyDay.hidden = trip() !== "open";
    const single = trip() === "single";
    const adv = form.querySelector("[name=kind][value=advance]");
    adv.closest("label").hidden = !single; noAdvance.hidden = single;
    if (!single && adv.checked) form.querySelector("[name=kind][value=offpeak]").checked = true;
    extras.hidden = form.elements.place?.value === "none";
    const m = paidNow() ? money() : null;
    sum.replaceChildren(...(m ? billRows(m) : []));
  };
  const noAdvance = h("p", { class: "small soft" }, "Advance tickets are for one booked train, so they're only sold as singles.");
  const form = h("form", { class: "book", novalidate: true, onchange: settle, oninput: settle, onsubmit: (e) => {
    e.preventDefault();
    wrong.textContent = "";
    if (!paidNow()) { wrong.textContent = "Type a price like 50 or 49.50, up to 2000."; return price.focus(); }
    const m = money();
    if (m.badCode) { wrong.textContent = "We don't know that voucher code. Try DEMO10, or leave it empty."; return code.focus(); }
    const t = trip();
    if (t === "return" && !(on.value >= on.min && on.value <= last)) { wrong.textContent = `Choose a day from ${day(on.min)} to ${day(last)}.`; return on.focus(); }
    const open = t === "single" ? null : t === "return" ? { from: on.value, until: on.value } : { from: dayOf(j.arr), until: last };
    store.set("railcard", card.value || null);
    store.set("draft", { at, j, trip: t, back: open && { from: j.to, to: j.from, dep: null, arr: null, legs: [], mine: null, open }, kind: form.elements.kind.value, cls: form.elements.cls.value, card: card.value, code: code.value.trim(), bill: m, seat: form.elements.place ? { place: form.elements.place.value, extras: form.elements.place.value === "none" ? [] : [...form.querySelectorAll("[name=extra]:checked")].map((x) => x.value) } : null, adults: Number(adults.value), children: Number(children.value), price: m.full });
    go("#/book/check");
  } },
  h("fieldset", {}, h("legend", {}, "Single or return"), h("div", { class: "picks tall" }, radio("trip", "single", "Single", "One way", !d.trip || d.trip === "single"), radio("trip", "return", "Return", "Come back on a day you choose", d.trip === "return"), radio("trip", "open", "Open return", "Come back any day within a month", d.trip === "open")), oneDay, anyDay),
  h("fieldset", {}, h("legend", {}, "Ticket type"), h("div", { class: "picks tall" }, Object.entries(KINDS).map(([k, [a, b]]) => radio("kind", k, a, b, (d.kind || "advance") === k))), noAdvance),
  h("fieldset", {}, h("legend", {}, "Class"), h("div", { class: "picks" }, radio("cls", "standard", "Standard", null, d.cls !== "first"), radio("cls", "first", "First", null, d.cls === "first"))),
  j.legs.some((x) => !x.how && !x.bus) && h("fieldset", { class: "seats" }, h("legend", {}, "Seat"), h("div", { class: "picks" }, Object.entries(SEATS).map(([k, [a]]) => radio("place", k, a, null, (d.seat?.place || "any") === k))), extras),
  h("div", { class: "pair" }, field("adults", "Adults", adults), field("children", "Children (5 to 15)", children)),
  field("card", "Railcard", card), field("code", "Voucher code (optional)", code),
  field("price", "Price before discounts, in pounds", price), h("p", { class: "small soft" }, "We don't have real fares, so this is a made-up price. Change it to anything. It's used to work out refunds."), sum, wrong,
  h("button", { type: "submit" }, "Continue"));
  show(h("h1", {}, "Choose your ticket"), summary(j), form);
  settle();
}

const clash = (a, b) => !!a.dep && !!b.dep && Date.parse(a.dep) < Date.parse(b.arr) && Date.parse(b.dep) < Date.parse(a.arr);

export function checkPage() {
  document.title = "Check your booking";
  const d = store.get("draft");
  if (!d?.bill) return show(h("h1", {}, "Nothing to check yet"), h("p", {}, "Choose a train first."), h("a", { class: "button", href: "#/" }, "Find a train"));
  const { j, back } = d;
  const notes = [...(j.notes || [])];
  if (j.overtaken) notes.push(["care", "A later train gets there first", "Go back to compare."]);
  if ([j, back].some((x) => x && rides(x).some((y) => y.bus))) notes.push(["care", "Part of this is by bus", "Buses replace trains here. Leave extra time."]);
  // people do buy the same ticket twice, and shops often won't refund the second
  for (const x of [j, back].filter(Boolean)) {
    const t = trips().find((t) => clash(t, x));
    if (t) notes.unshift(["stop", t.dep === x.dep && t.to.crs === x.to.crs ? "You already have this ticket" : "You already have a ticket at this time", `${hm(t.dep)} ${t.from.name} to ${t.to.name}, ${day(t.dep)}, booking ${t.ref}.`]);
  }
  const book = () => {
    const ref = newRef();
    const made = [j, back].filter(Boolean).map((x, i) => ({ id: i ? `${ref}-B` : ref, ref, part: back ? (i ? "back" : "out") : null, from: x.from, to: x.to, dep: x.dep, arr: x.arr, legs: x.legs.map((y, k) => (y.how || y.bus ? y : { ...y, seat: seatsFor(d.seat, d.adults + d.children, `${ref}${i}${k}`) })), mine: x.mine, seat: d.seat, plan: x.plan || null, open: x.open || null,
      type: back ? "return" : "single", kind: d.kind, cls: d.cls, adults: d.adults, children: d.children, price: d.bill.pay, card: d.bill.off ? d.bill.card : null }));
    keep([...made, ...tickets()]);
    store.set("draft", null); store.set("held", null);
    location.replace(`#/ticket?id=${ref}&new=1`); // so that Back doesn't book it again
  };
  const row = (k, v) => h("div", {}, h("dt", {}, k), h("dd", {}, v));
  show(h("h1", {}, "Check your booking"), summary(j, back && "Going out"), back && openCard(back),
    notes.length > 0 && [h("h2", {}, "Before you book"), notes.map(([tone, head, text]) => says({ tone, head, text }))],
    h("section", { class: "card" }, h("dl", { class: "facts" }, row("Ticket", `${KINDS[d.kind][0]} ${d.trip === "open" ? "open return" : d.trip}`), row("Valid on", KINDS[d.kind][1]), row("Class", d.cls === "first" ? "First" : "Standard"), d.seat && row("Seat", seatWords(d.seat)), row("Travelling", people(d)), d.bill.off > 0 && row("Railcard", `${CARDS[d.bill.card].name}, -${pounds(d.bill.off)}`), d.bill.less > 0 && row("Voucher", `${d.bill.code}, -${pounds(d.bill.less)}`), row("Demo price", pounds(d.bill.pay)), row("To pay", "Nothing"))),
    h("div", { class: "actions btns" }, h("button", { type: "button", onclick: book }, "Confirm demo booking"), h("a", { class: "button quiet", href: d.at }, "Change something")),
    h("p", { class: "small soft" }, "There's no payment step. This isn't a real ticket, so you can't travel with it."));
}

// ---- the ticket

// a pattern to look at, with DEMO across it. It holds nothing a ticket gate or scanner could read.
function pattern(id) {
  const el = h("canvas", { class: "code", width: "168", height: "168", role: "img", "aria-label": "Demo code, not a real ticket" });
  const g = el.getContext("2d");
  if (!g) return el;
  let s = [...id].reduce((n, c) => (n * 31 + c.charCodeAt(0)) >>> 0, 7);
  g.fillStyle = "#fff"; g.fillRect(0, 0, 168, 168); g.fillStyle = "#12262b";
  for (let y = 0; y < 19; y += 1) for (let x = 0; x < 19; x += 1) { s = (Math.imul(s, 1103515245) + 12345) >>> 0; if ((s >>> 16) & 1) g.fillRect(8 + x * 8, 8 + y * 8, 8, 8); }
  g.fillStyle = "#fff"; g.fillRect(0, 62, 168, 44); g.fillStyle = "#b3261e"; g.font = "800 38px system-ui, sans-serif"; g.textAlign = "center"; g.textBaseline = "middle"; g.fillText("DEMO", 84, 85);
  return el;
}

function stub(t, x, full) {
  const [a, z] = [x.legs?.[0], x.legs?.at(-1)];
  const end = z && !z.cancelled && best(z.arrival);
  const shift = (was, now) => (now && hm(now) !== hm(was) ? [h("b", { class: "was" }, hm(was)), " ", h("b", { class: "late" }, hm(now))] : h("b", {}, hm(was)));
  return h("div", { class: "stub" },
    h("div", { class: "stubtop" }, h("span", {}, "Demo ticket"), h("span", {}, `${KINDS[t.kind][0]} ${tripWords(t)}${t.part === "out" ? ", going out" : t.part === "back" ? ", coming back" : ""}`)),
    !t.dep ? h("div", { class: "ends" }, h("div", {}, h("b", {}, "Back"), h("span", {}, t.from.name)), h("div", {}, h("b", {}, "\u00a0"), h("span", {}, t.to.name)))
      : h("div", { class: "ends" }, h("div", {}, shift(t.dep, a && !a.cancelled && best(a.departure)), h("span", {}, t.from.name)), h("div", {}, shift(t.arr, end), h("span", {}, t.to.name))),
    full && h("div", { class: "codebox" }, pattern(t.id), h("div", {}, h("b", {}, people(t)), h("span", {}, t.cls === "first" ? "First class" : "Standard class"), h("span", {}, KINDS[t.kind][1]), rides(t).some((x) => x.number) && h("span", {}, "Train ", h("b", {}, rides(t).map((x) => x.number).filter(Boolean).join(", then "))), t.seat && !t.first && h("span", {}, seatWords(t.seat)), t.card && h("span", {}, `With ${CARDS[t.card].name}`), h("span", {}, "Booking ", h("b", {}, t.ref)))),
    h("div", { class: "stubfoot" }, h("span", {}, t.dep ? day(t.dep) : openWords(t.open)), t.dep && h("span", {}, via(t)), h("span", {}, t.price ? pounds(t.price) : "No price"), !full && h("span", {}, t.ref)));
}

let sure = null; // the ticket whose Cancel button was pressed once

// money back, shown only once the train is late or cancelled, with what it would come to
function lateHelp(t, late, rule) {
  if (!rule) return null;
  const v = verdict({ late_min: late, cancelled: false, rule }, t);
  const yes = v.claim;
  return h("section", { class: `card latehelp ${yes ? "go" : ""}` }, h("h2", {}, yes ? "You could get money back" : "Money back"),
    h("p", {}, `Running ${mins(late)} late. `, yes ? (rule.share ? [h("b", {}, t.price ? `If you arrive this late, you can claim ${pounds(owed({ rule }, t))}` : "If you arrive this late, you can claim"), `. ${rule.company} pays ${rule.share[t.type] * 100}% of a ${t.type}.`] : `You may be eligible. We haven't read ${rule.company}'s rules, so we can't give an amount.`)
      : rule.checked ? `${rule.company} pays from ${rule.from_min} minutes, so not yet.` : "Train companies pay from 15 or 30 minutes, so not yet."),
    yes && [h("p", { class: "small soft" }, `Send your claim after you arrive${rule.claim_within_days ? `, within ${rule.claim_within_days} days` : ""}. Keep your ticket.`),
      h("div", { class: "actions btns" }, rule.pages.map((p) => h("a", { class: "button quiet", href: p.url, target: "_blank", rel: "noopener noreferrer" }, `${p.name}'s claim form`)))]);
}

// other trains this ticket could change to
function swapList(t, o) {
  if (!o) return null;
  const list = [o.advice?.pick, ...o.others].filter((x, i, all) => x && !x.cancelled && all.findIndex((y) => y?.id === x.id) === i).slice(0, 4);
  const to = (x) => {
    const [a, z] = x.rids;
    const legs = x.hub ? [{ rid: a, from: t.from, to: x.hub, operator: x.operators[0] }, { rid: z, from: x.hub, to: t.to, operator: x.operators[1] || x.operators[0] }] : [{ rid: a, from: t.from, to: t.to, operator: x.operators[0] }];
    const first = t.open ? {} : t.first || { arr: t.arr, dep: t.dep, toc: rides(t).at(-1).toc };
    const full = legs.map((y, i) => ({ ...y, dep: i ? null : x.departure.planned, arr: x.arrival.planned, bus: false, how: null }));
    change(t.id, { legs: full, mine: mineOf(full), dep: x.departure.planned, arr: x.arrival.planned, first: first.toc ? first : null, plan: null, end: null, lost: false });
    say("Your ticket is now for the new train."); scrollTo(0, 0); wakeNow();
  };
  const gone = o.mine?.cancelled;
  const same = list.every((x) => x.ticket.text === list[0].ticket.text); // one rule for all is said once
  const body = list.length ? h("ul", { class: "nexts swaps" }, list.map((x) => h("li", {}, h("div", {}, h("b", {}, timeOf(x.departure)), ` arriving about ${hm(x.trip?.likely || best(x.arrival))}`, h("br"), h("span", { class: "small soft" }, x.operators.join(", then "), x.hub && `, changing at ${x.hub.name}`, platform(x.departure) && `, ${platform(x.departure).replace("Platform", "platform")}`), gone && !same && [h("br"), h("span", { class: "small" }, x.ticket.text)]), h("button", { type: "button", class: "plain small", "aria-label": `Change to the ${hm(x.departure.planned)}`, onclick: () => to(x) }, "Change to this"))))
    : h("p", {}, "We can't find another train in the next 2 hours. Ask station staff about other routes.");
  const rule = gone ? h("p", { class: "small soft" }, "From ", h("a", { href: o.ticket_rule.url, target: "_blank", rel: "noopener noreferrer" }, "National Rail's ticket rule"), " for cancelled trains.") : h("p", { class: "small soft" }, t.kind === "advance" ? "A real Advance ticket is normally for the booked train only, so you'd have to change it first." : t.kind === "offpeak" ? "A real Off-Peak ticket works on another train if it's outside the busy times." : "A real Anytime ticket works on any of these.");
  return gone ? h("section", { class: "card pick" }, h("h2", {}, "Take one of these instead"), same && list.length > 0 && h("p", {}, list[0].ticket.text), body, rule) : h("details", { class: "again" }, h("summary", {}, "Change to another train"), body, rule);
}

async function shareTrip(t, legs, b) {
  const z = legs?.at(-1);
  const text = `I'm on the ${hm(t.dep)} from ${t.from.name} to ${t.to.name}, due ${z ? hm(best(z.arrival)) : hm(t.arr)}${z?.arrival.late_min > 0 ? ` (${mins(z.arrival.late_min)} late)` : ""}.`;
  const url = z && !z.bus ? `${location.origin}/#/train/${z.rid}?${new URLSearchParams({ from: z.from.crs, to: z.to.crs })}` : null;
  try {
    if (navigator.share) await navigator.share({ text, ...(url ? { url } : {}) });
    else { await navigator.clipboard.writeText([text, url].filter(Boolean).join(" ")); b.textContent = "Copied"; say("Copied"); }
  } catch (e) { if (e.name !== "AbortError") b.textContent = "Your browser won't share this"; }
}

const seatLine = (seat) => seat && h("p", {}, h("b", {}, seat), h("span", { class: "small soft" }, " (demo seat)"));

function legCard(x, i, all, seat) {
  const seen = x.stops.findLastIndex((s) => s.arrival?.actual || s.departure?.actual);
  const next = all[i + 1];
  const gap = next && !x.cancelled && !next.cancelled && x.to.crs === next.from.crs && minutes(best(x.arrival), best(next.departure));
  return [h("section", { class: "card" }, h("h2", {}, `${hm(x.departure.planned)} ${x.bus ? "bus" : "train"} to ${x.to.name}`), h("p", { class: "small soft" }, x.operator, x.number && `, train ${x.number}`, x.headed !== x.to.name && `, going to ${x.headed}`, x.coaches && `, ${x.coaches} coaches`), seatLine(seat),
    h("p", {}, x.bus ? "Buses don't send live times." : [stateOf(x.departure), platform(x.departure) ? `. ${platform(x.departure)}` : x.departure.actual || x.cancelled ? "" : ". No platform yet", "."]), x.why && h("p", { class: "small" }, reason(x.why)),
    h("details", { class: "again", open: seen >= 0 && !x.arrival.actual }, h("summary", {}, `Track every stop (${x.stops.length})`), h("ol", { class: "calls" }, x.stops.map((s, k) => callRow(s, k === x.stops.length - 1, k === seen && !x.arrival.actual))))),
  gap !== undefined && gap !== false && h("p", { class: "waitat" }, h("b", {}, `Change at ${x.to.name}. `), gap >= 0 ? `${mins(gap)} between trains now.` : "The next one is due to leave before you get there.", platform(next.departure) && ` ${platform(next.departure)}.`)];
}

export async function ticketPage(q) {
  const id = q.get("id");
  const t0 = tickets().find((x) => x.id === id);
  document.title = t0 ? `${hm(t0.dep)} ${t0.from.name} to ${t0.to.name}` : "Ticket";
  if (!t0) return show(h("h1", {}, "That ticket isn't on this device"), h("p", {}, "Tickets are kept in the browser they were booked in."), h("a", { class: "button", href: "#/tickets" }, "Your tickets"));
  if (t0.pass) return passPage(t0);
  if (!t0.dep) return openPage(t0, q);
  if (t0.mine) looking(query(t0));
  await live(async () => {
    const x = await look(tickets().find((t) => t.id === id) || t0);
    const done = isPast(x), left = x.legs?.[0].departure.actual;
    const gone = x.legs?.some((y) => y.cancelled);
    const [o, w] = await Promise.all([x.t.mine && !done && (!left || gone) ? maybe(get("options", query(x.t))) : null, x.t.mine && !done && !gone ? maybe(get("watch", query(x.t))) : null]);
    const z = x.legs?.at(-1);
    const toc = z?.toc;
    // after changing trains the delay is counted from when they were first due
    const late = !z || done || gone || z.bus ? 0 : x.t.first ? Math.max(0, minutes(x.t.first.arr, best(z.arrival))) : z.arrival.late_min || 0;
    const rule = late >= 5 ? await maybe(get("refund-rule", { toc: x.t.first?.toc || toc, late })) : null;
    return { ...x, o, w, done, late, rule, sure: sure === id, minute: Math.floor(nowMs() / 60000) };
  }, ({ t, legs, c, down, o, w, done, late, rule, sure: asked }) => {
    const v = verdict(c, t);
    const other = tickets().find((x) => x.ref === t.ref && x.id !== t.id);
    const chance = w?.plan.chance_of_making_it;
    const share = h("button", { type: "button", class: "plain", onclick: () => shareTrip(t, legs, share) }, "Share my arrival time");
    return [q.get("new") && !t.first && h("div", { class: "booked", role: "status" }, h("b", {}, "You're booked"), h("span", {}, "Your demo ticket is saved here and in Tickets.")),
      h("h1", {}, `${t.from.name} to ${t.to.name}`),
      !v?.claim && says(status({ t, legs, c, down })),
      v && (done || v.claim) && says(v),
      v?.claim && h("div", { class: "actions btns" }, c.rule.pages.map((p) => h("a", { class: "button", href: p.url, target: "_blank", rel: "noopener noreferrer" }, `Claim from ${p.name}`))),
      t.first && !done && h("p", { class: "small soft" }, `Changed from the ${hm(t.first.dep)}. A refund is still counted from ${hm(t.first.arr)}, when you were first due.`, t.seat && t.seat.place !== "none" && " Your seat was for the first train."),
      stub(t, { legs }, true), h("p", { class: "small soft" }, NOT_REAL),
      !done && w?.trip?.likely && h("p", {}, h("b", {}, `Likely to arrive at ${hm(w.trip.likely)}`), w.trip.range80[1] && `, and by ${hm(w.trip.range80[1])} 9 times in 10`, "."),
      !done && typeof chance === "number" && h("p", {}, h("b", {}, `${percent(chance)} chance`), ` of making your change at ${w.plan.hub.name}.`),
      rule && lateHelp(t, late, rule),
      legs?.some((x) => x.cancelled) && [swapList(t, o), !done && h("section", { class: "card" }, h("h2", {}, "Not travelling?"), h("p", {}, `Whoever sold you the ticket gives back ${t.price ? `your ${pounds(t.price)}` : "what you paid"}, with no fee. If you take another train and arrive late, claim for the delay instead.`), h("p", { class: "small" }, h("a", { href: REFUND, target: "_blank", rel: "noopener noreferrer" }, "National Rail's refund rule")))],
      h("div", { class: "actions btns" }, t.mine && !done && !legs?.some((x) => x.cancelled) && h("a", { class: "button", href: followLink(t.mine, t.from.crs, t.to.crs) }, "Follow and get alerts"),
        !done && share, t.mine && h("a", { class: "button quiet", href: "#/ask" }, "Ask about this ticket"),
        t.plan && !legs && h("a", { class: "button quiet", href: `/api/ahead/journey.ics?${new URLSearchParams({ from: t.from.crs, to: t.to.crs, ...t.plan })}`, download: "journey.ics" }, "Add to calendar"),
        other && h("a", { class: "button quiet", href: `#/ticket?id=${other.id}` }, other.part === "back" ? "See the ticket back" : "See the ticket out")),
      legs ? legs.map((x, i) => legCard(x, i, legs, rides(t)[i]?.seat)) : !done && t.legs.length > 0 && h("section", { class: "card" }, h("h2", {}, "Your journey"), h("ul", { class: "legs2 plain" }, t.legs.map((x) => h("li", {}, h("b", {}, `${hm(x.dep)} to ${hm(x.arr)} `), x.how ? `${x.how[0].toUpperCase()}${x.how.slice(1)} to ${x.to.name}` : `${x.bus ? "Bus" : "Train"} to ${x.to.name}, ${x.operator}${x.number ? `, train ${x.number}` : ""}`, seatLine(x.seat)))), t.plan && h("p", {}, h("a", { href: `#/plan?${new URLSearchParams({ from: t.from.crs, to: t.to.crs, ...t.plan })}` }, "See every stop"))),
      !legs?.some((x) => x.cancelled) && !done && swapList(t, o),
      v?.claim && claimCard(c, t),
      t.open && !done && !legs?.[0].departure.actual && h("button", { type: "button", class: "plain", onclick: () => { change(t.id, { legs: [], mine: null, dep: null, arr: null, plan: null, end: null, first: null, lost: false }); go(`#/ticket?id=${t.id}`); } }, "Choose a different train back"),
      !other && !done && t.type === "single" && t.plan && h("p", {}, h("a", { href: aheadLink(t.to.crs, t.from.crs, t.plan.on, hm(t.arr)) }, "Find a train back")),
      asked ? h("section", { class: "card warn" }, h("h2", {}, "Cancel this booking?"), h("p", {}, "It's removed from this device. Nothing was paid, so there's nothing to refund."), h("div", { class: "actions btns" }, h("button", { type: "button", onclick: () => { sure = null; keep(tickets().filter((x) => x.id !== t.id)); go("#/tickets"); } }, "Yes, cancel it"), h("button", { type: "button", class: "plain", onclick: () => { sure = null; wakeNow(); } }, "Keep it")))
        : h("button", { type: "button", class: "plain", onclick: () => { sure = id; wakeNow(); } }, done ? "Remove this ticket" : "Cancel this booking")];
  });
}

const cancelBox = (t, words) => {
  const box = h("div", {});
  const ask = () => box.replaceChildren(h("section", { class: "card warn" }, h("h2", {}, "Cancel this booking?"), h("p", {}, "It's removed from this device. Nothing was paid, so there's nothing to refund."), h("div", { class: "actions btns" }, h("button", { type: "button", onclick: () => { keep(tickets().filter((x) => x.id !== t.id)); go("#/tickets"); } }, "Yes, cancel it"), h("button", { type: "button", class: "plain", onclick: shut }, "Keep it"))));
  const shut = () => box.replaceChildren(h("button", { type: "button", class: "plain", onclick: ask }, words));
  shut();
  return box;
};

// a way back with no train chosen: pick one, now or whenever they're ready
async function openPage(t, q) {
  const { from, until } = t.open;
  const first = from > today() ? from : today();
  // nobody can leave before they get there
  const other = trips().find((x) => x.ref === t.ref && x.id !== t.id);
  const there = other?.arr && dayOf(other.arr) === first && Date.parse(other.arr) > nowMs() ? hm(other.arr) : "";
  const over = until < today();
  document.title = `Back from ${t.from.name}`;
  looking({ from: t.from.crs, to: t.to.crs });
  const on = h("input", { id: "homeday", type: "date", min: first, max: until, value: first });
  const at = h("input", { id: "hometime", type: "time", value: there });
  const list = h("div", { "aria-live": "polite" });
  let asked = 0;
  const take = (x) => {
    change(t.id, { legs: x.legs.map((y, k) => (y.how || y.bus ? y : { ...y, seat: seatsFor(t.seat, t.adults + t.children, `${t.ref}1${k}`) })), mine: x.mine, dep: x.dep, arr: x.arr, plan: x.plan || null });
    say("That's your train back."); go(`#/ticket?id=${t.id}`); scrollTo(0, 0);
  };
  const find = async () => {
    const mine = ++asked;
    if (!(on.value >= first && on.value <= until)) return list.replaceChildren(h("p", { class: "care" }, `Your ticket is good from ${day(first)} to ${day(until)}.`));
    list.replaceChildren(h("p", { class: "soft" }, "Finding trains…"));
    let found = null;
    try { found = await waysBack({ from: t.to, to: t.from }, on.value, at.value || (on.value === today() ? hm(new Date(nowMs()).toISOString()) : "06:00")); } catch (e) { if (!(e instanceof Problem)) throw e; }
    if (mine !== asked) return;
    list.replaceChildren(found?.length ? h("ul", { class: "nexts swaps" }, found.map((x) => h("li", {}, h("div", {}, h("b", {}, `${hm(x.dep)} to ${hm(x.arr)}`), h("br"), h("span", { class: "small soft" }, `${span(minutes(x.dep, x.arr))}, ${via(x).toLowerCase()}${names(x) ? `. ${names(x)}` : ""}${rides(x)[0].number ? `, train ${rides(x)[0].number}` : ""}`)), h("button", { type: "button", class: "plain small", "aria-label": `Take the ${hm(x.dep)}`, onclick: () => take(x) }, "Take this")))) : h("p", { class: "note" }, found ? "We found no trains then. Try another day or time." : "We can't show trains for that day here. Try a day closer to now."));
  };
  on.addEventListener("change", find); at.addEventListener("change", find);
  show(h("h1", {}, `${t.from.name} to ${t.to.name}`), says(status({ t })), stub(t, {}, true), h("p", { class: "small soft" }, NOT_REAL),
    !over && h("section", { class: "card" }, h("h2", {}, "Choose your train back"), h("p", { class: "small soft" }, t.kind === "offpeak" ? "Off-Peak tickets are good outside the busy times. A real ticket says which trains." : "Your Anytime ticket is good on any of these."), h("div", { class: "pair" }, field("homeday", "Day", on), field("hometime", "Leaving after", at)), list),
    h("div", { class: "actions btns" }, h("a", { class: "button quiet", href: "#/ask" }, "Ask about this ticket"), other && h("a", { class: "button quiet", href: `#/ticket?id=${other.id}` }, "See the ticket out")),
    cancelBox(t, over ? "Remove this ticket" : "Cancel this booking"));
  if (!over) find();
}

// ---- season and flexi tickets

const PASSES = {
  flexi: { name: "Flexi season", line: "Any 8 days in 28", ends: (d) => addDays(d, 27), days: 8, price: 180 },
  week: { name: "7 day season", line: "Every day for a week", ends: (d) => addDays(d, 6), price: 120 },
  month: { name: "Monthly season", line: "Every day for a month", ends: (d) => addDays(addMonths(d, 1), -1), price: 460 },
  year: { name: "Annual season", line: "Every day for a year", ends: (d) => addDays(addMonths(d, 12), -1), price: 4800 },
};
const daysLeft = (t) => PASSES[t.pass.kind].days - t.pass.used.length;
function passState(t) {
  const { from, until, kind, used } = t.pass, now = today();
  if (until < now) return { tone: "soft", head: "Finished", text: `It ended on ${day(until)}.` };
  if (from > now) return { tone: "", head: `Starts ${day(from)}`, text: `Good until ${day(until)}.` };
  if (kind === "flexi") return used.includes(now) ? { tone: "go", head: "Ready to travel today", text: `${daysLeft(t)} of 8 days left, until ${day(until)}.` } : { tone: daysLeft(t) ? "" : "care", head: daysLeft(t) ? `${daysLeft(t)} of 8 days left` : "All 8 days used", text: daysLeft(t) ? `Start a day before you get on. Use them by ${day(until)}.` : `It ends on ${day(until)}.` };
  return { tone: "go", head: "Ready to travel today", text: `Good every day until ${day(until)}.` };
}
const passStub = (t, full) => h("div", { class: "stub" }, h("div", { class: "stubtop" }, h("span", {}, "Demo ticket"), h("span", {}, PASSES[t.pass.kind].name)),
  h("div", { class: "ends" }, h("div", {}, h("b", {}, "Between"), h("span", {}, t.from.name)), h("div", {}, h("b", {}, "and"), h("span", {}, t.to.name))),
  full && h("div", { class: "codebox" }, pattern(t.id), h("div", {}, h("b", {}, "1 person"), h("span", {}, t.cls === "first" ? "First class" : "Standard class"), h("span", {}, PASSES[t.pass.kind].line), t.card && h("span", {}, `With ${CARDS[t.card].name}`), h("span", {}, "Booking ", h("b", {}, t.ref)))),
  h("div", { class: "stubfoot" }, h("span", {}, `${day(t.pass.from)} to ${day(t.pass.until)}`), h("span", {}, pounds(t.price)), !full && h("span", {}, t.ref)));

function passPage(t0) {
  const t = tickets().find((x) => x.id === t0.id);
  const now = today(), p = t.pass;
  document.title = PASSES[p.kind].name;
  const live_ = p.from <= now && p.until >= now;
  const can = p.kind === "flexi" && live_ && !p.used.includes(now) && daysLeft(t) > 0;
  show(h("h1", {}, PASSES[p.kind].name), says(passState(t)), stubOf(t), h("p", { class: "small soft" }, NOT_REAL),
    can && h("button", { type: "button", onclick: () => { change(t.id, { pass: { ...p, used: [...p.used, now] } }); say("Today is started"); passPage(t); } }, "Start a day today"),
    p.kind === "flexi" && p.used.length > 0 && h("section", { class: "card" }, h("h2", {}, "Days used"), h("p", {}, p.used.map(day).join(", ")), p.used.includes(now) && h("button", { type: "button", class: "plain small", onclick: () => { change(t.id, { pass: { ...p, used: p.used.filter((x) => x !== now) } }); passPage(t); } }, "Undo today")),
    p.until >= now && h("div", { class: "actions btns" }, h("a", { class: "button quiet", href: `#/search?${new URLSearchParams({ from: t.from.crs, to: t.to.crs })}` }, `Trains to ${t.to.name}`), h("a", { class: "button quiet", href: `#/search?${new URLSearchParams({ from: t.to.crs, to: t.from.crs })}` }, `Trains to ${t.from.name}`)),
    h("p", { class: "small soft" }, "Delay money on a season ticket is worked out differently, so we don't give an amount. ", h("a", { href: REFUND, target: "_blank", rel: "noopener noreferrer" }, "National Rail explains it"), "."),
    cancelBox(t, "Cancel this ticket"));
}
const stubOf = (t) => passStub(t, true);

export function seasonPage(q) {
  document.title = "Season and flexi tickets";
  const recent = store.get("recent")?.[0];
  const a = stationField("sfrom", "From", recent?.from), b = stationField("sto", "To", recent?.to);
  const start = h("input", { id: "start", type: "date", min: today(), max: addDays(today(), 60), value: today() });
  const price = h("input", { id: "price", type: "text", inputmode: "decimal", autocomplete: "off", maxlength: "7", value: "180.00" });
  const saver = h("input", { type: "checkbox", id: "saver", checked: store.get("railcard") === "saver" });
  const wrong = h("p", { class: "stop small", role: "alert" });
  const until = h("p", { class: "small", "aria-live": "polite" });
  const sum = h("div", { class: "sum", "aria-live": "polite" });
  const radio = (name, v, title, line, on) => h("label", { class: "kind" }, h("input", { type: "radio", name, value: v, checked: on }), h("span", {}, h("b", {}, title), line && h("span", { class: "small soft" }, line)));
  const paid = () => { const x = price.value.trim().replace(/^£/, ""); return /^\d{1,5}(\.\d{1,2})?$/.test(x) && Number(x) > 0 ? Number(x) : null; };
  const pays = () => Math.max(0.1, Math.round(paid() * (saver.checked ? 50 : 100)) / 100);
  const settle = (e) => {
    const k = form.elements.pass.value;
    if (e?.target.name === "pass") price.value = PASSES[k].price.toFixed(2);
    cls.hidden = k === "flexi"; noFirst.hidden = k !== "flexi";
    until.textContent = start.value ? `Good until ${day(PASSES[k].ends(start.value))}.` : "";
    sum.replaceChildren(...(saver.checked && paid() ? [h("div", {}, h("span", {}, "16-17 Saver"), h("span", {}, `-${pounds(paid() - pays())}`)), h("div", { class: "total" }, h("span", {}, "Demo price"), h("span", {}, pounds(pays())))] : []));
  };
  const cls = h("fieldset", { hidden: true }, h("legend", {}, "Class"), h("div", { class: "picks" }, radio("cls", "standard", "Standard", null, true), radio("cls", "first", "First", null, false)));
  const noFirst = h("p", { class: "small soft" }, "Flexi tickets are Standard class only, and aren't sold for journeys wholly inside London zones 1 to 6.");
  const form = h("form", { class: "book", novalidate: true, onchange: settle, oninput: (e) => e.target === price && settle(), onsubmit: async (e) => {
    e.preventDefault();
    wrong.textContent = "";
    let s, z;
    try { s = await a.settle(); z = await b.settle(); } catch (x) { wrong.textContent = x.message; return; }
    if (!s) return a.input.focus();
    if (!z) return b.input.focus();
    if (s.crs === z.crs) { b.error("Choose a different station from where you start."); return b.input.focus(); }
    if (!(start.value >= start.min && start.value <= start.max)) { wrong.textContent = "Choose a start day in the next 60 days."; return start.focus(); }
    if (!paid()) { wrong.textContent = "Type a price like 180 or 179.50."; return price.focus(); }
    const kind = form.elements.pass.value, ref = newRef();
    keep([{ id: ref, ref, pass: { kind, from: start.value, until: PASSES[kind].ends(start.value), used: [] }, from: s, to: z, dep: null, arr: null, legs: [], mine: null, type: "season", cls: kind === "flexi" ? "standard" : form.elements.cls.value, card: saver.checked ? "saver" : null, price: pays() }, ...tickets()]);
    location.replace(`#/ticket?id=${ref}`);
  } }, a.el, b.el,
  h("fieldset", {}, h("legend", {}, "Ticket"), h("div", { class: "picks tall" }, Object.entries(PASSES).map(([k, x], i) => radio("pass", k, x.name, x.line, !i))), noFirst), cls,
  field("start", "Starts on", start), until,
  h("label", { class: "kind", for: "saver" }, saver, h("span", {}, h("b", {}, "I have a 16-17 Saver"), h("span", { class: "small soft" }, "Half price. Most other railcards don't work on season tickets."))),
  field("price", "Price before discounts, in pounds", price), h("p", { class: "small soft" }, "We don't have real fares, so this is a made-up price."), sum, wrong,
  h("button", { type: "submit" }, "Confirm demo booking"), h("p", { class: "small soft" }, "There's no payment step. This isn't a real ticket, so you can't travel with it."));
  show(h("h1", {}, "Season and flexi tickets"), h("p", {}, "For the same journey again and again."), form);
  settle();
}

export async function ticketsPage(q) {
  document.title = "Tickets";
  const past = q?.get("past") === "1";
  await live(async () => ({ all: await checked(), late: past ? null : await maybe(get("ran-late")), minute: Math.floor(nowMs() / 60000) }), ({ all, late }) => {
    const mine = all.filter((x) => isPast(x) === past).sort((a, b) => (past ? -1 : 1) * (when(a.t) - when(b.t)));
    const passesOf = (p) => tickets().filter((t) => t.pass && (t.pass.until < today()) === p);
    const passes = passesOf(past);
    const count = (p) => all.filter((x) => isPast(x) === p).length + passesOf(p).length;
    return [h("h1", {}, "Tickets"),
      h("nav", { class: "views", "aria-label": "Tickets" }, [["", "Upcoming", false], ["?past=1", "Past", true]].map(([p, name, is]) => h("a", { href: `#/tickets${p}`, "aria-current": is === past && "page" }, `${name}${count(is) ? ` (${count(is)})` : ""}`))),
      passes.length > 0 && h("ul", { class: "ticketlist" }, passes.map((t) => h("li", {}, h("a", { href: `#/ticket?id=${t.id}` }, passStub(t), says(passState(t)))))),
      mine.length ? h("ul", { class: "ticketlist" }, mine.map((x) => { const v = verdict(x.c, x.t); return h("li", {}, h("a", { href: `#/ticket?id=${x.t.id}` }, stub(x.t, x), says(past ? v || status(x) : status(x)))); }))
        : !passes.length && h("section", { class: "card" }, h("h2", {}, past ? "No past tickets" : "No tickets yet"), h("p", {}, past ? "Tickets move here when the journey ends, with any refund you can claim." : "Find a train, open it and press Book demo ticket. There's nothing to pay."), !past && h("a", { class: "button", href: "#/" }, "Find a train")),
      !past && h("p", {}, h("a", { class: "button quiet", href: "#/season" }, "Get a season or flexi ticket")),
      late?.trains.length > 0 && [h("h2", {}, "Try a real late train"), h("p", { class: "soft" }, "These trains really did arrive late. Book one and see what you'd get back."),
        h("ul", { class: "links rich" }, late.trains.map((x) => h("li", {}, h("a", { href: bookLink(x.mine, x.from.crs, x.to.crs) },
          h("b", {}, `${hm(x.departure)} ${x.from.name} to ${x.to.name}`), h("span", { class: "small" }, h("span", { class: "late" }, `${mins(x.late_min)} late`), h("span", { class: "soft" }, `, ${x.operator}`))))))],
      h("p", { class: "small soft" }, "Demo tickets are kept on this device only. You can't travel with them.")];
  });
}
