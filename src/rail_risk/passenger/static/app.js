// The pages. Everything shown comes from /api; text is only ever set as text, never as HTML.
import * as E from "./extra.js";
import * as X from "./more.js";
import * as T from "./tickets.js";

const REFRESH_MS = 20000;
export const main = document.getElementById("main");
const modeBar = document.getElementById("mode");
const alertBar = document.getElementById("alert");
let clock = null; // {at: epoch ms the server gave, got: performance.now()}
let timer = 0;
let wake = null; // refreshes the page on show at once
let turn = 0; // a page that has been left must not draw over the next one

export function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "value") el.value = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  el.append(...kids.flat(9).filter((x) => x !== null && x !== undefined && x !== false));
  return el;
}

// line drawings, one path each
const LINES = {
  plan: "M11 4a7 7 0 1 0 0 14a7 7 0 0 0 0-14M20.5 20.5l-4.6-4.6", board: "M4 4.5h16v11.5H4zM8 8.5h8M8 12h5M12 16v4M8.5 20h7",
  save: "M6 4h12v16l-6-4.5L6 20z", net: "M4 13h4l2.5-7 4 12 2.5-5h3", ask: "M4 5h16v11h-9.5L6 20v-4H4z",
  back: "M15 5l-7 7 7 7", ticket: "M3 7h18v3.5a1.5 1.5 0 0 0 0 3V17H3v-3.5a1.5 1.5 0 0 0 0-3zM14 7v2M14 11v2M14 15v2", share: "M12 15V4M8 8l4-4 4 4M5 13v7h14v-7", send: "M12 19V5M6 11l6-6 6 6", swap: "M8 4v15M4.5 15.5L8 19l3.5-3.5M16 20V5M12.5 8.5L16 5l3.5 3.5",
  home: "M4 11l8-7 8 7M6.5 9v11h11V9M10 20v-6h4v6", help: "M12 3a9 9 0 1 0 0 18a9 9 0 0 0 0-18M9.5 9.5a2.5 2.5 0 1 1 3.5 2.3c-.7.3-1 .8-1 1.7M12 16.6v.1", set: "M4 7h9M17 7h3M15 5v4M4 12h3M11 12h9M9 10v4M4 17h9M17 17h3M15 15v4",
  near: "M12 2.5v4M12 17.5v4M2.5 12h4M17.5 12h4M12 7a5 5 0 1 0 0 10a5 5 0 0 0 0-10",
};
export function icon(name) {
  const NS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(NS, "svg");
  for (const [k, v] of Object.entries({ viewBox: "0 0 24 24", "aria-hidden": "true", class: "icon" })) svg.setAttribute(k, v);
  const path = document.createElementNS(NS, "path");
  path.setAttribute("d", LINES[name]);
  svg.append(path);
  return svg;
}

export class Problem extends Error {}

// what the extra time at a change makes a difference to. A claim goes by the official time
const WITH_EXTRA = new Set(["change", "changes", "more-ways", "options", "by", "watch", "last", "ahead", "ahead/journey"]);

export async function get(path, params = {}) {
  if (WITH_EXTRA.has(path) && E.extraMin()) params = { ...params, extra: E.extraMin() };
  const q = new URLSearchParams((Array.isArray(params) ? params : Object.entries(params)).filter(([, v]) => v || v === 0));
  let r;
  try {
    r = await fetch(`/api/${path}?${q}`, { signal: AbortSignal.timeout(15000) });
  } catch {
    throw new Problem("We can't reach the train data. Check your connection and try again.");
  }
  const body = await r.json().catch(() => ({}));
  if (!r.ok) {
    throw Object.assign(new Problem(typeof body.detail === "string" ? body.detail : "Something in that link isn't right. Start a new search."), { code: r.status });
  }
  const f = body.freshness || (path === "status" ? body : null);
  if (f) showMode(f, r.headers.get("X-Saved-Copy"));
  return body;
}

function showMode(f, kept) {
  // an answer kept from earlier must not turn the clock back
  if (!kept || !clock) clock = { at: Date.parse(f.now), got: performance.now() };
  modeBar.hidden = f.mode === "live";
  document.querySelectorAll(".credit").forEach((x) => { x.hidden = !!f.made_up; }); // made-up trains come from nobody
  modeBar.dataset.label = f.label || "";
  tick();
  const gaps = f.partial && !f.filled; // filled from the timetable, each of those trains says so itself
  alertBar.hidden = !f.stale && !kept && !gaps;
  if (kept) alertBar.textContent = `No signal. These are the times we had at ${hm(f.now)}.`;
  else if (f.stale) alertBar.textContent = `Times may be out of date: ${f.stale_reason}.`;
  else if (gaps) alertBar.textContent = "Some of today's trains are missing. The full list comes in overnight.";
}

export const nowMs = () => (clock ? clock.at + performance.now() - clock.got : Date.now());
const ukTime = new Intl.DateTimeFormat("en-GB", { timeZone: "Europe/London", hour: "2-digit", minute: "2-digit" });
const ukDay = new Intl.DateTimeFormat("en-CA", { timeZone: "Europe/London", year: "numeric", month: "2-digit", day: "2-digit" });
export const hm = (iso) => (iso ? ukTime.format(new Date(iso)) : "");
export const mins = (n) => `${n} minute${Math.abs(n) === 1 ? "" : "s"}`;

function tick() {
  if (!modeBar.hidden && clock) modeBar.textContent = `${modeBar.dataset.label} The time is ${ukTime.format(nowMs())}.`;
}
setInterval(tick, 1000);

// ---- chance: four bands, like the four aspects of a railway signal

function band(chance) {
  const p = Math.round(chance * 100) / 100; // the number on the page decides the colour
  if (p >= 0.9) return { word: "You should make it", tone: "go", lamps: ["", "", "go"] };
  if (p >= 0.7) return { word: "You'll probably make it", tone: "care", lamps: ["care", "", "care"] };
  if (p >= 0.4) return { word: "It could go either way", tone: "care", lamps: ["", "care", ""] };
  return { word: "You'll probably miss it", tone: "stop", lamps: ["stop", "", ""] };
}
export const percent = (p) => (p > 0.99 ? ">99%" : p < 0.01 ? "<1%" : `${Math.round(p * 100)}%`);
const signal = (lamps) => h("span", { class: "signal", "aria-hidden": "true" }, lamps.map((l) => h("i", { class: l && `on-${l}` })));

export function chanceChip(c) {
  if (c.chance_of_making_it === null) {
    const text = c.first_score_at ? `Chance from ${hm(c.first_score_at)}` : c.why_none;
    return h("span", { class: "chance none" }, text);
  }
  const b = band(c.chance_of_making_it);
  return h("span", { class: "chance" },
    h("span", {}, h("b", { class: b.tone }, percent(c.chance_of_making_it)), h("span", { class: "small soft" }, "to make it")),
    signal(b.lamps));
}

// ---- one side of a stop

export const best = (s) => s.actual || s.expected || s.planned;
const moved = (s) => hm(best(s)) !== hm(s.planned);
const heard = (text) => h("span", { class: "sr" }, text);
export const timeOf = (s) => (moved(s) ? [heard("planned "), h("span", { class: "was" }, hm(s.planned)), heard(", now"), " ", hm(best(s))]
  : s.status === "cancelled" ? [heard("cancelled "), hm(s.planned)] : hm(s.planned));
export const say = (text) => { const el = document.getElementById("say"); if (el.textContent !== text) el.textContent = text; };

export function stateOf(s) {
  if (s.status === "cancelled") return h("span", { class: "stop" }, "Cancelled");
  if (s.status === "delayed_no_estimate") return h("span", { class: "late" }, "Delayed, no new time yet");
  const verb = { arrived: "Arrived", departed: "Left", expected: "Expected", scheduled: "" }[s.status];
  if (!verb) return h("span", {}, s.timetable_only ? "Timetable only" : "No live update yet");
  if (s.late_min > 0) return h("span", { class: "late" }, `${verb} ${hm(best(s))}, ${mins(s.late_min)} late`);
  if (s.late_min < 0) return h("span", {}, `${verb} ${hm(best(s))}, ${mins(-s.late_min)} early`);
  return h("span", {}, s.status === "expected" ? "Expected on time" : `${verb} on time`);
}
export const shortState = (s) => (["departed", "expected"].includes(s.status) && s.late_min > 0
  ? h("span", { class: "late" }, `${s.status === "departed" ? "Left" : "Running"} ${s.late_min} min late`) : stateOf(s));
export const platform = (s) => (s.platform && s.status !== "cancelled" ? `Platform ${s.platform}` : null);
// the platform, or the one it usually has until that is known
const usualPlat = (s) => (!s.platform && s.usual_platform && !["cancelled", "departed", "arrived"].includes(s.status) ? s.usual_platform : null);
export function platBadge(s, short) {
  const u = usualPlat(s);
  if (platform(s)) return h("span", { class: "plat" }, short ? platform(s).replace("Platform ", "Plat ") : platform(s));
  return u && h("span", { class: "plat maybe", title: `Not given yet. It used platform ${u.platform} on ${u.used} of the last ${u.days} days we have.` }, `Usually ${short ? "plat" : "platform"} ${u.platform}`);
}
const platWords = (s) => (platform(s) ? `. ${platform(s)}.` : usualPlat(s) ? `. No platform yet. It's usually platform ${s.usual_platform.platform} (${s.usual_platform.used} of ${s.usual_platform.days} days), so check the boards.` : ". No platform yet.");

// ---- station box with suggestions

export function stationField(id, label, start, chosen) {
  let picked = start || null;
  let items = [];
  let active = -1;
  let wait = 0;
  let asked = 0;
  const err = h("p", { class: "err", id: `${id}-err`, hidden: true });
  const list = h("ul", { class: "options", role: "listbox", id: `${id}-list`, "aria-label": label, hidden: true });
  const input = h("input", {
    id, type: "text", role: "combobox", autocomplete: "off", spellcheck: "false", maxlength: "40",
    "aria-expanded": "false", "aria-controls": `${id}-list`, "aria-autocomplete": "list", "aria-describedby": `${id}-err`,
    placeholder: "Station name or code", value: picked ? picked.name : "",
  });
  const close = () => { list.hidden = true; active = -1; input.setAttribute("aria-expanded", "false"); input.removeAttribute("aria-activedescendant"); };
  const pick = (s) => { picked = { crs: s.crs, name: s.name }; input.value = s.name; error(null); close(); by.hidden = true; chosen?.(picked); };
  const error = (text) => { err.hidden = !text; err.textContent = text || ""; input.setAttribute("aria-invalid", String(!!text)); };
  const mark = () => {
    [...list.children].forEach((li, i) => li.setAttribute("aria-selected", String(i === active)));
    if (active >= 0) input.setAttribute("aria-activedescendant", `${id}-${active}`);
  };
  const look = async (q) => {
    const mine = ++asked;
    const found = (await get("stations", { q })).stations;
    if (mine !== asked) return null;
    items = found;
    return found;
  };
  const away = (km) => (km < 1 ? `${Math.max(50, Math.round(km * 20) * 50)} m` : `${km.toFixed(1)} km`);
  const by = h("p", { class: "small nearby", hidden: true });
  const near = h("button", { type: "button", class: "near", "aria-label": `${label}: find the nearest station`, onclick: async () => {
    near.disabled = true;
    try {
      error(null);
      say("Finding where you are");
      const found = await X.nearest();
      const use = (s) => {
        pick(s);
        by.replaceChildren(`${s.name} is ${away(s.km)} from you. `, ...found.filter((x) => x !== s).slice(0, 3).map((x) => h("button", { type: "button", class: "plain small", onclick: () => use(x) }, `${x.name}, ${away(x.km)}`)));
        by.hidden = false;
      };
      use(found[0]);
      say(`${found[0].name} is the nearest station`);
    } catch (e) { say(""); error(e.message); }
    near.disabled = false;
  } }, icon("near"));
  const show = async () => {
    const q = input.value.trim();
    if (q.length < 2) { asked++; return close(); }
    let found;
    try { found = await look(q); } catch (e) { return error(e.message); }
    if (!found || document.activeElement !== input) return;
    list.replaceChildren(...(found.length
      ? found.map((s, i) => h("li", { role: "option", id: `${id}-${i}`, "aria-selected": "false", onmousedown: (e) => { e.preventDefault(); pick(s); } }, s.name, h("span", { class: "code" }, s.crs)))
      : [h("li", { role: "option", "aria-disabled": "true", onmousedown: (e) => e.preventDefault() }, "No station matches that")]));
    active = -1;
    list.hidden = false;
    input.setAttribute("aria-expanded", "true");
  };
  input.addEventListener("input", () => { by.hidden = true; picked = null; error(null); clearTimeout(wait); wait = setTimeout(show, 150); });
  input.addEventListener("blur", close);
  input.addEventListener("focus", () => input.select());
  input.addEventListener("keydown", (e) => {
    if (e.key === "Escape") return close();
    if (list.hidden || !items.length) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      active = (active + (e.key === "ArrowDown" ? 1 : active < 0 ? 0 : -1) + items.length) % items.length;
      mark();
    } else if (e.key === "Enter" && active >= 0) { e.preventDefault(); pick(items[active]); }
  });
  return {
    el: h("div", { class: "field" }, h("label", { for: id }, label), h("div", { class: "withnear" }, input, near), list, by, err),
    input, error,
    get: () => picked,
    set: (s) => { by.hidden = true; picked = s; input.value = s ? s.name : ""; error(null); },
    // typed but not chosen: accept an exact code or name, or the only match
    async settle() {
      clearTimeout(wait);
      if (picked) return picked;
      const q = input.value.trim();
      if (q.length < 2) { error("Enter a station."); return null; }
      const found = (await look(q)) || [];
      const s = found.find((x) => x.crs === q.toUpperCase() || x.name.toLowerCase() === q.toLowerCase()) || (found.length === 1 ? found[0] : null);
      if (s) pick(s); else error(found.length ? "Choose a station from the list." : "No station matches that. Check the spelling.");
      return s;
    },
  };
}

// what was last asked for, so that going back never means typing it again. Kept until the tab is closed
const lastAsked = () => { try { return JSON.parse(sessionStorage.getItem("asked")) || {}; } catch { return {}; } };
export const keepAsked = (what) => { try { sessionStorage.setItem("asked", JSON.stringify({ ...lastAsked(), ...what })); } catch { /* a private window: nothing is kept */ } };

function searchForm(from, to, at, by, on, first) {
  const a = stationField("from", "From", from, (s) => first && keepAsked({ from: s }));
  const b = stationField("to", "To", to, (s) => first && keepAsked({ to: s }));
  const time = h("input", { id: "at", type: "time", value: at ? at.slice(11, 16) : "" });
  const kind = h("select", { id: "kind", onchange: () => { sureField.hidden = kind.value !== "by" || !!day.value; time.required = kind.value === "by"; } },
    h("option", { value: "at" }, "Leaving after"), h("option", { value: "by" }, "Be there by"));
  const sure = h("select", { id: "sure" }, [[80, "80% sure"], [90, "90% sure"], [95, "95% sure"]].map(([v, t]) => h("option", { value: v }, t)));
  const sureField = h("div", { class: "field", hidden: !by }, h("label", { for: "sure" }, "How sure do you need to be?"), sure);
  sure.value = by || "90";
  kind.value = by ? "by" : "at";
  // another day, where a timetable for it is loaded
  const day = h("input", { id: "day", type: "date" });
  const dayField = h("div", { class: "field", hidden: true }, h("label", { for: "day" }, "Day (empty means today)"), day);
  get("status").then((s) => { if (s.ahead) { day.min = s.ahead.first; day.max = s.ahead.last; dayField.hidden = false; } }, () => null);
  day.addEventListener("change", () => { sureField.hidden = kind.value !== "by" || !!day.value; });
  if (on) { day.value = on; sureField.hidden = true; }
  const jump = (n) => { day.value = n ? nextDay(ukDay.format(nowMs()), n) : ""; day.dispatchEvent(new Event("change")); };
  const marks = [["Today", 0], ["Tomorrow", 1]].map(([t, n]) => h("button", { type: "button", class: "plain small", onclick: () => jump(n) }, t));
  const mark = () => marks.forEach((b, n) => b.setAttribute("aria-pressed", String(day.value === (n ? nextDay(ukDay.format(nowMs()), n) : ""))));
  day.addEventListener("change", mark);
  mark();
  dayField.append(h("div", { class: "chips" }, marks));
  const note = h("p", { class: "err", role: "alert", hidden: true });
  const submit = async (e) => {
    e.preventDefault();
    note.hidden = true;
    try {
      const [s, t] = [await a.settle(), await b.settle()];
      if (!s) return a.input.focus();
      if (!t) return b.input.focus();
      if (s.crs === t.crs) { b.error("Choose a different station from where you start."); return b.input.focus(); }
      X.remember({ from: s, to: t });
      keepAsked({ from: s, to: t, at: time.value ? dated(time.value, day.value ? new Date(`${day.value}T12:00:00Z`) : null) : null, by: kind.value === "by" ? sure.value : null, on: day.value || null, set: nowMs() });
      if (day.value) {
        if (day.value < day.min || day.value > day.max) { note.textContent = "Choose a day in the next 12 weeks."; note.hidden = false; return day.focus(); }
        if (kind.value === "by" && !time.value) { note.textContent = "Enter the time you need to be there."; note.hidden = false; return time.focus(); }
        return go(`#/ahead?${new URLSearchParams({ from: s.crs, to: t.crs, on: day.value, ...(time.value ? { [kind.value]: time.value } : {}) })}`);
      }
      if (kind.value === "by") {
        if (!time.value) { note.textContent = "Enter the time you need to be there."; note.hidden = false; return time.focus(); }
        return go(`#/by?${new URLSearchParams({ from: s.crs, to: t.crs, by: dated(time.value), sure: sure.value })}`);
      }
      go(`#/search?${new URLSearchParams({ from: s.crs, to: t.crs, ...(time.value ? { at: dated(time.value) } : {}) })}`);
    } catch (x) { note.textContent = x.message; note.hidden = false; }
  };
  return h("form", { class: "card", novalidate: true, onsubmit: submit },
    a.el, b.el,
    h("div", { class: "field pair" }, h("div", {}, h("label", { for: "kind" }, "When"), kind), h("div", {}, h("label", { for: "at" }, "Time (or now)"), time)),
    dayField, sureField,
    h("div", { class: "actions" },
      h("button", { type: "submit" }, "Find trains"),
      h("button", { type: "button", class: "plain", onclick: () => { const x = a.get(); a.set(b.get()); b.set(x); if (first) keepAsked({ from: a.get(), to: b.get() }); } }, "Swap")),
    note);
}

// A clock time far behind now means tomorrow: 00:20 asked at 22:00.
export function dated(time, on) {
  if (on) return `${ukDay.format(on)}T${time}`;
  const today = ukDay.format(nowMs());
  const [h1, m1] = time.split(":").map(Number);
  const [h2, m2] = ukTime.format(nowMs()).split(":").map(Number);
  const back = h2 * 60 + m2 - h1 * 60 - m1;
  const day = back > 720 ? ukDay.format(nowMs() + 86400000) : today;
  return `${day}T${time}`;
}

export function go(hash) { if (location.hash === hash) route(); else location.hash = hash; }

// ---- pages

async function home() {
  document.title = "Will I make my change?";
  const was = lastAsked();
  const fresh = Math.abs(nowMs() - was.set) < 30 * 60000; // a time chosen long ago is no longer wanted
  const hero = h("div", { class: "hero" }, h("h1", {}, signal(["care", "", "go"]), "Will I make my change?"), searchForm(was.from, was.to, fresh && was.at, fresh && was.by, fresh && was.on, true));
  main.replaceChildren(hero);
  await live(async () => ({ s: await get("status"), u: await E.usualToday(), next: await X.nextTrains(), owed: await T.checked(true), f: store.get("follow"), r: store.get("recent") }), ({ s, u, next, f, owed }) => [
    { keep: hero }, u.map(E.usualCard), T.nextCard(owed), T.claimBanner(owed),
    f && h("a", { class: "following", href: followLink(f.mine, f.from, f.to) }, h("b", {}, "Following a journey"), h("span", {}, "See what to do next")),
    next.length > 0 && [h("h2", {}, "Your next trains"), next.map(X.savedCard)],
    h("nav", { class: "quick", "aria-label": "Shortcuts" }, h("a", { href: "#/home" }, icon("home"), "Take me home"), h("a", { href: "#/help" }, icon("help"), "Rights and help"), h("a", { href: "#/settings" }, icon("set"), "Your settings")),
    X.recents(),
    !next.length && [h("h2", {}, "What it tells you"), h("ul", { class: "plainlist" },
      h("li", {}, "The chance of making each change, from 4 hours ahead."), h("li", {}, "What to take instead when your train is cancelled."), h("li", {}, "How often this very train has been late or cancelled, and why."))],
    !next.length && h("p", { class: "small" }, "Try ", h("a", { href: "#/search?from=AST&to=EUS" }, "Aston to London Euston"), " or ", h("a", { href: "#/search?from=COV&to=BHM" }, "Coventry to Birmingham New Street"), "."),
    h("details", { class: "again" }, h("summary", {}, `Changes covered at ${s.connection_hubs.length} stations`), h("p", { class: "small soft" }, `${s.connection_hubs.map((x) => x.name).sort().join(", ")}. Direct trains are covered at every station.`))]);
}

// buses in place of trains
export function busList(buses, showEnd, from, to) {
  return h("ul", { class: "rows" }, buses.map((x) => h("li", {}, h("a", { class: "row trip", href: `#/bus/${x.rid}${from && to ? `?${new URLSearchParams({ from, to })}` : ""}` },
    h("span", { class: "times" }, `${hm(x.departure)} to ${hm(x.arrival)}`), h("span", { class: "plat bus" }, "Bus"),
    h("span", { class: "now" }, h("b", {}, showEnd ? `To ${x.to}` : "Bus instead of a train"), h("span", { class: "soft" }, `${long({ planned: x.departure }, { planned: x.arrival })}, ${x.operator}`))))));
}
export const busNote = "Buses don't send live times, so these are from the timetable. Leave extra time, and ask staff where the bus stops.";

function changeRow(c, from, to) {
  return h("li", {}, h("a", { class: "row", href: `#/change?${new URLSearchParams({ inbound: c.inbound_rid, outbound: c.outbound_rid, hub: c.hub.crs, from, to })}` },
    h("span", {},
      h("span", { class: "times" }, timeOf(c.start), " to ", timeOf(c.finish)), h("br"),
      h("span", { class: "small" }, `Change at ${c.hub.name}`), h("br"),
      h("span", { class: "small soft" }, `Arrive ${hm(best(c.inbound))}, leave ${hm(best(c.outbound))} (${c.expected_gap_min} min)`),
      h("span", { class: "small soft" }, `, ${long(c.start, c.finish)}`),
      c.past && [h("br"), h("span", { class: "small soft" }, pastText(c.past))]),
    chanceChip(c)));
}

export const reason = (w) => (w.text ? `The train company says it's ${w.for} because of ${w.text}.` : `The train company gave a reason for this, but we don't have the wording for it.`);
// how long it takes by the timetable
const long = (a, z) => {
  const n = Math.round((Date.parse(z.planned) - Date.parse(a.planned)) / 60000);
  return n < 60 ? `${n} min` : `${Math.floor(n / 60)} h${n % 60 ? ` ${n % 60} min` : ""}`;
};
const pastText = (p) => `Worked on ${p.made} of the last ${p.days} ${p.day_kind}s`;
export const maybe = (promise) => promise.catch((e) => { if (e instanceof Problem) return null; throw e; });
// the same, where saying nothing would look like "there is no other way"
const others = (ask) => get("options", ask).catch((e) => { if (e instanceof Problem) return { failed: true }; throw e; });
export const offerLink = (x, from, to) => (x.hub
  ? `#/change?${new URLSearchParams({ inbound: x.rids[0], outbound: x.rids[1], hub: x.hub.crs, from, to })}`
  : `#/train/${x.rids[0]}?${new URLSearchParams({ from, to })}`);
const ticketTone = { accepted: "go", ask: "care", check: "soft" };
const ticketLine = (t) => h("span", { class: `small ${ticketTone[t.code]}` }, t.text);

// a journey whose change will probably be missed has no likely end, and must not look as if it had
export const arriving = (x) => (x.trip && !x.trip.likely ? `due ${hm(best(x.arrival))}, but only if you make a tight change` : `arriving about ${hm(x.trip?.likely || best(x.arrival))}`);

// one other way to travel: when it leaves, when it is likely to arrive, and whether the ticket is good
function offer(x, from, to) {
  return h("li", {},
    h("a", { href: offerLink(x, from, to) }, h("b", {}, timeOf(x.departure)), ` ${arriving(x)}`),
    h("span", { class: "small soft" }, x.operators.join(", then "), x.hub && `, changing at ${x.hub.name}`, platform(x.departure) && `, ${platform(x.departure).replace("Platform", "platform")}`),
    ticketLine(x.ticket));
}

const ruleLink = (r) => h("p", { class: "small soft" }, "From ", h("a", { href: r.url, target: "_blank", rel: "noopener noreferrer" }, "National Rail's ticket rule"), " for cancelled trains, which doesn't cover delays.");

// stay, switch, or what to take when the train is cancelled
function choice(o) {
  if (o?.failed) return h("section", { class: "card" }, h("h3", {}, "Other trains"), h("p", {}, "We couldn't work out what else you could take. Search again in a moment, or ask station staff."));
  const a = o?.advice;
  if (!a || a.say === "too_early") return null;
  const [from, to] = [o.from.crs, o.to.crs];
  if (a.say === "stay") return h("section", { class: "card" }, h("h3", {}, "Stay on this one"), h("p", { class: "small" }, `No other train we can see would clearly get you to ${o.to.name} sooner.`));
  const rest = o.others.filter((x) => x.id !== a.pick?.id).slice(0, 3);
  if (a.say === "switch") return h("section", { class: "card pick" }, h("h3", {}, "Another train should get you there sooner"), h("ul", { class: "nexts" }, offer(a.pick, from, to)));
  if (!a.pick) return h("section", { class: "card" }, h("h3", {}, "What to take instead"), h("p", {}, "We can't find another train within 2 hours. Ask station staff about other routes."));
  return h("section", { class: "card pick" }, h("h3", {}, "Take this instead"), h("ul", { class: "nexts" }, offer(a.pick, from, to)),
    rest.length > 0 && [h("h3", {}, "Other choices"), h("ul", { class: "nexts" }, rest.map((x) => offer(x, from, to)))], ruleLink(o.ticket_rule));
}

// everything a delay claim asks for that we can know, ready to copy
export function claimCard(c, ticket) {
  if (!c || !(c.cancelled || c.late_min >= 15)) return null;
  const day = new Intl.DateTimeFormat("en-GB", { timeZone: "Europe/London", dateStyle: "long" }).format(new Date(c.planned_departure));
  const rows = [["Journey", `${c.from} to ${c.to}`], ["Date", day], ["Train", c.trains.map((t) => t.operator).join(", then ")],
    ["Planned", `${hm(c.planned_departure)} to ${hm(c.planned_arrival)}`],
    ["Arrived", c.actual_arrival ? `${hm(c.actual_arrival)}, ${mins(c.late_min)} late` : "Add the time you got there"],
    ticket && ["Ticket", `${ticket.type === "return" ? "Return" : "Single"}${ticket.price ? `, £${ticket.price.toFixed(2)}` : ""}`],
    ["Reason", c.cancelled ? "Train cancelled" : c.counted_on === "next_train" ? "Missed the change, took the next train" : "Train late"]].filter(Boolean);
  const copy = h("button", { type: "button", class: "plain", onclick: async () => {
    try { await navigator.clipboard.writeText(rows.map(([k, v]) => `${k}: ${v}`).join("\n")); copy.textContent = "Copied"; } catch { copy.textContent = "Select the text to copy it"; }
  } }, "Copy these details");
  return h("section", { class: "card" }, h("h3", {}, ticket ? "What the claim form asks for" : "Claim for this delay"),
    !ticket && h("p", { class: "small" }, c.cancelled && c.late_min === null ? `Your delay is counted from ${hm(c.planned_arrival)}, when you should have arrived. ${c.rule.text}` : c.rule.text),
    h("dl", { class: "facts" }, rows.map(([k, v]) => h("div", {}, h("dt", {}, k), h("dd", {}, v)))),
    h("div", { class: "actions" }, copy, !ticket && c.rule.pages.map((p) => h("a", { href: p.url, target: "_blank", rel: "noopener noreferrer" }, `Go to ${p.name}'s claim page`))),
    h("p", { class: "small soft" }, "You send the claim yourself, with your ticket.", c.rule.claim_within_days && ` Claim within ${c.rule.claim_within_days} days.`));
}

function trainRow(t, from, to, instead, slow) {
  const off = t.departure.status === "cancelled" || t.arrival.status === "cancelled";
  const stops = t.stops ? `${t.stops} stop${t.stops > 1 ? "s" : ""}` : "non-stop";
  return h("li", {}, h("a", { class: "row trip", href: `#/train/${t.rid}?${new URLSearchParams({ from, to })}` },
    h("span", { class: "times" }, off ? h("span", { class: "was" }, `${hm(t.departure.planned)} to ${hm(t.arrival.planned)}`) : [timeOf(t.departure), " to ", timeOf(t.arrival)]),
    platBadge(t.departure),
    h("span", { class: "now" }, off ? h("b", { class: "stop" }, "Cancelled") : h("b", {}, shortState(t.departure)), h("span", { class: "soft" }, `${long(t.departure, t.arrival)}, ${stops}`)),
    slow && h("span", { class: "small wide care" }, "A later train gets there first"),
    t.why?.text && h("span", { class: "small wide" }, `Because of ${t.why.text}`),
    h("span", { class: "small soft wide" }, t.operator, t.number && `, train ${t.number}`, t.coaches && `, ${t.coaches} coaches`, t.full != null && `, ${t.full}% full`),
    t.record && X.recordLine(t.record)),
    instead?.failed && h("p", { class: "small" }, "We couldn't work out what to take instead. Open this train to try again."),
    instead?.advice?.pick && h("div", { class: "instead" }, h("b", { class: "small" }, "Take this instead"), h("ul", { class: "nexts" }, offer(instead.advice.pick, from, to))));
}

// The first look at a pair of stations can take a second or two, so the page doesn't wait for it.
let ways = { key: null, got: null };
function waysSoon(ask) {
  const key = JSON.stringify(ask);
  if (ways.key !== key) ways = { key, got: null };
  const mine = ways;
  let late = false;
  const asked = maybe(get("more-ways", ask)).then((r) => { mine.got = r || mine.got; if (late && mine === ways) wakeNow(); return mine.got; });
  return mine.got ? asked : Promise.race([asked, new Promise((r) => { setTimeout(() => { late = true; r(null); }, 250); })]);
}

async function search(q) {
  const ask = { from: q.get("from"), to: q.get("to"), at: q.get("at") };
  if (q.get("way")) return wayPage(q);
  let form = null;
  let route = null;
  here = { from: ask.from, to: ask.to };
  await live(async () => {
    const [d, c, s, w] = await Promise.all([get("trains", ask), get("changes", ask), maybe(get("status")), waysSoon(ask)]);
    const lost = d.trains.filter((t) => t.departure.status === "cancelled" || t.arrival.status === "cancelled").slice(0, 3);
    const instead = await Promise.all(lost.map((t) => others({ from: ask.from, to: ask.to, mine: t.rid })));
    return { d, c, s, w, instead: Object.fromEntries(lost.map((t, i) => [t.rid, instead[i]])) };
  }, ({ d, c, s, w, instead }) => {
    document.title = `${d.from.name} to ${d.to.name}`;
    X.remember({ from: d.from, to: d.to });
    form ||= h("details", { class: "again" }, h("summary", {}, "Change this search"), (keepAsked({ from: d.from, to: d.to }), searchForm(d.from, d.to, ask.at)));
    const when = ask.at ? `Leaving after ${hm(d.searched_from)}` : "Leaving from now";
    const direct = [h("h2", {}, "Direct trains"),
      d.trains.length ? h("ul", { class: "rows" }, E.sorted(d.trains).map((t) => trainRow(t, d.from.crs, d.to.crs, instead[t.rid], overtaken(t, d.trains)))) : h("p", { class: "soft" }, "No direct trains in the next two hours of departures.")];
    const bus = d.buses.length > 0 ? [h("h2", {}, "Buses replacing trains"), busList(d.buses, false, d.from.crs, d.to.crs), h("p", { class: "small soft" }, busNote)]
      : !d.mixed.length && d.buses_elsewhere > 0 && h("p", { class: "note" }, `Buses are replacing some trains from ${d.from.name}. We found no way to get there by bus and train together. `, h("a", { href: `#/board?station=${d.from.crs}&kind=dep` }, "See the buses"));
    // the same trains with the same change are already in the list above
    const known = new Set(c.changes.map((x) => `${x.inbound_rid} ${x.outbound_rid}`));
    const extra = (w?.journeys || []).filter((j) => !known.has(j.legs.filter((x) => x.rid).map((x) => x.rid).join(" ")));
    // no use when a direct train that is running gets there as soon
    const quick = extra.filter((j) => !d.trains.some((t) => t.departure.status !== "cancelled" && t.arrival.status !== "cancelled" && best(t.departure) >= j.departure && best(t.arrival) <= j.arrival)).slice(0, 5);
    const more = quick.length > 0 && [h("h2", {}, c.changes.length || d.trains.length ? "Other ways" : "Ways to get there"), h("ul", { class: "rows" }, quick.map((j) => aheadRow(j))), h("p", { class: "small soft" }, "Checked against today's live times. We can't give a chance for these changes yet, so leave extra time.")];
    const change = (c.changes.length > 0 || !quick.length) && [h("h2", {}, "With one change"),
      c.changes.length ? h("ul", { class: "rows" }, E.sortedChanges(c.changes).map((x) => changeRow(x, d.from.crs, d.to.crs)))
        : h("p", { class: "soft" }, "No journey found with one change at a station we cover."),
      c.cancelled_first_trains > 0 && h("p", { class: "small soft" }, "Journeys that start with a cancelled train are left out.")];
    const mixed = d.mixed.length > 0 && [h("h2", {}, "Part of the way by bus"), h("ul", { class: "rows" }, d.mixed.map((j) => aheadRow(j))), h("p", { class: "small soft" }, busNote)];
    const only = d.trains.length > 0 && E.directOnly();
    route ||= wayForm((w) => go(`#/search?${new URLSearchParams({ from: ask.from, to: ask.to, ...(ask.at ? { at: ask.at } : {}), way: w })}`), [ask.from, ask.to]);
    const shown = d.trains.length ? d.trains.map((t) => t.departure.planned) : c.changes.map((x) => x.start.planned);
    return [h("h1", {}, `${d.from.name} to ${d.to.name}`), X.routeTabs(d, "search"),
      h("p", { class: "headrow" }, h("span", { class: "soft" }, when), X.saveButton({ from: d.from, to: d.to })), { keep: form }, !d.freshness.partial && routeHealth(d.trains),
      s?.ahead && !d.trains.length && !quick.length && !c.changes.length && !d.mixed.length && !d.buses.length && h("p", { class: "note" }, h("b", {}, "Nothing leaves in the next two hours. "), h("a", { href: aheadLink(d.from.crs, d.to.crs, s.ahead.first) }, `See ${dayName(s.ahead.first)}`)),
      X.noteCards(d.notes, "On your journey now"), d.trains.length + c.changes.length > 1 && E.sorter(d.trains), E.extraMin() > 0 && !only && h("p", { class: "small soft" }, `With your ${mins(E.extraMin())} extra at each change. `, h("a", { href: "#/settings" }, "Change it")), ...(only ? [direct, bus] : d.trains.length ? [direct, bus, mixed, change, more] : [bus, mixed, change, more, direct]), s?.ahead && route, X.moreTrains(d, shown)];
  });
}

// today's journeys through a station, or keeping away from one
async function wayPage(q) {
  const ask = { from: q.get("from"), to: q.get("to"), at: q.get("at"), way: q.get("way") };
  here = { from: ask.from, to: ask.to };
  await live(async () => ({ w: await get("more-ways", ask), d: await get("trains", { from: ask.from, to: ask.to, at: ask.at, limit: 1 }) }), ({ w, d }) => {
    const said = w.way.kind === "via" ? `via ${w.way.name}` : `avoiding ${w.way.name}`;
    document.title = `${d.from.name} to ${d.to.name} ${said}`;
    return [h("h1", {}, `${d.from.name} to ${d.to.name}`), h("p", { class: "note" }, h("b", {}, `${said[0].toUpperCase()}${said.slice(1)}. `), h("a", { href: `#/search?${new URLSearchParams({ from: ask.from, to: ask.to, ...(ask.at ? { at: ask.at } : {}) })}` }, "Show every route")),
      w.journeys.length ? h("ul", { class: "rows" }, w.journeys.map((j) => aheadRow(j))) : h("p", {}, "We found nothing that way in the next two hours.", E.extraMin() > 0 && [` That's with your ${mins(E.extraMin())} extra at each change. `, h("a", { href: "#/settings" }, "Change it")]),
      h("p", { class: "small soft" }, "Checked against today's live times. We can't give a chance for these changes, so leave extra time.")];
  });
}

// ---- a day to come, by the timetable

export const dayName = (iso) => new Intl.DateTimeFormat("en-GB", { weekday: "long", day: "numeric", month: "long" }).format(new Date(`${iso}T12:00:00Z`));
const nextDay = (iso, n) => new Date(Date.parse(`${iso}T12:00:00Z`) + n * 864e5).toISOString().slice(0, 10);
export const aheadLink = (from, to, on, at, by) => `#/ahead?${new URLSearchParams({ from, to, on, ...(at ? { at } : {}), ...(by ? { by } : {}) })}`;

function aheadRow(j, fastest, pick, link) {
  const time = (n) => (n < 60 ? `${n} min` : `${Math.floor(n / 60)} h${n % 60 ? ` ${n % 60} min` : ""}`);
  const bus = j.legs.some((x) => x.bus);
  const [a] = j.legs;
  // a journey of today by bus and train has a page for each part, one of another day has its own
  const part = (x, text) => (x.rid ? h("a", { href: x.bus ? `#/bus/${x.rid}` : `#/train/${x.rid}?${new URLSearchParams({ from: x.from.crs, to: x.to.crs })}` }, text) : text);
  return h("li", {}, h(link ? "a" : "div", { class: "row trip", ...(link ? { href: link } : {}) },
    h("span", { class: "times" }, `${hm(j.departure)} to ${hm(j.arrival)}`),
    bus ? h("span", { class: "plat bus" }, j.legs.every((x) => x.bus || x.how) ? "Bus" : "Bus and train") : a.platform && h("span", { class: "plat" }, `Platform ${a.platform}`),
    h("span", { class: "now" }, pick && h("b", { class: "go" }, "Latest you can leave"), j.minutes === fastest && h("b", { class: "go" }, "Fastest"), j.overtaken && h("b", { class: "care" }, "A later one gets there first"), h("span", { class: "soft" }, `${time(j.minutes)}, ${j.change || "direct"}`)),
    j.legs.length > 1 ? h("ul", { class: "wide legs2 small" }, j.legs.map((x) => h("li", {}, part(x, [h("b", {}, `${hm(x.departure)} to ${hm(x.arrival)}`), x.how ? ` ${x.how[0].toUpperCase()}${x.how.slice(1)} to ${x.to.name}${x.how === "cross town" ? " by tram, bus, taxi or on foot" : ""}` : ` ${x.bus ? "Bus" : "Train"} to ${x.to.name}, ${x.operator}${x.number ? `, train ${x.number}` : ""}`, x.record && h("span", { class: "soft" }, `. ${X.trackRecord(x.record).text}.`)]))))
      : h("span", { class: "small soft wide" }, a.operator, a.number && `, train ${a.number}`),
    j.legs.length === 1 && a.record && X.recordLine(a.record),
    j.legs.length === 1 && a.record?.usually_due && h("span", { class: "small soft wide" }, `That is for its usual arrival at ${a.record.usually_due}.`),
    j.in_time && h("span", { class: "small wide" }, `In time for you on ${j.in_time.made} of the last ${j.in_time.days} ${j.in_time.day_kind}s`),
    link && h("span", { class: "small wide more-go" }, "See every stop and book"),
    !link && h("a", { class: "small wide more-go", href: "#/book?held=1", onclick: () => T.hold(j) }, "Book ticket")));
}

const planLink = (from, to, on, id, way) => `#/plan?${new URLSearchParams({ from, to, on, id, ...(way ? { way } : {}) })}`;

// the stops of a train or bus, with the part that is ridden standing out
function timetableStops(stops) {
  return h("ol", { class: "calls" }, stops.map((c, i) => {
    const on = c.ridden !== false;
    const end = on && (stops[i - 1]?.ridden === false || stops[i + 1]?.ridden === false || i === 0 || i === stops.length - 1);
    return h("li", { class: `${on ? "mine" : "off"}` }, h("span", { class: `t ${c.cancelled ? "was" : ""}` }, hm(i === stops.length - 1 ? c.arrival || c.departure : c.departure || c.arrival)),
      h("span", {}, end ? h("b", {}, c.name) : c.name), c.platform && h("span", { class: "plat" }, `Platform ${c.platform}`), c.cancelled && h("span", { class: "state stop" }, "Doesn't stop here"));
  }));
}

async function planPage(q) {
  const [from, to, on, id, way] = ["from", "to", "on", "id", "way"].map((k) => q.get(k));
  const more = way ? { way } : {};
  here = { from, to };
  await live(() => get("ahead/journey", { from, to, on, id, way }), (d) => {
    const j = d.journey;
    document.title = `${hm(j.departure)} ${d.from.name} to ${d.to.name}, ${dayName(on)}`;
    const time = j.minutes < 60 ? `${j.minutes} min` : `${Math.floor(j.minutes / 60)} h${j.minutes % 60 ? ` ${j.minutes % 60} min` : ""}`;
    const parts = j.legs.map((x, i) => {
      const next = j.legs[i + 1];
      const rode = x.stops.filter((s) => s.ridden).length - 2;
      const off = x.stops.length - rode - 2;
      const gap = next && !x.how && !next.how && h("p", { class: "waitat" }, h("b", {}, `Change at ${x.to.name}. `), `You have ${mins(x.wait_min)}`, x.needed_min !== null && `, and the timetable allows ${mins(x.needed_min)}`, ". ", next.platform && `Next one leaves from platform ${next.platform}.`);
      if (x.how) return h("p", { class: "waitat" }, h("b", {}, `${x.how[0].toUpperCase()}${x.how.slice(1)} to ${x.to.name}. `), `Allow ${mins(Math.round((Date.parse(x.arrival) - Date.parse(x.departure)) / 60000))}.`);
      return [h("h2", {}, `${hm(x.departure)} ${x.bus ? "bus" : "train"} to ${x.to.name}`),
        h("p", { class: "soft" }, `${x.operator}${x.number ? `, train ${x.number}` : ""}${x.platform ? `, from platform ${x.platform}` : ""}. ${rode > 0 ? `${rode} stop${rode > 1 ? "s" : ""} on the way.` : "No stops on the way."}`),
        timetableStops(x.stops.filter((s) => s.ridden)),
        off > 0 && h("details", { class: "again" }, h("summary", {}, `See the whole route (${x.stops.length} stops)`), timetableStops(x.stops)),
        x.bus ? h("p", { class: "small soft" }, busNote) : X.recordCard(x.record, x.to.name), gap];
    });
    return [h("h1", {}, `${hm(j.departure)} to ${hm(j.arrival)}`), h("p", {}, h("b", {}, `${d.from.name} to ${d.to.name}`), h("br"), h("span", { class: "soft" }, `${dayName(on)}. ${time}, ${j.change || "direct"}.`)),
      j.overtaken && h("p", { class: "care" }, "A later one gets there first."),
      h("div", { class: "actions btns" }, h("a", { class: "button", href: T.planBook(from, to, on, id, way) }, "Book ticket"), h("a", { class: "button quiet", href: `/api/ahead/journey.ics?${new URLSearchParams({ from, to, on, id, ...more, ...(E.extraMin() ? { extra: E.extraMin() } : {}) })}`, download: "journey.ics" }, "Add to calendar"),
        h("a", { class: "button quiet", href: aheadLink(to, from, on, hm(j.arrival)) }, "Plan the way back")),
      parts, h("p", { class: "small soft" }, `From the national timetable of ${dayName(d.made)}, so times and platforms can change. Live times start on the day.`)];
  });
}

async function busPage(rid, q) {
  here = {};
  const [from, to] = [q.get("from"), q.get("to")];
  await live(() => get(`bus/${encodeURIComponent(rid)}`), (d) => {
    const [a, z] = [d.stops[0], d.stops.at(-1)];
    document.title = `${hm(a.departure)} bus, ${a.name} to ${z.name}`;
    return [h("h1", {}, `${hm(a.departure)} bus, ${a.name} to ${z.name}`), h("p", { class: "soft" }, `${d.operator}. This bus runs in place of a train.`), from && to && h("div", { class: "actions btns" }, h("a", { class: "button", href: T.legsBook(`${rid}.${from}.${to}`) }, "Book ticket")), timetableStops(d.stops), h("p", { class: "small soft" }, busNote)];
  });
}

// go through a station, or keep away from one
function wayForm(use, ends) {
  const s = stationField("way", "Station");
  const kind = h("select", { id: "waykind" }, h("option", { value: "via" }, "Go via"), h("option", { value: "avoid" }, "Avoid"));
  return h("details", { class: "again" }, h("summary", {}, "Via or avoid a station"), h("form", { class: "card", novalidate: true, onsubmit: async (e) => {
    e.preventDefault();
    try { const x = await s.settle(); if (!x) return s.input.focus(); if (ends.includes(x.crs)) return s.error("Choose a station other than the start and the end."); use(`${kind.value}-${x.crs}`); } catch (err) { s.error(err.message); }
  } }, h("div", { class: "field" }, h("label", { for: "waykind" }, "Route"), kind), s.el, h("button", { type: "submit" }, "Show these")));
}

async function aheadPage(q) {
  const only = q.get("direct") === "1";
  const way = q.get("way");
  const extra = (o = only, w = way) => (o ? "&direct=1" : "") + (w ? `&way=${w}` : "");
  let route = null;
  const [from, to, on, at, by] = ["from", "to", "on", "at", "by"].map((k) => q.get(k));
  here = { from, to };
  let form = null;
  await live(async () => ({ d: await get("ahead", { from, to, on, at, by, ...(only ? { direct: "true" } : {}), way }), s: await get("status") }), ({ d, s }) => {
    document.title = `${d.from.name} to ${d.to.name}, ${dayName(on)}`;
    X.remember({ from: d.from, to: d.to });
    form ||= h("details", { class: "again" }, h("summary", {}, "Change this search"), (keepAsked({ from: d.from, to: d.to }), searchForm(d.from, d.to, (by || at) && `${on}T${by || at}`, by ? "90" : null, on)));
    const more = (day) => aheadLink(from, to, day, at, by) + extra();
    const start = [-3, 0].map((n) => nextDay(on, n)).find((x) => x >= s.ahead.first) === nextDay(on, -3) ? nextDay(on, -3) : s.ahead.first;
    const week = Array.from({ length: 7 }, (_, i) => nextDay(start, i)).filter((x) => x <= s.ahead.last);
    const short = (iso, o) => new Intl.DateTimeFormat("en-GB", o).format(new Date(`${iso}T12:00:00Z`));
    const buses = d.journeys.some((j) => j.legs.some((x) => x.bus));
    return [h("h1", {}, `${d.from.name} to ${d.to.name}`), h("p", { class: "headrow" }, h("b", {}, dayName(on)), X.saveButton({ from: d.from, to: d.to })),
      h("nav", { class: "strip7", "aria-label": "Other days" }, week.map((x) => h("a", { href: more(x), "aria-current": x === on && "date", "aria-label": dayName(x) }, h("span", {}, short(x, { weekday: "short" })), h("b", {}, short(x, { day: "numeric" })), h("span", {}, short(x, { month: "short" }))))),
      { keep: form },
      d.old && h("p", { class: "note" }, h("b", {}, "These times may have changed. "), `Our timetable is from ${dayName(d.made)}. Check with National Rail before you travel.`),
      buses && h("p", { class: "note" }, h("b", {}, "Buses replace some trains on this day. "), "Leave extra time, and ask staff where the bus stops."),
      h("p", {}, h("a", { href: aheadLink(from, to, on, at, by) + extra(!only) }, only ? "Show journeys with changes too" : "Direct only")),
      d.way ? h("p", { class: "note" }, h("b", {}, d.way.kind === "via" ? `Going via ${d.way.name}. ` : `Avoiding ${d.way.name}. `), h("a", { href: aheadLink(from, to, on, at, by) + extra(only, null) }, "Show every route")) : (route ||= wayForm((w) => go(aheadLink(from, to, on, at, by) + extra(only, w)), [from, to])),
      by && d.journeys.length > 0 ? h("p", { class: "soft" }, `To be there by ${by}, the latest first.`) : d.first ? h("p", { class: "soft" }, `First ${hm(d.first)}, last ${hm(d.last)}.`) : h("p", { class: "note" }, h("b", {}, `We found no journeys on ${dayName(on)}. `), d.way ? `None of the ones we found ${d.way.kind === "via" ? "goes through" : "keeps away from"} ${d.way.name}. ` : "We looked for direct ones and ones with up to two changes. ", d.next_day && h("a", { href: aheadLink(from, to, d.next_day) }, `See ${dayName(d.next_day)}`)),
      d.journeys.length > 0 ? h("ul", { class: "rows" }, d.journeys.map((j, i) => aheadRow(j, d.fastest_min, by && !i, planLink(from, to, on, j.id, way)))) : d.first && h("p", { class: "soft" }, by ? `Nothing gets there by ${by}.` : only ? "No direct trains in this search." : `Nothing leaves after ${d.at}.`),
      !by && d.more && h("p", {}, h("a", { class: "button quiet", href: aheadLink(from, to, on, hm(new Date(Date.parse(d.journeys.at(-1).departure) + 60000).toISOString())) + extra() }, "Later that day")),
      h("p", { class: "small soft" }, `From the national timetable of ${dayName(d.made)}. Later changes aren't in it. Live times and the chance of making a change start then.`)];
  });
}

// how this route is doing now, in one line
function routeHealth(trains) {
  if (trains.length < 3) return null;
  const off = trains.filter((t) => t.departure.status === "cancelled" || t.arrival.status === "cancelled").length;
  const late = trains.filter((t) => t.departure.status !== "cancelled" && t.arrival.status !== "cancelled" && Math.max(t.departure.late_min || 0, t.arrival.late_min || 0) >= 5).length;
  const n = trains.length;
  const why = Object.entries(trains.reduce((m, t) => (t.why?.text ? { ...m, [t.why.text]: (m[t.why.text] || 0) + 1 } : m), {})).sort((a, b) => b[1] - a[1])[0];
  if (!off && !late) return h("p", { class: "health go" }, h("b", {}, "Running well. "), `None of the next ${n} trains is cancelled or 5 minutes late.`);
  const said = [off && `${off} cancelled`, late && `${late} running late`].filter(Boolean).join(" and ");
  return h("p", { class: `health ${off / n >= 0.25 || (off + late) / n >= 0.5 ? "stop" : "care"}` }, h("b", {}, off / n >= 0.25 || (off + late) / n >= 0.5 ? "Problems on this route. " : "Some delays. "), `Of the next ${n} trains, ${said}.`, why && ` Reason given: ${why[0]}.`);
}

// a train that a later one overtakes, and the first to arrive
const overtaken = (t, all) => t.departure.status !== "cancelled" && all.some((x) => x !== t && x.departure.status !== "cancelled" && x.arrival.status !== "cancelled" && best(x.departure) > best(t.departure) && best(x.arrival) < best(t.arrival));

function rangeBar(f, planned) {
  const [lo, hi] = f.range80.map(Date.parse);
  const [mid, plan] = [Date.parse(f.likely), Date.parse(planned)];
  const [a, z] = [Math.min(lo, plan) - 180000, Math.max(hi, plan) + 180000];
  const at = (x) => (100 * (x - a)) / (z - a);
  const box = h("div", { class: "track", "aria-hidden": "true" }, h("span"), h("i", { class: "plan" }), h("i"));
  const [span, dash, line] = box.children;
  span.style.left = `${at(lo)}%`; span.style.width = `${at(hi) - at(lo)}%`;
  dash.style.left = `${at(plan)}%`; line.style.left = `${at(mid)}%`;
  return h("div", { class: "range" }, box);
}

function forecastCard(f, name, planned) {
  return h("section", { class: "card" },
    h("h3", {}, `Likely to reach ${name} at ${hm(f.likely)}`),
    rangeBar(f, planned),
    h("ul", { class: "key" },
      h("li", {}, `Between ${hm(f.range80[0])} and ${hm(f.range80[1])}, at least 8 times in 10`),
      h("li", {}, `Timetable: ${hm(planned)}`),
      f.p_15_late !== undefined && h("li", {}, `${percent(f.p_15_late)} chance of being 15 minutes late or more`)),
    h("p", { class: "small soft" }, `Worked out at ${hm(f.scored_at)}.`, f.uncertain && " Train data was patchy then, so trust this less."));
}

// the train that becomes this one is running too late, often before the boards say so
function warningCard(w, name) {
  if (!w) return null;
  const late = w.arrival.late_min;
  const why = `The vehicle for ${name} first has to finish another trip${w.from ? `, from ${w.from}` : ""}. That trip is ${w.arrival.actual ? `${mins(late)} late` : `running ${mins(late)} late`}${w.arrival.actual ? "" : `, due into ${w.at} at ${hm(best(w.arrival))}`}.`;
  if (w.boards_say_late) return h("section", { class: "card" }, h("h3", {}, "Why it's late"), h("p", { class: "small" }, why));
  return h("section", { class: "card warn" }, h("h3", {}, w.chance_late_5 >= 0.4 ? "Likely to leave late" : "Could leave late"),
    h("p", {}, why, ` The boards don't show a delay for ${name} yet.`),
    h("p", { class: "small" }, `On past days ${percent(w.chance_late_5)} of trains in this position left 5 or more minutes late, against ${percent(w.others_late_5)} of others.`,
      w.chance_cancelled >= 0.05 && ` ${percent(w.chance_cancelled)} were cancelled.`));
}

export const followLink = (mine, from, to) => `#/follow?${new URLSearchParams({ mine, from, to })}`;
// what can be done with this journey
const journeyButtons = (mine, from, to, follow, more) => from && to && h("div", { class: "actions btns" }, h("a", { class: "button", href: T.bookLink(mine, from, to) }, "Book ticket"),
  follow && h("a", { class: "button quiet", href: followLink(mine, from, to) }, "Follow this journey"),
  follow && h("a", { class: "button quiet", href: `/api/journey.ics?${new URLSearchParams({ mine, from, to })}`, download: "journey.ics" }, "Add to calendar"), more);

export function callRow(c, last, here) {
  const s = last ? c.arrival || c.departure : c.departure || c.arrival;
  const past = !!(c.departure?.actual || (last && c.arrival?.actual));
  return h("li", { class: [past && "past", here && "here"].filter(Boolean).join(" "), "aria-current": here && "step" }, h("span", { class: `t ${s.status === "cancelled" ? "was" : ""}` }, hm(s.planned)),
    h("span", {}, c.name), platBadge(s) || h("span", { class: "plat" }), h("span", { class: "state" }, stateOf(s), here && !last && h("b", {}, c.departure?.actual ? ". The train was last seen here" : ". The train is here")));
}

async function train(rid, q) {
  const [from, to] = [q.get("from"), q.get("to")];
  here = { mine: rid, from, to };
  await live(async () => {
    const mine = { mine: rid, from, to };
    const [t, o, c] = await Promise.all([get(`train/${encodeURIComponent(rid)}`, { to }), from && to ? others(mine) : null, from && to ? maybe(get("claim", mine)) : null]);
    return { t, o, c };
  }, ({ t, o, c }) => {
    const end = t.calls.at(-1);
    const first = t.calls[0];
    const seen = t.calls.findLastIndex((x) => x.arrival?.actual || x.departure?.actual);
    const title = `${hm((first.departure || first.arrival).planned)} ${first.name} to ${end.name}`;
    document.title = title;
    const p = t.prediction;
    return [back(), h("h1", {}, title), h("p", { class: "soft" }, t.operator, t.number && `, train ${t.number}`, first.coaches && `, ${first.coaches} coaches`),
      t.cancelled && h("p", { class: "stop" }, "This train is cancelled."),
      t.part_cancelled && h("p", { class: "care" }, "This train is cancelled at some stops."),
      t.why && h("p", {}, reason(t.why)),
      warningCard(t.warning, "this train"), journeyButtons(rid, from, to, !(o?.mine?.arrival.actual) && !t.cancelled, E.usualButton(t, from, to)),
      from && !t.cancelled && (() => { const a = t.calls.find((x) => x.crs === from && x.departure); return a && E.setOff(from, a.name, a.departure); })(),
      choice(o), claimCard(c),
      p.items.length ? p.items.map((f) => { const c = t.calls.findLast((x) => x.crs === f.destination && x.arrival); return forecastCard(f, c.name, c.arrival.planned); })
        : !t.cancelled && h("p", { class: "soft" }, `No arrival forecast. ${p.why_none}`),
      X.coachCard(t.loading), X.noteCards(t.notes, "On this line now"),
      X.recordCard(t.record, t.record_at),
      h("h2", {}, "Stops"),
      (t.cancelled || t.part_cancelled) && h("p", {}, h("a", { href: "#/help?about=cancelled" }, "Your rights when a train is cancelled")),
      !t.cancelled && h("p", { class: "actions btns" }, h("a", { class: "button quiet", href: E.meetLink(rid, to || end.crs) }, "Meeting someone off it?"), h("a", { class: "button quiet", href: `#/map?${new URLSearchParams({ rid, ...(from ? { from } : {}), ...(to ? { to } : {}) })}` }, "See it on the map")),
      h("ol", { class: "calls" }, t.calls.map((c, i) => callRow(c, i === t.calls.length - 1, i === seen))),
      !t.cancelled && h("p", { class: "small soft" }, "Expected times come from the railway's own feed. They're its best estimate and can change.")];
  });
}

function sentence(c) {
  const need = c.extra_min ? `${mins(c.minutes_needed)}, with your extra ${c.extra_min},` : `the ${mins(c.minutes_needed)} the timetable allows for this change`;
  if (c.outbound.status === "departed") return `It left at ${hm(c.outbound.actual)}.`;
  if (c.chance_of_making_it === null) return c.first_score_at ? `${c.why_none} Come back at ${hm(c.first_score_at)}.` : c.why_none;
  return `This is the chance of having ${need} before the second train leaves. You may be quicker or slower than that.`;
}

const changeLink = (ask, over) => `#/change?${new URLSearchParams(Object.entries({ ...ask, ...over }).filter(([, v]) => v))}`;

function advice(c, ask) {
  const s = c.safer_start;
  const next = c.if_missed;
  if (!s && !next.length) return ask.to ? h("section", { class: "card" }, h("h3", {}, "If you miss it"), h("p", {}, "No later direct train leaves in the 2 hours after this one. Ask station staff about other routes.")) : null;
  const lost = c.outbound.status === "cancelled";
  return h("section", { class: "card" },
    s && [h("h3", {}, "A safer start"), h("p", {}, "Take the ", h("a", { href: changeLink(ask, { inbound: s.inbound_rid }) }, `${hm(best(s.departure))} instead`), ` and your chance of making this change is ${percent(s.chance_of_making_it)}.`)],
    next.length > 0 && [h("h3", {}, c.outbound.status === "departed" || c.outbound.status === "cancelled" ? "Next trains" : "If you miss it"),
      h("ul", { class: "nexts" }, next.map((n) => h("li", {},
        h("a", { href: changeLink(ask, { outbound: n.rid }) }, h("b", {}, timeOf(n.departure)), " arriving ", timeOf(n.arrival)),
        h("span", { class: "small soft" }, n.operator, n.number && `, train ${n.number}`, platform(n.departure) && `, ${platform(n.departure).replace("Platform", "platform")}`),
        h("span", { class: "small" }, n.chance_of_making_it === null ? `${n.expected_gap_min} min to change` : `${percent(n.chance_of_making_it)} to make it`), n.ticket && ticketLine(n.ticket)))),
      lost && ruleLink(c.ticket_rule)]);
}

async function change(q) {
  const ask = Object.fromEntries(["inbound", "outbound", "hub", "from", "to"].map((k) => [k, q.get(k)]));
  const mine = { mine: `${ask.inbound}-${ask.outbound}-${ask.hub}`, from: ask.from, to: ask.to };
  here = mine;
  await live(async () => {
    const both = ask.from && ask.to;
    const [c, o, owed] = await Promise.all([get("change", ask), both ? others(mine) : null, both ? maybe(get("claim", mine)) : null]);
    return { c, o, owed };
  }, ({ c, o, owed }) => {
    const p = c.chance_of_making_it;
    const b = p === null ? { word: c.outbound.status === "departed" ? "The second train has left" : c.off ? "This change won't work" : "Not worked out yet", tone: "", lamps: ["", "", ""] } : band(p);
    const title = `Changing at ${c.hub.name}`;
    document.title = p === null ? title : `${percent(p)}: ${title}`;
    say(p === null ? `${b.word}. ${c.why_none || ""}` : `${percent(p)} chance of making it. ${b.word}.`);
    const leg = (name, t, s, verb) => {
      const end = t.calls.at(-1).name;
      return h("section", { class: "card" }, h("h3", {}, name), h("p", { class: "small soft" }, `${t.operator}${t.number ? ` train ${t.number}` : ""} from ${t.calls[0].name} to ${end}`),
        h("div", { class: "times" }, `${verb} `, timeOf(s)), h("p", { class: "small" }, stateOf(s), platBadge(s) && [" ", platBadge(s)], t.why && [h("br"), reason(t.why)]),
        h("a", { class: "small", href: `#/train/${t.rid}` }, "All stops"));
    };
    return [back(), h("h1", {}, title),
      h("section", { class: "card" },
        h("div", { class: "answer" }, signal(b.lamps), h("div", {},
          p !== null && h("div", { class: `big ${b.tone}` }, percent(p)),
          h("div", { class: "word" }, b.word), h("p", { class: "small" }, sentence(c)))),
        h("dl", { class: "gap" },
          h("div", {}, h("dt", {}, "Timetabled gap"), h("dd", {}, `${c.planned_gap_min} min`)),
          h("div", {}, h("dt", {}, c.outbound.status === "departed" ? "Actual gap" : "Gap now"), h("dd", {}, c.expected_gap_min === null ? "None" : `${c.expected_gap_min} min`)),
          h("div", {}, h("dt", {}, "Time to allow"), h("dd", {}, c.minutes_needed === null ? "Not known" : `${c.minutes_needed} min`))),
        p !== null && h("p", { class: "small soft" }, h("br"), `Worked out at ${hm(c.scored_at)}. It doesn't include the second train being cancelled.`, c.uncertain && " Train data was patchy then, so trust this less.")),
      c.warnings.map((w, i) => warningCard(w, i ? "your second train" : "your first train")), journeyButtons(mine.mine, ask.from, ask.to, p !== null),
      c.trip && tripCard(c.trip, c),
      c.outbound.status !== "cancelled" && choice(o), advice(c, ask), claimCard(owed),
      h("div", { class: "legs" }, leg("First train", c.inbound_train, c.inbound, "Arrives"), leg("Second train", c.outbound_train, c.outbound, "Leaves")),
      c.arrival_range && forecastCard({ likely: c.arrival_range[1], range80: [c.arrival_range[0], c.arrival_range[2]], scored_at: c.scored_at, uncertain: c.uncertain }, c.hub.name, c.inbound.planned)];
  });
}

// when the whole journey ends, with a missed change counted in
function tripCard(t, c) {
  const end = c.outbound_train.calls.findLast((x) => x.crs === new URLSearchParams(location.hash.split("?")[1]).get("to"));
  const name = end ? end.name : "the end";
  if (!t.likely) return h("section", { class: "card" }, h("h3", {}, `Arriving at ${name}`), h("p", {}, `You'll probably be on a later train than planned, and we can't see one that gets you there soon.`));
  const last = t.range80[1];
  return h("section", { class: "card" }, h("h3", {}, `Whole journey: likely to reach ${name} at ${hm(t.likely)}`),
    last && rangeBar(t, t.planned),
    h("ul", { class: "key" },
      h("li", {}, last ? `9 times in 10 you'd be there by ${hm(last)}` : "If you miss the change it could be much later"),
      h("li", {}, `Timetable: ${hm(t.planned)}`),
      h("li", {}, `${percent(t.p_15_late)} chance of being 15 minutes late or more`)),
    h("p", { class: "small soft" }, "This counts the chance of missing the change and taking a later train."),
    c.past && h("p", { class: "small" }, `${pastText(c.past)}${c.past.cancelled ? `. On ${c.past.cancelled} of the others a train was cancelled` : ""}.`));
}

// ---- be there by a time

// the chances run a little high on bad days, so they are given as bands and not to the percent
const sureness = (p) => (p >= 0.95 ? "At least 95%" : p >= 0.9 ? "At least 90%" : `About ${Math.max(5, Math.floor(p * 20) * 5)}%`);
const lampsFor = (p) => (p >= 0.9 ? ["", "", "go"] : p >= 0.7 ? ["care", "", "care"] : p >= 0.4 ? ["", "care", ""] : ["stop", "", ""]);

function byRow(x, from, to) {
  return h("li", {}, h("a", { class: "row", href: offerLink(x, from, to) },
    h("span", {}, h("span", { class: "times" }, timeOf(x.departure), " to ", timeOf(x.arrival)), h("br"),
      h("span", { class: "small soft" }, x.operators.join(", then "), x.hub && `, changing at ${x.hub.name}`),
      x.warning?.chance_late_5 && [h("br"), h("span", { class: "small late" }, "Its vehicle is running late")]),
    h("span", { class: "chance" }, h("span", {}, h("b", {}, sureness(x.chance_in_time)), h("span", { class: "small soft" }, "to be in time")), signal(lampsFor(x.chance_in_time)))));
}

async function byPage(q) {
  const ask = Object.fromEntries(["from", "to", "by", "sure"].map((k) => [k, q.get(k)]));
  let form = null;
  here = { from: ask.from, to: ask.to };
  await live(() => get("by", ask), (d) => {
    const [from, to, x] = [d.from.crs, d.to.crs, d.pick];
    document.title = `Be in ${d.to.name} by ${hm(d.by)}`;
    form ||= h("details", { class: "again" }, h("summary", {}, "Change this search"), (keepAsked({ from: d.from, to: d.to }), searchForm(d.from, d.to, ask.by, ask.sure || "90")));
    const best1 = x || d.safest;
    return [h("h1", {}, `Be at ${d.to.name} by ${hm(d.by)}`), h("p", { class: "soft" }, `From ${d.from.name}, ${d.sure}% sure`), { keep: form },
      !best1 && h("p", {}, "We can't find a journey that gets there by then, direct or with one change."),
      best1 && h("section", { class: `card ${x ? "pick" : "warn"}` },
        h("h2", { class: "leave" }, x ? "Get the " : "Nothing is that safe. The best is the ", timeOf(best1.departure), x && " at the latest"),
        h("p", {}, h("b", {}, `${sureness(best1.chance_in_time)} chance`), ` of being there by ${hm(d.by)}. `, `Due at ${hm(best1.arrival.planned)}`, best1.hub ? `, changing at ${best1.hub.name}` : ", direct", platform(best1.departure) && `, from ${platform(best1.departure).replace("Platform", "platform")}`, "."),
        warningCard(best1.warning, best1.hub ? "one of these trains" : "this train"),
        h("div", { class: "actions" }, h("a", { class: "button", href: followLink(best1.id, from, to) }, "Follow this journey"), h("a", { href: offerLink(best1, from, to) }, "See the trains"))),
      d.later.length > 0 && [h("h2", {}, "Leaving later is riskier"), h("ul", { class: "rows" }, d.later.map((y) => byRow(y, from, to)))],
      d.earlier.length > 0 && [h("h2", {}, "Leaving earlier is safer"), h("ul", { class: "rows" }, d.earlier.map((y) => byRow(y, from, to)))],
      best1 && h("p", { class: "small soft" }, "This counts late trains, missed changes and trains cancelled at the last minute. It's the time you reach the station, so add your walk.")];
  });
}

// ---- follow a journey: one place to look, and one message when the plan should change

export const store = { get: (k) => { try { return JSON.parse(localStorage.getItem(k)); } catch { return null; } }, set: (k, v) => { try { if (v) localStorage.setItem(k, JSON.stringify(v)); else localStorage.removeItem(k); } catch { /* private window: it still works on this page */ } } };
let told = new Set(); // changes of plan already told about, so that each is said once
let toldFor = "";

export function tell(title, body) {
  if (!("Notification" in window) || Notification.permission !== "granted") return;
  // phones only allow it through the service worker
  navigator.serviceWorker?.getRegistration().then((r) => { if (r) r.showNotification(title, { body, tag: "journey", icon: "icon-192.png" }); else new Notification(title, { body, tag: "journey" }); });
}

// ---- alerts that reach a closed phone. The server keeps the journey and this browser's push address
// until the journey ends; nothing here says who they belong to.

const canPush = () => "PushManager" in window && "serviceWorker" in navigator && "Notification" in window;
const needsHome = () => /iPhone|iPad/.test(navigator.userAgent) && !navigator.standalone;
let pushKey; // null when this site doesn't send any

async function askPushKey() {
  if (pushKey === undefined && canPush()) pushKey = (await get("alerts/key").catch(() => ({}))).key;
  return pushKey || null;
}

async function alertsOn(ask) {
  if ((await Notification.requestPermission()) !== "granted") return false;
  const reg = await navigator.serviceWorker.ready;
  const raw = Uint8Array.from(atob(pushKey.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
  let sub = await reg.pushManager.getSubscription();
  // an address made for another key would never be reached
  if (sub && String(new Uint8Array(sub.options.applicationServerKey || [])) !== String(raw)) { await sub.unsubscribe(); sub = null; }
  sub ||= await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: raw });
  const { endpoint, keys } = sub.toJSON();
  const r = await fetch("/api/alerts", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ phone: { endpoint, keys }, ...ask, told: [...told], extra: E.extraMin() }) });
  if (!r.ok) throw new Problem((await r.json().catch(() => ({}))).detail || "Alerts can't be turned on right now.");
  store.set("alerts", { id: (await r.json()).id, to: ask.to });
  return true;
}

export async function alertsOff() {
  const a = store.get("alerts");
  if (a) store.set("stopping", [...(store.get("stopping") || []), a.id].slice(-10));
  store.set("alerts", null);
  await stopAlerts();
}

// Alerts turned off with no signal are still on at the server, so it is told when there is one again.
async function stopAlerts() {
  for (const id of store.get("stopping") || []) {
    const r = await fetch(`/api/alerts/${id}`, { method: "DELETE" }).catch(() => null);
    if (!r?.ok) return false;
    const left = (store.get("stopping") || []).filter((x) => x !== id);
    store.set("stopping", left.length ? left : null);
  }
  return true;
}

export async function clearAll() {
  await alertsOff();
  const stopping = store.get("stopping");
  try { localStorage.clear(); sessionStorage.clear(); } catch { /* a private window kept nothing */ }
  store.set("stopping", stopping);
  askClear.click(); // the conversation can name a ticket
  await globalThis.caches?.delete("answers");
}

// the words come from the server, so a closed phone and this page say the same
const alertWords = (w) => w.alert && { ...w.alert.words, x: w.alert.pick };

function whatNow(w) {
  const from = w.board;
  if (w.stage === "arrived") return ["You've arrived", `You got to ${w.to.name} at ${hm(w.arrival.actual)}${w.arrival.late_min > 0 ? `, ${mins(w.arrival.late_min)} late` : ""}.`];
  if (["waiting", "changing"].includes(w.stage) && from.departure.status === "cancelled") return [`The ${hm(from.departure.planned)} from ${from.at} is cancelled`, ""];
  if (w.stage === "waiting") return [`Get the ${hm(from.departure.planned)} from ${from.at}`, [stateOf(from.departure), platWords(from.departure)]];
  if (w.stage === "changing") return [`Change here for the ${hm(from.departure.planned)}`, [stateOf(from.departure), platWords(from.departure)]];
  if (w.then) return [`Stay on until ${w.next.at}`, `Due there at ${hm(best(w.next.arrival))}. Then get the ${hm(best(w.then.departure))}${platform(w.then.departure) ? ` from ${platform(w.then.departure).replace("Platform", "platform")}` : ""}.`];
  return [`Stay on until ${w.to.name}`, w.next ? `Due there at ${hm(best(w.next.arrival))}.` : ""];
}

async function followPage(q) {
  const ask = { mine: q.get("mine"), from: q.get("from"), to: q.get("to") };
  here = { ...ask };
  const trip = `${ask.to}|${q.get("since") || ask.mine}`;
  if (toldFor !== trip) { told = new Set(); toldFor = trip; }
  store.set("follow", ask);
  const watched = async () => { const a = store.get("alerts"); if (!a) return false; const on = await get(`alerts/${a.id}`).then((x) => x.on, () => true); if (!on) store.set("alerts", null); return on; };
  const move = async (mine, from) => { const on = store.get("alerts"); await alertsOff(); if (on) await alertsOn({ mine, from, to: ask.to }).catch(() => null); location.replace(followLink(mine, from, ask.to) + `&since=${encodeURIComponent(q.get("since") || ask.mine)}`); };
  await live(async () => {
    const w = await get("watch", ask);
    if (w.mine !== ask.mine) Object.assign(ask, { mine: w.mine, from: w.from.crs }); // they are on the second train now
    here = { ...ask };
    store.set("follow", w.stage === "arrived" ? null : ask);
    const words = alertWords(w);
    const key = w.alert?.key;
    if (words && !told.has(key)) { told.add(key); say(`${words.title}. ${words.body}`); if (!store.get("alerts")) tell(words.title, words.body); }
    if (w.stage === "arrived") await alertsOff();
    if (w.stage === "waiting") E.nudge(w.from.crs, w.board.at, w.board.departure, ask.mine);
    const now = whatNow(w);
    E.readOut([...(words ? [words.title, words.body] : []), now[0], [now[1]].flat().join("")].filter(Boolean).join(". "));
    return { w, kept: store.get("keep") === key, key, push: await askPushKey(), on: await watched() };
  }, ({ w, kept, key, push, on }) => {
    const [title, line] = whatNow(w);
    const words = alertWords(w);
    document.title = words && !kept ? `! ${words.title}` : title;
    const c = w.plan.chance_of_making_it;
    const blocked = "Notification" in window && Notification.permission === "denied";
    const canAsk = "Notification" in window && !blocked && !on && (push || Notification.permission === "default");
    const turnOn = async (e) => {
      const b = e.currentTarget;
      b.disabled = true;
      b.textContent = "Turning alerts on…"; // a browser's first time can take half a minute
      try { if (push) await alertsOn(ask); else await Notification.requestPermission(); wake?.(true); } catch (err) { b.disabled = false; b.textContent = "Alert me if the plan changes"; say(err instanceof Problem ? err.message : "Alerts can't be turned on in this browser."); b.after(h("p", { class: "small" }, err instanceof Problem ? err.message : "Alerts can't be turned on in this browser.")); }
    };
    return [back(), h("p", { class: "soft top-line" }, `Following ${w.from.name} to ${w.to.name}`),
      words && !kept && h("section", { class: "card warn", role: "alert" }, h("h2", {}, words.title), h("p", {}, words.body), words.x && w.alert.code === "cancelled" && ticketLine(words.x.ticket),
        words.x && h("div", { class: "actions" }, h("button", { type: "button", onclick: () => move(words.x.id, w.alert.from) }, "Follow this instead"),
          w.alert.code === "missed" ? h("button", { type: "button", class: "plain", onclick: () => move(ask.mine.split("-")[1], ask.mine.split("-")[2]) }, "I caught it")
            : w.alert.code === "switch" && h("button", { type: "button", class: "plain", onclick: () => { store.set("keep", key); wake?.(true); } }, "Keep my plan"))),
      h("section", { class: "card" }, h("h1", {}, title), h("p", {}, line), w.train.why && w.stage !== "arrived" && h("p", { class: "small" }, reason(w.train.why)),
        w.stage !== "arrived" && w.trip?.likely && h("p", {}, h("b", {}, `Likely to reach ${w.to.name} at ${hm(w.trip.likely)}`), w.trip.range80[1] && `, and by ${hm(w.trip.range80[1])} 9 times in 10`, "."),
        c !== null && c !== undefined && ["waiting", "riding"].includes(w.stage) && h("p", { class: "chance left" }, signal(band(c).lamps), h("span", {}, `${percent(c)} to make the change at ${w.plan.hub.name}`))),
      w.stage === "waiting" && E.setOff(w.from.crs, w.board.at, w.board.departure),
      warningCard(w.warning, "your train"),
      w.stage !== "arrived" && E.helpers(),
      h("p", { class: "small soft" }, w.stage === "arrived" ? "" : !words || kept ? "Your plan is still the best one we can see." : ""),
      w.stage !== "arrived" && h("div", { class: "actions left" },
        canAsk && h("button", { type: "button", onclick: turnOn }, "Alert me if the plan changes"),
        on && h("button", { type: "button", class: "plain", onclick: async () => { await alertsOff(); wake?.(true); } }, "Turn alerts off"),
        h("button", { type: "button", class: "plain", onclick: async () => { store.set("follow", null); await alertsOff(); go("#/"); } }, "Stop following")),
      w.stage !== "arrived" && h("p", { class: "small soft" }, on ? "Alerts are on, so you can close this page. We keep this journey and your browser's alert address until you arrive, for 12 hours at most, then delete them."
        : needsHome() ? "Keep this page open. For alerts when it's closed, put this site on your Home Screen first and open it from there."
        : blocked ? "Keep this page open. Notifications are blocked for this site in your browser's settings."
        : "Keep this page open. It checks every 20 seconds and only interrupts you when the plan should change."),
      w.stage === "arrived" && h("p", {}, h("a", { href: offerLink(w.plan.hub ? w.plan : { ...w.plan, rids: [w.mine] }, w.from.crs, w.to.crs) }, "See how it went"))];
  }, true);
}

async function about() {
  document.title = "About the numbers";
  await live(() => get("status"), (s) => [
    h("h1", {}, "About the numbers"),
    h("p", {}, "Train times, platforms and cancellations come from National Rail's Darwin feed."),
    h("h2", {}, "Chance of making a change"),
    h("p", {}, "A model trained on past journeys works this out from the latest reports on both trains, starting 4 hours before the second train is due to leave. You make it if you have the industry's minimum change time for that station after your first train arrives. It assumes the second train runs."),
    h("p", {}, "The signal has four settings: 90% or more, 70% to 89%, 40% to 69%, and under 40%."),
    h("p", {}, h("a", { href: "#/scorecard" }, "See how often it was right"), "."),
    h("h2", {}, "Arrival forecast"),
    h("p", {}, "On a change page it is for the station where you change.", s.model_runs.arrival && " On a train page it covers 25 routes, and is worked out 60 and 15 minutes before arrival.", " It is our own estimate, beside the time in National Rail's feed. The range is set so that about 8 arrivals in 10 fall inside it."),
    h("p", {}, "Other trains, and any range with no model behind it, use the time in the live feed and how far arrivals have landed from it on past days."),
    h("h2", {}, "The usual platform"),
    h("p", {}, "When a platform hasn't been given yet, we show the one this train used on at least 7 in 10 of the past days we have. On past days it was right 98 times in 100 across the country, but only 77 to 94 at the ten biggest stations we looked at. Always check the boards."),
    h("h2", {}, "Your extra time"),
    h("p", {}, "If you ask for more time at each change, the chance is of having the official time and your extra. We compared these chances with two recorded days, and they matched what happened almost as closely as the usual ones do."),
    h("h2", {}, "Whole journey and other trains"),
    h("p", {}, "The whole-journey time counts what happens if you miss the change. We only suggest switching when the other train should still get you there at least 5 minutes sooner on a bad run."),
    h("p", {}, "\u201cWorked on 36 of the last 44 weekdays\u201d means the same two trains, with enough time to change between them, on past days we have. A day with either train cancelled doesn't count as working."),
    h("h2", {}, "Likely to leave late"),
    h("p", {}, "Most trains are made by a vehicle that has just finished another trip. When that trip is running too late to turn round in time, we say so, even while the boards still show your train on time. About half of those trains go on to leave 5 or more minutes late. Most late trains are late for other reasons, so no warning doesn't mean it will be on time."),
    h("h2", {}, "Be there by"),
    h("p", {}, "This looks for the latest journey that still gets you there with the chance you asked for. It allows for late trains, missed changes and last-minute cancellations. On days with a lot of disruption the real chance is a little lower than we say."),
    h("h2", {}, "Following a journey"),
    h("p", {}, "We look again every 20 seconds and tell you once if your train is cancelled, your change is lost, or another way should get you there at least 5 minutes sooner even on a bad run. The journey is kept in this browser. If you turn on alerts, our server keeps it too, until you arrive or for 12 hours at most."),
    h("h2", {}, "A train's record"),
    h("p", {}, "We look up the same train, by company, train number and time, on earlier weekdays, Saturdays or Sundays that we have. On time means it got in less than 5 minutes late. There are gaps in our days, so the counts are of the days we have and not of every day."),
    h("h2", {}, "Reasons"),
    h("p", {}, "The reason is the one the train company put in the live feed, in National Rail's wording from 2016. Some newer reasons have no wording there, and then we say so."),
    h("h2", {}, "Your device"),
    h("p", {}, "Saved journeys, recent searches and the last times you saw stay on this device. If you turn on alerts for a journey, we keep that journey and your browser's alert address until you arrive. Your location is only used here, to find the nearest station, and is never sent to us. With no signal you see the last times we had, marked with when that was. ", h("a", { href: "#/privacy" }, "Privacy, in full"), "."),
    h("h2", {}, "Questions"),
    h("p", {}, "Answers come from the same train data as the pages. Your question isn't stored. It can't see your booking or your ticket."),
    h("h2", {}, "What it doesn't do"),
    h("p", {}, `It covers one change, at ${s.connection_hubs.length} stations. It doesn't sell tickets, and it isn't run by a train company. Check with station staff before you rely on it.`),
    h("h2", {}, "Where the data comes from"),
    h("ul", {}, h("li", {}, away("https://www.nationalrail.co.uk/", "Powered by National Rail Enquiries"), ": live trains, and the time to allow at each station. National Rail doesn't run or endorse this site."),
      h("li", {}, "Station names and places: ", away("https://github.com/davwheat/uk-railway-stations", "uk-railway-stations"), ", under the ", away("https://opendatacommons.org/licenses/odbl/1-0/", "Open Database Licence"), ", joined to NaPTAN. Contains public sector information licensed under the ", away("https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/", "Open Government Licence v3.0"), "."),
      h("li", {}, "Past days: ", away("https://ilovetrains.co.uk/", "the community Darwin archive"), ".")),
    h("p", { class: "small soft" }, `Model versions: ${s.model_runs.arrival ? `arrival ${s.model_runs.arrival.slice(0, 8)}, ` : ""}change ${s.model_runs.connection.slice(0, 8)}.`)]);
}

const away = (href, words) => h("a", { href, target: "_blank", rel: "noopener noreferrer" }, words);

async function privacy() {
  document.title = "Privacy";
  await live(() => get("status"), ({ run_by: who }) => [
    h("h1", {}, "Privacy"),
    h("p", {}, "There's no account, no advertising and no tracking. This page says what is used, why, and for how long."),
    h("h2", {}, "Who runs this site"),
    who.name && who.contact ? h("p", {}, `${who.name}. Write to `, who.contact.includes("@") ? h("a", { href: `mailto:${who.contact}` }, who.contact) : who.contact, " about anything on this page.")
      : h("p", { class: "note" }, "No name has been set yet."),
    h("h2", {}, "What stays on your device"),
    h("p", {}, "Saved journeys, recent searches, tickets, your railcard choice, home station, usual trains, how long you take to reach a station, and the last times you saw. They are kept so that the site works the way you left it, until you remove them. ", h("a", { href: "#/saved" }, "Saved"), " has a button that clears them all. If you press the location button, your phone works out the nearest station itself, and your position is never sent to us."),
    h("h2", {}, "What our server uses"),
    h("ul", {}, h("li", {}, h("b", {}, "Your internet address. "), "It is needed to answer you, and is counted for up to an hour, in memory only, so that nobody can overload the site. We keep no log of who asked for what. Our reason in law is a legitimate interest: keeping the site running and safe."),
      h("li", {}, h("b", {}, "What you search for or ask. "), "It is used to answer you and isn't stored. When you ask about a ticket, the ticket's journey and price go with the question, and aren't stored either. If you ask for extra time at changes, that number goes with a search too. The same reason in law applies."),
      h("li", {}, h("b", {}, "Alerts, only if you turn them on. "), "We keep the journey, any extra time you asked for and the alert address your browser gives us until you arrive, turn alerts off, or 12 hours have passed. Our reason in law is your consent, and you can take it back at any time by turning alerts off.")),
    h("h2", {}, "Who else is involved"),
    h("p", {}, "The company that hosts the server. For alerts, the maker of your browser (Google, Apple, Mozilla or Microsoft) carries the message, which is sealed so that only your browser can read it. They may handle it outside the UK. We give or sell nothing to anybody else."),
    h("h2", {}, "Your rights"),
    h("p", {}, "You can ask to see, correct, delete or limit what we hold about you, to have a copy of it, or object to its use. We usually can't tell which alert is yours, so turning alerts off on your device is the quickest way to delete it. No decision about you is made by a computer here."),
    h("p", {}, "If you're unhappy with how we handle it, you can complain to the ", away("https://ico.org.uk/make-a-complaint/", "Information Commissioner's Office"), ".")]);
}

async function scorecard() {
  document.title = "How often it was right";
  const day = (d) => new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "long" }).format(new Date(`${d}T12:00:00Z`));
  const pc = (x) => `${(100 * x).toFixed(1)}%`;
  const table = (heads, body) => h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, heads.map((x) => h("th", { scope: "col" }, x)))),
    h("tbody", {}, body.map((r) => h("tr", {}, r.map((x, i) => h(i ? "td" : "th", i ? {} : { scope: "row" }, x)))))));
  const words = ["Under 40%", "40% to 69%", "70% to 89%", "90% or more"];
  await live(() => Promise.all([get("scorecard"), get("status")]).then(([c, s]) => ({ c, names: Object.fromEntries(s.connection_hubs.map((x) => [x.crs, x.name])) })), ({ c, names }) => [
    back(), h("h1", {}, "How often it was right"),
    h("p", {}, `We checked ${c.n.toLocaleString("en-GB")} forecasts from ${day(c.first_day)} to ${day(c.last_day)}, days the model hadn't learned from, all made before the first train had arrived. On average it said ${pc(c.said)} would make their change, and ${pc(c.happened)} did.`),
    h("p", { class: "soft" }, "These days were also used to choose how the model is set up, so this isn't its final test. That will use later months it has never seen."),
    h("h2", {}, "When we said this, that happened"),
    table(["We said", "Average", "Made it", "Forecasts"], c.bands.map((b) => [words[[0, 0.4, 0.7, 0.9].indexOf(b.from)], pc(b.said), pc(b.happened), b.n.toLocaleString("en-GB")])),
    c.groups && [h("h2", {}, "Trains and stations it had never met"),
    h("p", {}, "Some groups of trains, and four stations, were kept out of its training. Error is 0 for a perfect forecast. The simple rule only looks at the gap in the timetable."),
    table(["Forecasts for", "We said", "Made it", "Our error", "Simple rule"], c.groups.map((g) => [{ all: "All trains", new_trains: "Two new trains", new_stations: "New stations" }[g.name], pc(g.said), pc(g.happened), g.error.toFixed(3), g.simple_error.toFixed(3)]))],
    h("h2", {}, "How early it helps"),
    table(["Before second train", "Our error", "Simple rule"], c.leads.map((l) => [l.minutes < 60 ? `${l.minutes} minutes` : l.minutes === 60 ? "1 hour" : `${l.minutes / 60} hours`, l.error.toFixed(3), l.simple_error.toFixed(3)])),
    h("h2", {}, "By station"),
    table(["Station", "We said", "Made it", "Forecasts"], c.stations.map((s) => [names[s.crs] + (s.trained_on ? "" : " *"), pc(s.said), pc(s.happened), s.n.toLocaleString("en-GB")]).sort((a, b) => a[0].localeCompare(b[0]))),
    h("p", { class: "small soft" }, "* The model never learned from this station."),
    h("h2", {}, "By day"),
    table(["Day", "We said", "Made it", "Forecasts"], c.days.map((d) => [day(d.day), pc(d.said), pc(d.happened), d.n.toLocaleString("en-GB")])),
    h("p", { class: "small soft" }, `Model version ${c.run_id.slice(0, 8)}.`)]);
}

const back = () => null; // the bar at the top has it
let cameFrom = false;
const backButton = document.getElementById("back");
const shareButton = document.getElementById("share");
backButton.append(icon("back"));
shareButton.append(icon("share"));
backButton.addEventListener("click", () => { if (cameFrom) history.back(); else go("#/"); });
shareButton.addEventListener("click", async () => {
  const what = { title: document.title, url: location.href };
  try {
    if (navigator.share) await navigator.share(what);
    else { await navigator.clipboard.writeText(what.url); say("Link copied"); shareButton.classList.add("done"); setTimeout(() => shareButton.classList.remove("done"), 2000); }
  } catch { /* they closed the share sheet */ }
});

// ---- draw now, then again whenever the answer changes; keep the last answer if a refresh fails

export async function live(load, draw, always = false) {
  const mine = turn;
  let shown = "";
  const pull = async (first) => {
    try {
      const data = await load();
      if (mine !== turn) return;
      const text = JSON.stringify(data, (k, v) => (k === "freshness" || k === "searched_from" || k === "now" ? undefined : v));
      if (text === shown) return;
      shown = text;
      paint(draw(data));
    } catch (e) {
      if (mine !== turn) return;
      if (!(e instanceof Problem)) console.error(e);
      const why = e instanceof Problem ? e.message : "This page couldn't be shown. Start a new search.";
      if (first && !shown) paint([h("h1", {}, "That didn't work"), h("p", {}, why), h("p", {}, h("a", { href: "#/" }, "Start a new search"))]);
      else { alertBar.hidden = false; alertBar.textContent = `${why} You're seeing the last update.`; }
    }
  };
  const again = async (redraw) => {
    if (mine !== turn) return;
    clearTimeout(timer);
    if (redraw === true) shown = "";
    if (always || !document.hidden) await pull(false);
    clearTimeout(timer);
    if (mine === turn) timer = setTimeout(again, REFRESH_MS);
  };
  await pull(true);
  if (mine !== turn) return;
  wake = again;
  timer = setTimeout(again, REFRESH_MS);
}
export const wakeNow = () => wake?.(true);

main.addEventListener("click", (e) => { const d = e.target.closest?.("summary")?.parentElement; if (d) d.dataset.touched = ""; });
function paint(parts) {
  const href = main.contains(document.activeElement) ? document.activeElement.getAttribute("href") : null;
  const flat = parts.flat(9).filter(Boolean);
  // a list somebody opened or closed stays that way when the times change
  const name = (d) => d.querySelector("summary")?.textContent.replace(/\d+/g, "");
  const was = new Map([...main.querySelectorAll("details[data-touched]")].map((d) => [name(d), d.open]));
  for (const d of flat.flatMap((x) => (x.querySelectorAll ? [x, ...x.querySelectorAll("details")] : []))) if (d.tagName === "DETAILS" && was.has(name(d))) { d.open = was.get(name(d)); d.dataset.touched = ""; }
  const kept = flat.find((x) => x.keep)?.keep;
  if (kept && kept.parentNode === main) {
    // the form stays where it is so that typing in it is never interrupted
    for (const el of [...main.children]) if (el !== kept) el.remove();
    let before = true;
    for (const x of flat) {
      if (x.keep) before = false;
      else if (before) kept.before(x);
      else main.append(x);
    }
  } else main.replaceChildren(...flat.map((x) => x.keep || x));
  if (href) [...main.querySelectorAll("a")].find((a) => a.getAttribute("href") === href)?.focus({ preventScroll: true });
}

// ---- questions about the train on the page

export const looking = (journey) => { here = journey; };
let here = {}; // the journey the page is about, which a question is taken to mean
let last = null; // the last answer, so that the same one is not given twice as if it were news

const askLog = h("div", { class: "asked", role: "log", "aria-live": "polite" });
const askBox = h("input", { id: "ask", type: "text", maxlength: "300", autocomplete: "off", enterkeyhint: "send", placeholder: "Ask, or type a train number" });
const askTry = h("div", { class: "tries" });
const askNote = h("p", { class: "small" }); // whether these are live times
const askClear = h("button", { type: "button", class: "plain", hidden: true, onclick: () => { askLog.replaceChildren(); last = null; chat = {}; here = {}; chatAbout = ""; choices = []; again = null; after = null; suggest(); askBox.focus(); } }, "Clear");
const askHint = h("p", { class: "soft" });
const askHello = h("div", { class: "hello" }, h("h2", {}, "What do you want to know?"), askHint);
const askScroll = h("div", { class: "chat" }, askHello, askLog);
const askPage = h("section", { class: "ask", "aria-label": "Ask about your train" },
  h("header", { class: "asktop" }, h("button", { type: "button", class: "backchat", "aria-label": "Back", onclick: () => { if (cameFrom) history.back(); else go("#/"); } }, icon("back")),
    h("div", {}, h("h1", {}, "Ask"), askNote), askClear),
  askScroll,
  h("div", { class: "asker" }, askTry,
    h("form", { onsubmit: (e) => { e.preventDefault(); ask(askBox.value.trim()); } }, h("label", { for: "ask", class: "sr" }, "Your question"), askBox, h("button", { type: "submit", "aria-label": "Send" }, icon("send"))),
    h("p", { class: "small askcredit" }, h("a", { class: "credit", href: "https://www.nationalrail.co.uk/", target: "_blank", rel: "noopener noreferrer" }, "Powered by National Rail Enquiries"))));
let chat = {}; // the journey the conversation is about, kept while other pages are looked at
let chatAbout = "";
let choices = []; // tickets to choose from, when we asked which one
let again = null; // and what was asked about them
let after = null; // when the last train spoken of leaves, for "the one after that"
const TABS = [["/", "plan", "Plan"], ["/board", "board", "Stations"], ["/tickets", "ticket", "Tickets"], ["/saved", "save", "Saved"], ["/ask", "ask", "Ask"]];
const tabs = document.getElementById("tabs");
tabs.append(...TABS.map(([p, i, t]) => h("a", { href: `#${p}` }, icon(i), t)));

function askAbout(journey, title) {
  document.title = "Ask";
  if (Object.values(journey).some(Boolean) && ["mine", "from", "to"].some((k) => (journey[k] || null) !== (chat[k] || null))) {
    // answers about one train must not pass for answers about another
    if (askLog.lastChild?.className === "turnto") askLog.lastChild.remove();
    if (askLog.children.length) askLog.append(h("p", { class: "turnto" }, `Now about: ${title}`));
    chat = journey;
    chatAbout = title;
    last = after = null;
  }
  here = chat;
  main.replaceChildren(askPage);
  fit();
  noteMode();
  get("status").then(noteMode, () => null);
  suggest();
  askScroll.scrollTop = askScroll.scrollHeight;
  // on a phone the keyboard would cover the suggestions
  if (matchMedia("(pointer: fine)").matches) askBox.focus();
}

function noteMode() {
  // short enough for one line on a phone: "Replay of 8 October, not live. 19:36"
  const replay = () => `${modeBar.dataset.label.split(". ")[0].replace(/of \w+ /, "of ").replace(/ 20\d\d$/, "")}, not live. ${hm(nowMs())}`;
  askNote.textContent = !alertBar.hidden ? alertBar.textContent : !clock ? "" : modeBar.hidden ? "Live train times" : replay();
}

// the keyboard covers part of the screen, and the box to type in has to stay above it
function fit() {
  const v = window.visualViewport;
  if (!v || !document.body.classList.contains("asking")) return;
  askPage.style.height = `${v.height}px`;
  askPage.style.top = `${v.offsetTop}px`;
  askScroll.scrollTop = askScroll.scrollHeight;
}
window.visualViewport?.addEventListener("resize", fit);
window.visualViewport?.addEventListener("scroll", fit);

function suggest() {
  const held = T.tickets();
  const tries = choices.length ? choices
    : held.some((t) => !here.mine || t.mine === here.mine) ? ["Can I get a refund?", "When will I arrive?", "Is my train cancelled?"]
      : here.mine?.includes("-") ? ["Will I make my change?", "When will I arrive?", "Should I take another train?"]
    : here.mine ? ["Where is my train?", "When will it arrive?", "Is it cancelled?"]
      : ["Next train from Leeds to York", "My train is cancelled, can I use my ticket on another?"];
  askHint.textContent = chatAbout ? `You were looking at ${chatAbout.replace(/^! /, "")}. Ask about that, or about any other train.` : "Ask in your own words about a train, a change, a cancellation or your ticket.";
  askHello.hidden = askLog.children.length > 0;
  askClear.hidden = !askHello.hidden;
  askTry.replaceChildren(...tries.map((t) => h("button", { type: "button", class: "plain", onclick: () => ask(t) }, t)));
}

async function ask(text) {
  if (text.length < 2) return askBox.focus();
  askBox.value = "";
  const said = h("div", { class: "a" }, "Checking…");
  askLog.append(h("p", { class: "q" }, text), said);
  suggest();
  askScroll.scrollTop = askScroll.scrollHeight;
  const page = Object.fromEntries(Object.entries(here).filter(([, v]) => v));
  let r = null;
  try {
    const res = await fetch("/api/ask", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text, page, tickets: T.forChat(), again, after, extra: E.extraMin() }), signal: AbortSignal.timeout(15000) });
    r = await res.json();
    if (!res.ok) throw new Problem(typeof r.detail === "string" ? r.detail : "Try asking that another way.");
  } catch (e) {
    said.replaceChildren(h("p", {}, e instanceof Problem ? e.message : "We can't reach the train data. Try again in a moment."));
    askScroll.scrollTop = askScroll.scrollHeight;
    return;
  }
  choices = r.choices || [];
  again = r.again || null;
  after = r.after || after;
  showMode(r.freshness);
  if (Object.values(r.page).some(Boolean)) here = chat = r.page;
  const same = last && last.answer === r.answer;
  said.replaceChildren(h("p", {}, same ? `Nothing has changed since ${last.at}. ${r.answer}` : r.answer),
    ...(r.freshness.partial && !r.freshness.filled ? [h("p", { class: "small care" }, "Some of today's trains are missing from our list, so there may be others, and a later last train.")] : []),
    ...r.links.map((l) => h("p", { class: "small" }, h("a", l.href.startsWith("#") ? { href: l.href } : { href: l.href, target: "_blank", rel: "noopener noreferrer" }, l.text))));
  last = { answer: r.answer, at: same ? last.at : hm(r.freshness.now) };
  suggest();
  noteMode();
  askScroll.scrollTop = askScroll.scrollHeight;
}

function route(e) {
  turn++;
  const from = [here, document.title];
  here = {};
  if (!location.hash.startsWith("#/follow")) E.quiet();
  clearTimeout(timer);
  wake = null;
  say("");
  cameFrom ||= !!e;
  const [path, query] = (location.hash.slice(1) || "/").split("?");
  const q = new URLSearchParams(query);
  alertBar.hidden = true;
  if (path !== "/" && path !== "/ask") main.replaceChildren(h("p", { class: "soft", role: "status" }, "Getting train times…"));
  if (e) { scrollTo(0, 0); main.focus({ preventScroll: true }); }
  document.body.classList.toggle("home", path === "/");
  document.body.classList.toggle("asking", path === "/ask");
  const root = TABS.some(([p]) => p === path);
  backButton.hidden = root;
  shareButton.hidden = root || ["/scorecard", "/about", "/privacy", "/settings", "/home"].includes(path);
  // a journey's own pages belong to Plan
  const tab = root ? path : ["/about", "/privacy", "/scorecard", "/network", "/settings", "/help"].includes(path) ? "/saved" : ["/ticket", "/book", "/book/check", "/season"].includes(path) ? "/tickets" : "/";
  [...tabs.querySelectorAll("a")].forEach((a) => { if (a.getAttribute("href") === `#${tab}`) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current"); });
  if (path === "/search") search(q);
  else if (path.startsWith("/train/")) train(path.slice(7), q);
  else if (path === "/change") change(q);
  else if (path === "/ahead") aheadPage(q);
  else if (path === "/plan") planPage(q);
  else if (path.startsWith("/bus/")) busPage(path.slice(5), q);
  else if (path === "/by") byPage(q);
  else if (path === "/follow") followPage(q);
  else if (path === "/board") X.boardPage(q);
  else if (path === "/usual") X.usualPage(q);
  else if (path === "/last") X.lastPage(q);
  else if (path === "/network") X.networkPage();
  else if (path === "/map") X.mapPage(q);
  else if (path === "/tickets") T.ticketsPage(q);
  else if (path === "/ticket") T.ticketPage(q);
  else if (path === "/book") T.bookPage(q);
  else if (path === "/book/check") T.checkPage();
  else if (path === "/season") T.seasonPage(q);
  else if (path === "/saved") X.savedPage();
  else if (path === "/ask") askAbout(...from);
  else if (path === "/about") about();
  else if (path === "/privacy") privacy();
  else if (path === "/settings") E.settingsPage();
  else if (path === "/help") E.helpPage(q);
  else if (path === "/home") E.homePage(q);
  else if (path === "/meet") E.meetPage(q);
  else if (path === "/scorecard") scorecard();
  else home();
}
addEventListener("hashchange", route);
addEventListener("online", stopAlerts);
stopAlerts();
document.addEventListener("visibilitychange", () => { if (!document.hidden) wake?.(); });
document.querySelector(".skip").addEventListener("click", (e) => { e.preventDefault(); main.focus(); });
if ("serviceWorker" in navigator) navigator.serviceWorker.register("sw.js").catch(() => { /* a private window: the site works without it */ });
route();
