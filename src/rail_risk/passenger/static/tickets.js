// Demo tickets: booked without paying, kept in this browser, and followed to the end of the journey
// so that a late arrival says whether there is money to claim.
import { Problem, best, claimCard, followLink, get, go, h, hm, live, looking, main, maybe, mins, stateOf, store } from "./app.js";

export const tickets = () => store.get("tickets") || [];
const keep = (list) => store.set("tickets", list.length ? list.slice(0, 8) : null);
const pounds = (n) => `£${n.toFixed(2)}`;
const day = (iso) => new Intl.DateTimeFormat("en-GB", { timeZone: "Europe/London", weekday: "short", day: "numeric", month: "short" }).format(new Date(iso));
const query = (t) => ({ mine: t.mine, from: t.from.crs, to: t.to.crs });
const NOT_REAL = "Demo ticket. You can't travel with it, and no money was taken.";

// what the chat is told about them
export const forChat = () => tickets().map((t) => ({ mine: t.mine, from: t.from.crs, to: t.to.crs, dep: hm(t.dep), type: t.type, price: t.price }));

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

export const checked = () => Promise.all(tickets().map(async (t) => ({ t, c: await maybe(get("claim", query(t))) })));

// on the first page: only when there is something to claim
export const claimBanner = (list) => list.filter(({ t, c }) => verdict(c, t)?.claim).map(({ t, c }) => {
  const v = verdict(c, t);
  return h("a", { class: "following owed", href: `#/ticket?id=${t.id}` }, h("b", {}, v.head), h("span", {}, `${hm(t.dep)} ${t.from.name} to ${t.to.name}, ${mins(c.late_min)} late`));
});

export const bookLink = (mine, from, to) => `#/book?${new URLSearchParams({ mine, from, to })}`;

export async function bookPage(q) {
  const [mine, from, to] = ["mine", "from", "to"].map((k) => q.get(k));
  document.title = "Book a demo ticket";
  const c = await maybe(get("claim", { mine, from, to }));
  if (!c) return main.replaceChildren(h("h1", {}, "Book a demo ticket"), h("p", {}, "We can't find that train now."), h("a", { class: "button", href: "#/" }, "Search again"));
  const price = h("input", { id: "price", type: "text", inputmode: "decimal", autocomplete: "off", maxlength: "7", placeholder: "50.00" });
  const wrong = h("p", { class: "stop small", role: "alert" });
  const kind = (v, words) => h("label", { class: "kind" }, h("input", { type: "radio", name: "kind", value: v, checked: v === "single" }), h("span", {}, words));
  const form = h("form", { class: "book", novalidate: true, onsubmit: (e) => {
    e.preventDefault();
    const paid = price.value.trim().replace(/^£/, "");
    if (paid && !(/^\d{1,4}(\.\d{1,2})?$/.test(paid) && Number(paid) > 0 && Number(paid) <= 2000)) { wrong.textContent = "Type a price like 50 or 49.50, up to 2000."; return price.focus(); }
    const id = Array.from(crypto.getRandomValues(new Uint8Array(6)), (x) => "ABCDEFGHJKMNPQRSTUVWXYZ23456789"[x % 31]).join("");
    const t = { id, mine, from: { crs: from, name: c.from }, to: { crs: to, name: c.to }, dep: c.planned_departure, arr: c.planned_arrival,
      ops: [...new Set(c.trains.map((x) => x.operator))], changes: c.trains.length - 1, type: form.elements.kind.value, price: paid ? Number(paid) : null };
    keep([t, ...tickets().filter((x) => x.mine !== mine || x.from.crs !== from || x.to.crs !== to)]);
    go(`#/ticket?id=${id}`);
  } }, h("fieldset", {}, h("legend", {}, "Ticket type"), h("div", { class: "picks" }, kind("single", "Single"), kind("return", "Return"))),
  h("label", { for: "price" }, "Ticket price in pounds"), price, h("p", { class: "small soft" }, "Make one up. We only use it to work out a refund. Leave it empty if you like."), wrong,
  h("button", { type: "submit" }, "Book demo ticket"), h("p", { class: "small soft" }, "Nothing to pay. It isn't a real ticket, so you can't travel with it."));
  const gone = c.actual_arrival || c.late_min !== null ? "This train has already arrived. A real shop wouldn't sell it, but here you can, to see what a refund would be." : c.cancelled ? "This train is cancelled. You can still book it here to see what happens." : null;
  main.replaceChildren(h("h1", {}, "Book a demo ticket"), h("section", { class: "card" }, h("p", { class: "times" }, `${hm(c.planned_departure)} to ${hm(c.planned_arrival)}`), h("p", {}, h("b", {}, `${c.from} to ${c.to}`)), h("p", { class: "small soft" }, `${day(c.planned_departure)}, ${c.trains.map((x) => x.operator).join(", then ")}`)),
    gone && h("p", { class: "note" }, gone), form);
}

function stub(t, c) {
  return h("div", { class: "stub" },
    h("div", { class: "stubtop" }, h("span", {}, "Demo ticket"), h("span", {}, t.type === "return" ? "Return" : "Single")),
    h("div", { class: "ends" }, h("div", {}, h("b", {}, hm(t.dep)), h("span", {}, t.from.name)), h("div", {}, h("b", { class: c?.actual_arrival && c.late_min > 0 && "was" }, hm(t.arr)), c?.actual_arrival && c.late_min > 0 && h("b", { class: "late" }, ` ${hm(c.actual_arrival)}`), h("span", {}, t.to.name))),
    h("div", { class: "stubfoot" }, h("span", {}, day(t.dep)), h("span", {}, t.changes ? `${t.changes} change` : "Direct"), h("span", {}, t.price ? pounds(t.price) : "No price"), h("span", {}, t.id)));
}
const says = (v) => v && h("div", { class: `verdict ${v.tone}` }, h("b", {}, v.head), h("span", {}, v.text));

export async function ticketPage(q) {
  const t = tickets().find((x) => x.id === q.get("id"));
  document.title = t ? `${hm(t.dep)} ${t.from.name} to ${t.to.name}` : "Ticket";
  if (!t) return main.replaceChildren(h("h1", {}, "That ticket isn't on this device"), h("a", { class: "button", href: "#/tickets" }, "Your tickets"));
  looking(query(t));
  await live(async () => ({ c: await maybe(get("claim", query(t))) }), ({ c }) => {
    const v = verdict(c, t);
    return [h("h1", {}, "Your ticket"), stub(t, c), h("p", { class: "small soft" }, NOT_REAL),
      v ? says(v) : h("p", { class: "note" }, "We don't have this train's times any more."),
      v?.claim && h("div", { class: "actions btns" }, c.rule.pages.map((p) => h("a", { class: "button", href: p.url, target: "_blank", rel: "noopener noreferrer" }, `Claim from ${p.name}`))),
      h("div", { class: "actions btns" }, h("a", { class: "button quiet", href: "#/ask" }, "Ask about this ticket"), c && c.late_min === null && h("a", { class: "button quiet", href: followLink(t.mine, t.from.crs, t.to.crs) }, "Follow this journey"),
        h("a", { class: "button quiet", href: trainLink(t) }, "See the train")),
      v?.claim && claimCard(c, t),
      h("button", { type: "button", class: "plain", onclick: () => { keep(tickets().filter((x) => x.id !== t.id)); go("#/tickets"); } }, "Delete this ticket")];
  });
}
const trainLink = (t) => {
  const [a, z, hub] = t.mine.split("-");
  return z ? `#/change?${new URLSearchParams({ inbound: a, outbound: z, hub, from: t.from.crs, to: t.to.crs })}` : `#/train/${a}?${new URLSearchParams({ from: t.from.crs, to: t.to.crs })}`;
};

export async function ticketsPage() {
  document.title = "Tickets";
  await live(async () => ({ mine: await checked(), late: await maybe(get("ran-late")) }), ({ mine, late }) => [
    h("h1", {}, "Tickets"),
    mine.length ? h("ul", { class: "ticketlist" }, mine.map(({ t, c }) => h("li", {}, h("a", { href: `#/ticket?id=${t.id}` }, stub(t, c), says(verdict(c, t))))))
      : h("section", { class: "card" }, h("h2", {}, "No tickets yet"), h("p", {}, "Find a train, open it and press Book demo ticket. Nothing to pay."), h("a", { class: "button", href: "#/" }, "Find a train")),
    late?.trains.length > 0 && [h("h2", {}, "Try a refund"), h("p", { class: "soft" }, "These trains really did arrive late. Book one and ask for your money back."),
      h("ul", { class: "links rich" }, late.trains.map((x) => h("li", {}, h("a", { href: bookLink(x.mine, x.from.crs, x.to.crs) },
        h("b", {}, `${hm(x.departure)} ${x.from.name} to ${x.to.name}`), h("span", { class: "small" }, h("span", { class: "late" }, `${mins(x.late_min)} late`), h("span", { class: "soft" }, `, ${x.operator}`))))))],
    h("p", { class: "small soft" }, "Tickets here are for trying things out and are kept on this device only.")]);
}
