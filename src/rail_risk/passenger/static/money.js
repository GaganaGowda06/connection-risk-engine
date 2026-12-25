// Railcards and vouchers for demo tickets. Discounts are as National Rail and railcard.co.uk gave them
// on 25 December 2026. A card gets no discount where those pages don't say it does.

const THIRD = 1 / 3;
// adults and children: how many of each the card covers. kid: the discount on a child's fare
export const CARDS = {
  y1625: { name: "16-25 Railcard", off: THIRD, adults: 1 },
  y2630: { name: "26-30 Railcard", off: THIRD, adults: 1 },
  saver: { name: "16-17 Saver", off: 0.5, adults: 1, note: "For England and Wales only." },
  senior: { name: "Senior Railcard", off: THIRD, adults: 1 },
  two: { name: "Two Together Railcard", off: THIRD, adults: 2, needs: 2 },
  family: { name: "Family & Friends Railcard", off: THIRD, adults: 4, kids: 4, kid: 0.6 },
  network: { name: "Network Railcard", off: THIRD, adults: 4, note: "Only for journeys in London and the South East. Minimum fares can apply." },
  disabled: { name: "Disabled Persons Railcard", off: THIRD, adults: 2 },
  veterans: { name: "Veterans Railcard", off: THIRD, adults: 2, first: true },
};

const clock = new Intl.DateTimeFormat("en-GB", { timeZone: "Europe/London", weekday: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });

// why a card can't be used on this ticket, or null
export function cardStop(id, { adults, children, cls, dep }) {
  const c = CARDS[id];
  if (cls === "first" && !c.first) return `We could only confirm the ${c.name} for Standard class, so nothing is taken off.`;
  if (c.needs && adults < c.needs) return `The ${c.name} is for two people travelling together.`;
  if (c.kids && !children) return `The ${c.name} needs at least one child travelling with you.`;
  if (id === "two") {
    const p = Object.fromEntries(clock.formatToParts(new Date(dep)).map((x) => [x.type, x.value]));
    if (!["Sat", "Sun"].includes(p.weekday) && `${p.hour}:${p.minute}` < "09:30") return `The ${c.name} works from 09:30 on weekdays, except public holidays.`;
  }
  return null;
}

// what it takes off, to the penny. A child's fare is counted as half an adult's
export function cardOff(id, full, { adults, children }) {
  const c = CARDS[id];
  const share = full / (adults + children / 2);
  return Math.round((Math.min(adults, c.adults) * share * c.off + Math.min(children, c.kids || 0) * (share / 2) * (c.kid || 0)) * 100) / 100;
}

const CODES = { DEMO10: (n) => n * 0.1, DEMO5: () => 5 };
export function voucherOff(text, left) {
  const code = text.trim().toUpperCase();
  return Object.hasOwn(CODES, code) ? { code, off: Math.min(left, Math.round(CODES[code](left) * 100) / 100) } : null;
}
