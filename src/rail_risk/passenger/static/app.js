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

function searchForm(from, to, at, by) {
  const a = stationField("from", "From", from);
  const b = stationField("to", "To", to);
  const time = h("input", { id: "at", type: "time", value: at ? at.slice(11, 16) : "" });
  const kind = h("select", { id: "kind", onchange: () => { sureField.hidden = kind.value !== "by"; time.required = kind.value === "by"; } },
    h("option", { value: "at" }, "Leaving after"), h("option", { value: "by" }, "Be there by"));
  const sure = h("select", { id: "sure" }, [[80, "80% sure"], [90, "90% sure"], [95, "95% sure"]].map(([v, t]) => h("option", { value: v }, t)));
  const sureField = h("div", { class: "field", hidden: !by }, h("label", { for: "sure" }, "How sure do you need to be?"), sure);
  sure.value = by || "90";
  kind.value = by ? "by" : "at";
  const note = h("p", { class: "err", role: "alert", hidden: true });
  const submit = async (e) => {
    e.preventDefault();
    note.hidden = true;
    try {
      const [s, t] = [await a.settle(), await b.settle()];
      if (!s) return a.input.focus();
      if (!t) return b.input.focus();
      if (s.crs === t.crs) { b.error("Choose a different station from where you start."); return b.input.focus(); }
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
    sureField,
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
    store.get("follow") && h("p", {}, h("a", { class: "button", href: followLink(store.get("follow").mine, store.get("follow").from, store.get("follow").to) }, "Back to the journey you're following")),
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
      h("span", { class: "small soft" }, `Arrive ${hm(best(c.inbound))}, leave ${hm(best(c.outbound))} (${c.expected_gap_min} min)`),
      c.past && [h("br"), h("span", { class: "small soft" }, pastText(c.past))]),
    chanceChip(c)));
}

const pastText = (p) => `Worked on ${p.made} of the last ${p.days} ${p.day_kind}s`;
const maybe = (promise) => promise.catch((e) => { if (e instanceof Problem) return null; throw e; });
const offerLink = (x, from, to) => (x.hub
  ? `#/change?${new URLSearchParams({ inbound: x.rids[0], outbound: x.rids[1], hub: x.hub.crs, from, to })}`
  : `#/train/${x.rids[0]}?${new URLSearchParams({ from, to })}`);
const ticketTone = { accepted: "go", ask: "care", check: "soft" };
const ticketLine = (t) => h("span", { class: `small ${ticketTone[t.code]}` }, t.text);

// one other way to travel: when it leaves, when it is likely to arrive, and whether the ticket is good
function offer(x, from, to) {
  return h("li", {},
    h("a", { href: offerLink(x, from, to) }, h("b", {}, timeOf(x.departure)), ` arriving about ${hm(x.trip?.likely || best(x.arrival))}`),
    h("span", { class: "small soft" }, x.operators.join(", then "), x.hub && `, changing at ${x.hub.name}`, platform(x.departure) && `, ${platform(x.departure).toLowerCase()}`),
    ticketLine(x.ticket));
}

const ruleLink = (r) => h("p", { class: "small soft" }, "From ", h("a", { href: r.url, target: "_blank", rel: "noopener noreferrer" }, "National Rail's ticket rule"), " for cancelled trains, which doesn't cover delays.");

// stay, switch, or what to take when the train is cancelled
function choice(o) {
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
function claimCard(c) {
  if (!c || !(c.cancelled || c.late_min >= 15)) return null;
  const day = new Intl.DateTimeFormat("en-GB", { timeZone: "Europe/London", dateStyle: "long" }).format(new Date(c.planned_departure));
  const rows = [["Journey", `${c.from} to ${c.to}`], ["Date", day], ["Train", c.trains.map((t) => t.operator).join(", then ")],
    ["Planned", `${hm(c.planned_departure)} to ${hm(c.planned_arrival)}`],
    ["Arrived", c.actual_arrival ? `${hm(c.actual_arrival)}, ${mins(c.late_min)} late` : "Add the time you got there"],
    ["Reason", c.cancelled ? "Train cancelled" : c.counted_on === "next_train" ? "Missed the change, took the next train" : "Train late"]];
  const copy = h("button", { type: "button", class: "plain", onclick: async () => {
    try { await navigator.clipboard.writeText(rows.map(([k, v]) => `${k}: ${v}`).join("\n")); copy.textContent = "Copied"; } catch { copy.textContent = "Select the text to copy it"; }
  } }, "Copy these details");
  return h("section", { class: "card" }, h("h3", {}, "Claim for this delay"),
    h("p", { class: "small" }, c.cancelled && c.late_min === null ? `Your delay is counted from ${hm(c.planned_arrival)}, when you should have arrived. ${c.rule.text}` : c.rule.text),
    h("dl", { class: "facts" }, rows.map(([k, v]) => h("div", {}, h("dt", {}, k), h("dd", {}, v)))),
    h("div", { class: "actions" }, copy, c.rule.url && h("a", { href: c.rule.url, target: "_blank", rel: "noopener noreferrer" }, `Go to ${c.rule.company}'s claim page`)),
    h("p", { class: "small soft" }, "You send the claim yourself, with your ticket.", c.rule.claim_within_days && ` Claim within ${c.rule.claim_within_days} days.`));
}

function trainRow(t, from, to, instead) {
  const off = t.departure.status === "cancelled" || t.arrival.status === "cancelled";
  return h("li", {}, h("a", { class: "row", href: `#/train/${t.rid}?${new URLSearchParams({ from, to })}` },
    h("span", {},
      h("span", { class: "times" }, off ? h("span", { class: "was" }, `${hm(t.departure.planned)} to ${hm(t.arrival.planned)}`) : [timeOf(t.departure), " to ", timeOf(t.arrival)]), h("br"),
      h("span", { class: "small soft" }, `${t.operator} to ${t.destination}`)),
    h("span", { class: "small chance" }, h("span", {}, off ? h("span", { class: "stop" }, "Cancelled") : shortState(t.departure), platform(t.departure) && [h("br"), platform(t.departure)]))),
    instead?.advice?.pick && h("div", { class: "instead" }, h("b", { class: "small" }, "Take this instead"), h("ul", { class: "nexts" }, offer(instead.advice.pick, from, to))));
}

async function search(q) {
  const ask = { from: q.get("from"), to: q.get("to"), at: q.get("at") };
  let form = null;
  here = { from: ask.from, to: ask.to };
  await live(async () => {
    const [d, c] = await Promise.all([get("trains", ask), get("changes", ask)]);
    const lost = d.trains.filter((t) => t.departure.status === "cancelled" || t.arrival.status === "cancelled").slice(0, 3);
    const instead = await Promise.all(lost.map((t) => maybe(get("options", { from: ask.from, to: ask.to, mine: t.rid }))));
    return { d, c, instead: Object.fromEntries(lost.map((t, i) => [t.rid, instead[i]])) };
  }, ({ d, c, instead }) => {
    document.title = `${d.from.name} to ${d.to.name}`;
    form ||= h("details", { class: "again" }, h("summary", {}, "Change this search"), searchForm(d.from, d.to, ask.at));
    const when = ask.at ? `Leaving after ${hm(d.searched_from)}` : "Leaving from now";
    const direct = [h("h2", {}, "Direct trains"),
      d.trains.length ? h("ul", { class: "rows" }, d.trains.map((t) => trainRow(t, d.from.crs, d.to.crs, instead[t.rid]))) : h("p", { class: "soft" }, "No direct trains in the next two hours of departures.")];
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

const followLink = (mine, from, to) => `#/follow?${new URLSearchParams({ mine, from, to })}`;
const followButton = (mine, from, to) => from && to && h("p", {}, h("a", { class: "button", href: followLink(mine, from, to) }, "Follow this journey"));

function callRow(c, last) {
  const s = last ? c.arrival || c.departure : c.departure || c.arrival;
  const past = !!(c.departure?.actual || (last && c.arrival?.actual));
  return h("li", { class: past && "past" }, h("span", { class: `t ${s.status === "cancelled" ? "was" : ""}` }, hm(s.planned)),
    h("span", {}, c.name), h("span", { class: "plat" }, platform(s)), h("span", { class: "state" }, stateOf(s)));
}

async function train(rid, q) {
  const [from, to] = [q.get("from"), q.get("to")];
  here = { mine: rid, from, to };
  await live(async () => {
    const mine = { mine: rid, from, to };
    const [t, o, c] = await Promise.all([get(`train/${encodeURIComponent(rid)}`), from && to ? maybe(get("options", mine)) : null, from && to ? maybe(get("claim", mine)) : null]);
    return { t, o, c };
  }, ({ t, o, c }) => {
    const end = t.calls.at(-1);
    const first = t.calls[0];
    const title = `${hm((first.departure || first.arrival).planned)} ${first.name} to ${end.name}`;
    document.title = title;
    const p = t.prediction;
    return [back(), h("h1", {}, title), h("p", { class: "soft" }, t.operator),
      t.cancelled && h("p", { class: "stop" }, "This train is cancelled."),
      t.part_cancelled && h("p", { class: "care" }, "This train is cancelled at some stops."),
      warningCard(t.warning, "this train"), !(o?.mine?.arrival.actual) && !t.cancelled && followButton(rid, from, to),
      choice(o), claimCard(c),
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
  const lost = c.outbound.status === "cancelled";
  return h("section", { class: "card" },
    s && [h("h3", {}, "A safer start"), h("p", {}, "Take the ", h("a", { href: changeLink(ask, { inbound: s.inbound_rid }) }, `${hm(best(s.departure))} instead`), ` and your chance of making this change is ${percent(s.chance_of_making_it)}.`)],
    next.length > 0 && [h("h3", {}, c.outbound.status === "departed" || c.outbound.status === "cancelled" ? "Next trains" : "If you miss it"),
      h("ul", { class: "nexts" }, next.map((n) => h("li", {},
        h("a", { href: changeLink(ask, { outbound: n.rid }) }, h("b", {}, timeOf(n.departure)), " arriving ", timeOf(n.arrival)),
        h("span", { class: "small soft" }, n.operator, platform(n.departure) && `, ${platform(n.departure).toLowerCase()}`),
        h("span", { class: "small" }, n.chance_of_making_it === null ? `${n.expected_gap_min} min to change` : `${percent(n.chance_of_making_it)} to make it`), n.ticket && ticketLine(n.ticket)))),
      lost && ruleLink(c.ticket_rule)]);
}

async function change(q) {
  const ask = Object.fromEntries(["inbound", "outbound", "hub", "from", "to"].map((k) => [k, q.get(k)]));
  const mine = { mine: `${ask.inbound}-${ask.outbound}-${ask.hub}`, from: ask.from, to: ask.to };
  here = mine;
  await live(async () => {
    const both = ask.from && ask.to;
    const [c, o, owed] = await Promise.all([get("change", ask), both ? maybe(get("options", mine)) : null, both ? maybe(get("claim", mine)) : null]);
    return { c, o, owed };
  }, ({ c, o, owed }) => {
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
      c.warnings.map((w, i) => warningCard(w, i ? "your second train" : "your first train")), p !== null && followButton(mine.mine, ask.from, ask.to),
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
    form ||= h("details", { class: "again" }, h("summary", {}, "Change this search"), searchForm(d.from, d.to, ask.by, ask.sure || "90"));
    const best1 = x || d.safest;
    return [h("h1", {}, `Be at ${d.to.name} by ${hm(d.by)}`), h("p", { class: "soft" }, `From ${d.from.name}, ${d.sure}% sure`), { keep: form },
      !best1 && h("p", {}, "We can't find a journey that gets there by then, direct or with one change."),
      best1 && h("section", { class: `card ${x ? "pick" : "warn"}` },
        h("h2", { class: "leave" }, x ? "Get the " : "Nothing is that safe. The best is the ", timeOf(best1.departure), x && " at the latest"),
        h("p", {}, h("b", {}, `${sureness(best1.chance_in_time)} chance`), ` of being there by ${hm(d.by)}. `, `Due at ${hm(best1.arrival.planned)}`, best1.hub ? `, changing at ${best1.hub.name}` : ", direct", platform(best1.departure) && `, from ${platform(best1.departure).toLowerCase()}`, "."),
        warningCard(best1.warning, best1.hub ? "one of these trains" : "this train"),
        h("div", { class: "actions" }, h("a", { class: "button", href: followLink(best1.id, from, to) }, "Follow this journey"), h("a", { href: offerLink(best1, from, to) }, "See the trains"))),
      d.later.length > 0 && [h("h2", {}, "Leaving later is riskier"), h("ul", { class: "rows" }, d.later.map((y) => byRow(y, from, to)))],
      d.earlier.length > 0 && [h("h2", {}, "Leaving earlier is safer"), h("ul", { class: "rows" }, d.earlier.map((y) => byRow(y, from, to)))],
      best1 && h("p", { class: "small soft" }, "This counts late trains, missed changes and trains cancelled at the last minute. It's the time you reach the station, so add your walk.")];
  });
}

// ---- follow a journey: one place to look, and one message when the plan should change

const store = { get: (k) => { try { return JSON.parse(localStorage.getItem(k)); } catch { return null; } }, set: (k, v) => { try { if (v) localStorage.setItem(k, JSON.stringify(v)); else localStorage.removeItem(k); } catch { /* private window: it still works on this page */ } } };
let told = new Set(); // changes of plan already told about, so that each is said once
let toldFor = "";

function tell(title, body) {
  if ("Notification" in window && Notification.permission === "granted") new Notification(title, { body, tag: "journey" });
}

function alertWords(w) {
  const a = w.alert;
  if (!a) return null;
  const x = a.pick;
  const go1 = a.board && `Get the ${hm(best(a.board.departure))} from ${a.board.at}${platform(a.board.departure) ? `, ${platform(a.board.departure).toLowerCase()}` : ""}`;
  const there = x && `You should reach ${w.to.name} at about ${hm(x.trip?.likely || best(x.arrival))}`;
  if (a.code === "unlikely") return { title: "You'll probably miss your change", body: a.then ? `Still try for it. If you miss it, the next one leaves at ${hm(best(a.then.departure))} and gets in at ${hm(best(a.then.arrival))}.` : "Still try for it. We can't see a later train within 2 hours, so ask staff." };
  if (!x) return { title: a.code === "missed" ? "You've missed your change" : "Your train is cancelled", body: "We can't find another way within 2 hours. Ask station staff." };
  if (a.code === "switch") return { title: "Change of plan: another way is sooner", body: `${go1 || "Stay on this train to the end"}. ${there}, ${mins(a.sooner_min)} sooner.`, x };
  return { title: a.code === "missed" ? "Your second train has gone" : "Cancelled: take this instead", body: `${go1 || "Stay on this train"}. ${there}.`, x };
}

function whatNow(w) {
  const from = w.board;
  if (w.stage === "arrived") return ["You've arrived", `You got to ${w.to.name} at ${hm(w.arrival.actual)}${w.arrival.late_min > 0 ? `, ${mins(w.arrival.late_min)} late` : ""}.`];
  if (["waiting", "changing"].includes(w.stage) && from.departure.status === "cancelled") return [`The ${hm(from.departure.planned)} from ${from.at} is cancelled`, ""];
  if (w.stage === "waiting") return [`Get the ${hm(from.departure.planned)} from ${from.at}`, [stateOf(from.departure), platform(from.departure) ? `. ${platform(from.departure)}` : ". No platform yet", "."]];
  if (w.stage === "changing") return [`Change here for the ${hm(from.departure.planned)}`, [stateOf(from.departure), platform(from.departure) ? `. ${platform(from.departure)}` : ". No platform yet", "."]];
  if (w.then) return [`Stay on until ${w.next.at}`, `Due there at ${hm(best(w.next.arrival))}. Then get the ${hm(best(w.then.departure))}${platform(w.then.departure) ? ` from ${platform(w.then.departure).toLowerCase()}` : ""}.`];
  return [`Stay on until ${w.to.name}`, w.next ? `Due there at ${hm(best(w.next.arrival))}.` : ""];
}

async function followPage(q) {
  const ask = { mine: q.get("mine"), from: q.get("from"), to: q.get("to") };
  here = { ...ask };
  const trip = `${ask.to}|${q.get("since") || ask.mine}`;
  if (toldFor !== trip) { told = new Set(); toldFor = trip; }
  store.set("follow", ask);
  const move = (mine, from) => { location.replace(followLink(mine, from, ask.to) + `&since=${encodeURIComponent(q.get("since") || ask.mine)}`); };
  await live(async () => {
    const w = await get("watch", ask);
    if (w.mine !== ask.mine) Object.assign(ask, { mine: w.mine, from: w.from.crs }); // they are on the second train now
    here = { ...ask };
    store.set("follow", w.stage === "arrived" ? null : ask);
    const words = alertWords(w);
    const key = w.alert && `${w.alert.code} ${w.alert.pick?.id || ""}`;
    if (words && !told.has(key)) { told.add(key); say(`${words.title}. ${words.body}`); tell(words.title, words.body); }
    return { w, kept: store.get("keep") === key, key };
  }, ({ w, kept, key }) => {
    const [title, line] = whatNow(w);
    const words = alertWords(w);
    document.title = words && !kept ? `! ${words.title}` : title;
    const c = w.plan.chance_of_making_it;
    const canAsk = "Notification" in window && Notification.permission === "default";
    return [back(), h("p", { class: "soft top-line" }, `Following ${w.from.name} to ${w.to.name}`),
      words && !kept && h("section", { class: "card warn", role: "alert" }, h("h2", {}, words.title), h("p", {}, words.body), words.x && w.alert.code === "cancelled" && ticketLine(words.x.ticket),
        words.x && h("div", { class: "actions" }, h("button", { type: "button", onclick: () => move(words.x.id, w.alert.from) }, "Follow this instead"),
          w.alert.code === "missed" ? h("button", { type: "button", class: "plain", onclick: () => move(ask.mine.split("-")[1], ask.mine.split("-")[2]) }, "I caught it")
            : w.alert.code === "switch" && h("button", { type: "button", class: "plain", onclick: () => { store.set("keep", key); wake?.(true); } }, "Keep my plan"))),
      h("section", { class: "card" }, h("h1", {}, title), h("p", {}, line),
        w.stage !== "arrived" && w.trip?.likely && h("p", {}, h("b", {}, `Likely to reach ${w.to.name} at ${hm(w.trip.likely)}`), w.trip.range80[1] && `, and by ${hm(w.trip.range80[1])} 9 times in 10`, "."),
        c !== null && c !== undefined && ["waiting", "riding"].includes(w.stage) && h("p", { class: "chance left" }, signal(band(c).lamps), h("span", {}, `${percent(c)} to make the change at ${w.plan.hub.name}`))),
      warningCard(w.warning, "your train"),
      h("p", { class: "small soft" }, w.stage === "arrived" ? "" : !words || kept ? "Your plan is still the best one we can see." : ""),
      w.stage !== "arrived" && h("div", { class: "actions left" },
        canAsk && h("button", { type: "button", onclick: async () => { await Notification.requestPermission(); wake?.(true); } }, "Alert me if the plan changes"),
        h("button", { type: "button", class: "plain", onclick: () => { store.set("follow", null); go("#/"); } }, "Stop following")),
      w.stage !== "arrived" && h("p", { class: "small soft" }, "Keep this page open. It checks every 20 seconds and only interrupts you when the plan should change."),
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
    h("p", {}, "On a change page it is for the station where you change. On a train page it covers 25 routes, and is worked out 60 and 15 minutes before arrival. The range is set so that about 8 arrivals in 10 fall inside it."),
    h("p", {}, "Other trains, and any range with no model behind it, use the time in the live feed and how far arrivals have landed from it on past days."),
    h("h2", {}, "Whole journey and other trains"),
    h("p", {}, "The whole-journey time counts what happens if you miss the change. We only suggest switching when the other train should still get you there at least 5 minutes sooner on a bad run."),
    h("p", {}, "\u201cWorked on 36 of the last 44 weekdays\u201d means the same two trains, with enough time to change between them, on past days we have. A day with either train cancelled doesn't count as working."),
    h("h2", {}, "Likely to leave late"),
    h("p", {}, "Most trains are made by a vehicle that has just finished another trip. When that trip is running too late to turn round in time, we say so, even while the boards still show your train on time. About half of those trains go on to leave 5 or more minutes late. Most late trains are late for other reasons, so no warning doesn't mean it will be on time."),
    h("h2", {}, "Be there by"),
    h("p", {}, "This looks for the latest journey that still gets you there with the chance you asked for. It allows for late trains, missed changes and last-minute cancellations. On days with a lot of disruption the real chance is a little lower than we say."),
    h("h2", {}, "Following a journey"),
    h("p", {}, "We look again every 20 seconds and tell you once if your train is cancelled, your change is lost, or another way should get you there at least 5 minutes sooner even on a bad run. The journey is kept in this browser and nowhere else."),
    h("h2", {}, "Questions"),
    h("p", {}, "Answers come from the same train data as the pages. Your question isn't stored. It can't see your booking or your ticket."),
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

async function live(load, draw, always = false) {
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

// ---- questions about the train on the page

let here = {}; // the journey the page is about, which a question is taken to mean
let last = null; // the last answer, so that the same one is not given twice as if it were news

const askLog = h("div", { class: "asked", role: "log", "aria-live": "polite" });
const askBox = h("input", { id: "ask", type: "text", maxlength: "300", autocomplete: "off", placeholder: "Where is my train?" });
const askTry = h("div", { class: "tries" });
const askPanel = h("section", { class: "ask", "aria-label": "Ask about your train", hidden: true },
  h("div", { class: "asktop" }, h("h2", {}, "Ask about your train"), h("button", { type: "button", class: "plain", onclick: () => openAsk(false) }, "Close")),
  askLog, askTry,
  h("form", { onsubmit: (e) => { e.preventDefault(); ask(askBox.value.trim()); } }, h("label", { for: "ask", class: "sr" }, "Your question"), askBox, h("button", { type: "submit" }, "Ask")));
const askOpen = h("button", { type: "button", class: "askopen", "aria-expanded": "false", onclick: () => openAsk(true) }, "Ask a question");
document.body.append(askOpen, askPanel);

function openAsk(on) {
  askPanel.hidden = !on;
  askOpen.hidden = on;
  askOpen.setAttribute("aria-expanded", String(on));
  if (on) { suggest(); askBox.focus(); } else askOpen.focus();
}

function suggest() {
  const tries = here.mine?.includes("-") ? ["Will I make my change?", "When will I arrive?", "Should I take another train?"]
    : here.mine ? ["Where is my train?", "When will it arrive?", "Is it cancelled?"]
      : ["Next train from Leeds to York", "My train is cancelled, can I use my ticket on another?"];
  askTry.replaceChildren(...tries.map((t) => h("button", { type: "button", class: "plain", onclick: () => ask(t) }, t)));
}

async function ask(text) {
  if (text.length < 2) return askBox.focus();
  askBox.value = "";
  const said = h("div", { class: "a" }, "Checking…");
  askLog.append(h("p", { class: "q" }, text), said);
  const page = Object.fromEntries(Object.entries(here).filter(([, v]) => v));
  let r = null;
  try {
    const res = await fetch("/api/ask", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text, page }), signal: AbortSignal.timeout(15000) });
    r = await res.json();
    if (!res.ok) throw new Problem(typeof r.detail === "string" ? r.detail : "Try asking that another way.");
  } catch (e) {
    said.replaceChildren(h("p", {}, e instanceof Problem ? e.message : "We can't reach the train data. Try again in a moment."));
    return;
  }
  showMode(r.freshness);
  if (Object.values(r.page).some(Boolean)) here = r.page;
  const same = last && last.answer === r.answer;
  said.replaceChildren(h("p", {}, same ? `Nothing has changed since ${last.at}. ${r.answer}` : r.answer),
    ...r.links.map((l) => h("p", { class: "small" }, h("a", l.href.startsWith("#") ? { href: l.href } : { href: l.href, target: "_blank", rel: "noopener noreferrer" }, l.text))));
  last = { answer: r.answer, at: same ? last.at : hm(r.freshness.now) };
  said.scrollIntoView({ block: "nearest" });
}

function route(e) {
  turn++;
  here = {};
  last = null; // answers about one train must not sit beside another
  askLog.replaceChildren();
  if (e) { askPanel.hidden = true; askOpen.hidden = false; askOpen.setAttribute("aria-expanded", "false"); }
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
  else if (path.startsWith("/train/")) train(path.slice(7), q);
  else if (path === "/change") change(q);
  else if (path === "/by") byPage(q);
  else if (path === "/follow") followPage(q);
  else if (path === "/about") about();
  else if (path === "/scorecard") scorecard();
  else home();
  suggest();
}
addEventListener("hashchange", route);
document.addEventListener("visibilitychange", () => { if (!document.hidden) wake?.(); });
document.querySelector(".skip").addEventListener("click", (e) => { e.preventDefault(); main.focus(); });
route();
