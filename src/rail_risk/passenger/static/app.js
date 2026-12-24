// The pages. Everything shown comes from /api; text is only ever set as text, never as HTML.
const REFRESH_MS = 20000;
const main = document.getElementById("main");
const modeBar = document.getElementById("mode");
const alertBar = document.getElementById("alert");
let clock = null; // {at: epoch ms the server gave, got: performance.now()}
let timer = 0;
let wake = null; // refreshes the page on show at once
let turn = 0; // a page that has been left must not draw over the next one

function h(tag, attrs = {}, ...kids) {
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

class Problem extends Error {}

async function get(path, params = {}) {
  const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v));
  let r;
  try {
    r = await fetch(`/api/${path}?${q}`, { signal: AbortSignal.timeout(15000) });
  } catch {
    throw new Problem("We can't reach the train data. Check your connection and try again.");
  }
  const body = await r.json().catch(() => ({}));
  if (!r.ok) {
    throw new Problem(typeof body.detail === "string" ? body.detail : "Something in that link isn't right. Start a new search.");
  }
  const f = body.freshness || (path === "status" ? body : null);
  if (f) showMode(f);
  return body;
}

function showMode(f) {
  clock = { at: Date.parse(f.now), got: performance.now() };
  modeBar.hidden = f.mode === "live";
  modeBar.dataset.label = f.label || "";
  tick();
  alertBar.hidden = !f.stale;
  if (f.stale) alertBar.textContent = `Times may be out of date: ${f.stale_reason}.`;
}

const nowMs = () => (clock ? clock.at + performance.now() - clock.got : Date.now());
const ukTime = new Intl.DateTimeFormat("en-GB", { timeZone: "Europe/London", hour: "2-digit", minute: "2-digit" });
const ukDay = new Intl.DateTimeFormat("en-CA", { timeZone: "Europe/London", year: "numeric", month: "2-digit", day: "2-digit" });
const hm = (iso) => (iso ? ukTime.format(new Date(iso)) : "");
const mins = (n) => `${n} minute${Math.abs(n) === 1 ? "" : "s"}`;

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
const percent = (p) => (p > 0.99 ? ">99%" : p < 0.01 ? "<1%" : `${Math.round(p * 100)}%`);
const signal = (lamps) => h("span", { class: "signal", "aria-hidden": "true" }, lamps.map((l) => h("i", { class: l && `on-${l}` })));

function chanceChip(c) {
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

const best = (s) => s.actual || s.expected || s.planned;
const moved = (s) => hm(best(s)) !== hm(s.planned);
const heard = (text) => h("span", { class: "sr" }, text);
const timeOf = (s) => (moved(s) ? [heard("planned "), h("span", { class: "was" }, hm(s.planned)), heard(", now"), " ", hm(best(s))]
  : s.status === "cancelled" ? [heard("cancelled "), hm(s.planned)] : hm(s.planned));
const say = (text) => { const el = document.getElementById("say"); if (el.textContent !== text) el.textContent = text; };

function stateOf(s) {
  if (s.status === "cancelled") return h("span", { class: "stop" }, "Cancelled");
  if (s.status === "delayed_no_estimate") return h("span", { class: "late" }, "Delayed, no new time yet");
  const verb = { arrived: "Arrived", departed: "Left", expected: "Expected", scheduled: "" }[s.status];
  if (!verb) return h("span", {}, "No live update yet");
  if (s.late_min > 0) return h("span", { class: "late" }, `${verb} ${hm(best(s))}, ${mins(s.late_min)} late`);
  if (s.late_min < 0) return h("span", {}, `${verb} ${hm(best(s))}, ${mins(-s.late_min)} early`);
  return h("span", {}, s.status === "expected" ? "On time" : `${verb} on time`);
}
const shortState = (s) => (["departed", "expected"].includes(s.status) && s.late_min > 0
  ? h("span", { class: "late" }, `${s.status === "departed" ? "Left" : "Running"} ${s.late_min} min late`) : stateOf(s));
const platform = (s) => (s.platform && s.status !== "cancelled" ? `Platform ${s.platform}` : null);

// ---- station box with suggestions

function stationField(id, label, start) {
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
  const pick = (s) => { picked = s; input.value = s.name; error(null); close(); };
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
  input.addEventListener("input", () => { picked = null; error(null); clearTimeout(wait); wait = setTimeout(show, 150); });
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
    el: h("div", { class: "field" }, h("label", { for: id }, label), input, list, err),
    input, error,
    get: () => picked,
    set: (s) => { picked = s; input.value = s ? s.name : ""; error(null); },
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

function searchForm(from, to, at) {
  const a = stationField("from", "From", from);
  const b = stationField("to", "To", to);
  const time = h("input", { id: "at", type: "time", value: at ? at.slice(11, 16) : "" });
  const note = h("p", { class: "err", role: "alert", hidden: true });
  const submit = async (e) => {
    e.preventDefault();
    note.hidden = true;
    try {
      const [s, t] = [await a.settle(), await b.settle()];
      if (!s) return a.input.focus();
      if (!t) return b.input.focus();
      if (s.crs === t.crs) { b.error("Choose a different station from where you start."); return b.input.focus(); }
      go(`#/search?${new URLSearchParams({ from: s.crs, to: t.crs, ...(time.value ? { at: dated(time.value) } : {}) })}`);
    } catch (x) { note.textContent = x.message; note.hidden = false; }
  };
  return h("form", { class: "card", novalidate: true, onsubmit: submit },
    a.el, b.el,
    h("div", { class: "field" }, h("label", { for: "at" }, "Leaving after (blank for now)"), time),
    h("div", { class: "actions" },
      h("button", { type: "submit" }, "Find trains"),
      h("button", { type: "button", class: "plain", onclick: () => { const x = a.get(); a.set(b.get()); b.set(x); } }, "Swap")),
    note);
}

// A clock time far behind now means tomorrow: 00:20 asked at 22:00.
function dated(time) {
  const today = ukDay.format(nowMs());
  const [h1, m1] = time.split(":").map(Number);
  const [h2, m2] = ukTime.format(nowMs()).split(":").map(Number);
  const back = h2 * 60 + m2 - h1 * 60 - m1;
  const day = back > 720 ? ukDay.format(nowMs() + 86400000) : today;
  return `${day}T${time}`;
}

function go(hash) { if (location.hash === hash) route(); else location.hash = hash; }

// ---- pages

function home() {
  document.title = "Will I make my change?";
  main.replaceChildren(
    h("h1", {}, "Will I make my change?"),
    h("p", { class: "soft" }, "Enter your journey to see each train and your chance of catching the next one. Chances start 4 hours ahead and update as trains run."),
    searchForm(),
    h("p", { class: "small" }, "Try ", h("a", { href: "#/search?from=AST&to=EUS" }, "Aston to London Euston"), " or ", h("a", { href: "#/search?from=HGT&to=NCL" }, "Harrogate to Newcastle"), "."), h("p", { class: "small soft", id: "where" }));
  get("status").then((s) => {
    const at = document.getElementById("where");
    if (at) at.textContent = `Covers changes at ${s.connection_hubs.length} stations: ${s.connection_hubs.map((x) => x.name).sort().join(", ")}.`;
  }).catch((e) => { alertBar.hidden = false; alertBar.textContent = e.message; });
}

function changeRow(c, from, to) {
  return h("li", {}, h("a", { class: "row", href: `#/change?${new URLSearchParams({ inbound: c.inbound_rid, outbound: c.outbound_rid, hub: c.hub.crs, from, to })}` },
    h("span", {},
      h("span", { class: "times" }, timeOf(c.start), " to ", timeOf(c.finish)), h("br"),
      h("span", { class: "small" }, `Change at ${c.hub.name}`), h("br"),
      h("span", { class: "small soft" }, `Arrive ${hm(best(c.inbound))}, leave ${hm(best(c.outbound))} (${c.expected_gap_min} min)`)),
    chanceChip(c)));
}

function trainRow(t) {
  const off = t.departure.status === "cancelled" || t.arrival.status === "cancelled";
  return h("li", {}, h("a", { class: "row", href: `#/train/${t.rid}` },
    h("span", {},
      h("span", { class: "times" }, off ? h("span", { class: "was" }, `${hm(t.departure.planned)} to ${hm(t.arrival.planned)}`) : [timeOf(t.departure), " to ", timeOf(t.arrival)]), h("br"),
      h("span", { class: "small soft" }, `${t.operator} to ${t.destination}`)),
    h("span", { class: "small chance" }, h("span", {}, off ? h("span", { class: "stop" }, "Cancelled") : shortState(t.departure), platform(t.departure) && [h("br"), platform(t.departure)]))));
}

async function search(q) {
  const ask = { from: q.get("from"), to: q.get("to"), at: q.get("at") };
  let form = null;
  await live(async () => {
    const [d, c] = await Promise.all([get("trains", ask), get("changes", ask)]);
    return { d, c };
  }, ({ d, c }) => {
    document.title = `${d.from.name} to ${d.to.name}`;
    form ||= h("details", { class: "again" }, h("summary", {}, "Change this search"), searchForm(d.from, d.to, ask.at));
    const when = ask.at ? `Leaving after ${hm(d.searched_from)}` : "Leaving from now";
    const direct = [h("h2", {}, "Direct trains"),
      d.trains.length ? h("ul", { class: "rows" }, d.trains.map(trainRow)) : h("p", { class: "soft" }, "No direct trains in the next two hours of departures.")];
    const change = [h("h2", {}, "With one change"),
      c.changes.length ? h("ul", { class: "rows" }, c.changes.map((x) => changeRow(x, d.from.crs, d.to.crs)))
        : h("p", { class: "soft" }, "No journey found with one change at a station we cover."),
      c.cancelled_first_trains > 0 && h("p", { class: "small soft" }, "Journeys that start with a cancelled train are left out.")];
    return [h("h1", {}, `${d.from.name} to ${d.to.name}`), h("p", { class: "soft" }, when), { keep: form },
      ...(d.trains.length ? [direct, change] : [change, direct])];
  });
}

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
      h("li", {}, `Between ${hm(f.range80[0])} and ${hm(f.range80[1])}, 8 times in 10`),
      h("li", {}, `Timetable: ${hm(planned)}`),
      f.p_15_late !== undefined && h("li", {}, `${percent(f.p_15_late)} chance of being 15 minutes late or more`)),
    h("p", { class: "small soft" }, `Worked out at ${hm(f.scored_at)}.`, f.uncertain && " Train data was patchy then, so trust this less."));
}

function callRow(c, last) {
  const s = last ? c.arrival || c.departure : c.departure || c.arrival;
  const past = !!(c.departure?.actual || (last && c.arrival?.actual));
  return h("li", { class: past && "past" }, h("span", { class: `t ${s.status === "cancelled" ? "was" : ""}` }, hm(s.planned)),
    h("span", {}, c.name), h("span", { class: "plat" }, platform(s)), h("span", { class: "state" }, stateOf(s)));
}

async function train(rid) {
  await live(() => get(`train/${encodeURIComponent(rid)}`), (t) => {
    const end = t.calls.at(-1);
    const first = t.calls[0];
    const title = `${hm((first.departure || first.arrival).planned)} ${first.name} to ${end.name}`;
    document.title = title;
    const p = t.prediction;
    return [back(), h("h1", {}, title), h("p", { class: "soft" }, t.operator),
      t.cancelled && h("p", { class: "stop" }, "This train is cancelled."),
      t.part_cancelled && h("p", { class: "care" }, "This train is cancelled at some stops."),
      p.items.length ? p.items.map((f) => { const c = t.calls.findLast((x) => x.crs === f.destination && x.arrival); return forecastCard(f, c.name, c.arrival.planned); })
        : !t.cancelled && h("p", { class: "soft" }, `No arrival forecast. ${p.why_none}`),
      h("ol", { class: "calls" }, t.calls.map((c, i) => callRow(c, i === t.calls.length - 1)))];
  });
}

function sentence(c) {
  const need = `the ${mins(c.minutes_needed)} the timetable allows for this change`;
  if (c.outbound.status === "departed") return `It left at ${hm(c.outbound.actual)}.`;
  if (c.chance_of_making_it === null) return c.first_score_at ? `${c.why_none} Come back at ${hm(c.first_score_at)}.` : c.why_none;
  return `This is the chance of having ${need} before the second train leaves. You may be quicker or slower than that.`;
}

const changeLink = (ask, over) => `#/change?${new URLSearchParams(Object.entries({ ...ask, ...over }).filter(([, v]) => v))}`;

function advice(c, ask) {
  const s = c.safer_start;
  const next = c.if_missed;
  if (!s && !next.length) return ask.to ? h("section", { class: "card" }, h("h3", {}, "If you miss it"), h("p", {}, "No later direct train leaves in the 2 hours after this one. Ask station staff about other routes.")) : null;
  return h("section", { class: "card" },
    s && [h("h3", {}, "A safer start"), h("p", {}, "Take the ", h("a", { href: changeLink(ask, { inbound: s.inbound_rid }) }, `${hm(best(s.departure))} instead`), ` and your chance of making this change is ${percent(s.chance_of_making_it)}.`)],
    next.length > 0 && [h("h3", {}, c.outbound.status === "departed" || c.outbound.status === "cancelled" ? "Next trains" : "If you miss it"),
      h("ul", { class: "nexts" }, next.map((n) => h("li", {},
        h("a", { href: changeLink(ask, { outbound: n.rid }) }, h("b", {}, timeOf(n.departure)), " arriving ", timeOf(n.arrival)),
        h("span", { class: "small soft" }, n.operator, platform(n.departure) && `, ${platform(n.departure).toLowerCase()}`),
        h("span", { class: "small" }, n.chance_of_making_it === null ? `${n.expected_gap_min} min to change` : `${percent(n.chance_of_making_it)} to make it`))))]);
}

async function change(q) {
  const ask = Object.fromEntries(["inbound", "outbound", "hub", "from", "to"].map((k) => [k, q.get(k)]));
  await live(() => get("change", ask), (c) => {
    const p = c.chance_of_making_it;
    const b = p === null ? { word: c.outbound.status === "departed" ? "The second train has left" : c.off ? "This change won't work" : "Not worked out yet", tone: "", lamps: ["", "", ""] } : band(p);
    const title = `Changing at ${c.hub.name}`;
    document.title = p === null ? title : `${percent(p)}: ${title}`;
    say(p === null ? `${b.word}. ${c.why_none || ""}` : `${percent(p)} chance of making it. ${b.word}.`);
    const leg = (name, t, s, verb) => {
      const end = t.calls.at(-1).name;
      return h("section", { class: "card" }, h("h3", {}, name), h("p", { class: "small soft" }, `${t.operator} from ${t.calls[0].name} to ${end}`),
        h("div", { class: "times" }, `${verb} `, timeOf(s)), h("p", { class: "small" }, stateOf(s), platform(s) && [h("br"), platform(s)]),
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
      advice(c, ask),
      h("div", { class: "legs" }, leg("First train", c.inbound_train, c.inbound, "Arrives"), leg("Second train", c.outbound_train, c.outbound, "Leaves")),
      c.arrival_range && forecastCard({ likely: c.arrival_range[1], range80: [c.arrival_range[0], c.arrival_range[2]], scored_at: c.scored_at, uncertain: c.uncertain }, c.hub.name, c.inbound.planned)];
  });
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
    h("p", {}, "On a change page it is for the station where you change. On a train page it covers 25 routes, and is worked out 60 and 15 minutes before arrival. The range is set so that about 8 arrivals in 10 fall inside it."),
    h("h2", {}, "What it doesn't do"),
    h("p", {}, `It covers one change, at ${s.connection_hubs.length} stations. It doesn't sell tickets, and it isn't run by a train company. Check with station staff before you rely on it.`),
    h("p", { class: "small soft" }, `Model versions: arrival ${s.model_runs.arrival.slice(0, 8)}, change ${s.model_runs.connection.slice(0, 8)}.`)]);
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

const back = () => h("a", { class: "back", href: "#/", onclick: (e) => { if (cameFrom) { e.preventDefault(); history.back(); } } }, "Back");
let cameFrom = false;

// ---- draw now, then again whenever the answer changes; keep the last answer if a refresh fails

async function live(load, draw) {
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
  const again = async () => {
    if (mine !== turn) return;
    clearTimeout(timer);
    if (!document.hidden) await pull(false);
    clearTimeout(timer);
    if (mine === turn) timer = setTimeout(again, REFRESH_MS);
  };
  await pull(true);
  if (mine !== turn) return;
  wake = again;
  timer = setTimeout(again, REFRESH_MS);
}

function paint(parts) {
  const href = main.contains(document.activeElement) ? document.activeElement.getAttribute("href") : null;
  const flat = parts.flat(9).filter(Boolean);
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

function route(e) {
  turn++;
  clearTimeout(timer);
  wake = null;
  say("");
  cameFrom ||= !!e;
  const [path, query] = (location.hash.slice(1) || "/").split("?");
  const q = new URLSearchParams(query);
  alertBar.hidden = true;
  if (path !== "/") main.replaceChildren(h("p", { class: "soft", role: "status" }, "Getting train times…"));
  if (e) { scrollTo(0, 0); main.focus({ preventScroll: true }); }
  document.body.classList.toggle("home", path === "/");
  if (path === "/search") search(q);
  else if (path.startsWith("/train/")) train(path.slice(7));
  else if (path === "/change") change(q);
  else if (path === "/about") about();
  else if (path === "/scorecard") scorecard();
  else home();
}
addEventListener("hashchange", route);
document.addEventListener("visibilitychange", () => { if (!document.hidden) wake?.(); });
document.querySelector(".skip").addEventListener("click", (e) => { e.preventDefault(); main.focus(); });
route();
