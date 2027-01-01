// The chamber: every member of the council in its seat.
//
// Votes to sell sit on the left, votes to buy on the right, and those who
// stay out in between. The size of a seat is its number of votes. The arc
// around the room fills up with votes and has a mark at the half.

import { svg } from "./draw.js";

const WIDTH = 320, HEIGHT = 178, CX = 160, CY = 166;
const ROWS = 6, INNER = 63, OUTER = 137, ARC = 151, LARGEST = 7.2;

/** Places for so many seats in rows around the middle, from left to right. */
export function places(count) {
  const radii = Array.from({ length: ROWS }, (_, i) => INNER + (i * (OUTER - INNER)) / (ROWS - 1));
  const total = radii.reduce((a, b) => a + b);
  const sizes = radii.map((r) => Math.floor((count * r) / total));
  for (let i = ROWS - 1; sizes.reduce((a, b) => a + b) < count; i = (i + ROWS - 1) % ROWS) sizes[i] += 1;
  const found = radii.flatMap((r, row) =>
    Array.from({ length: sizes[row] }, (_, i) => {
      const angle = Math.PI * (1 - (sizes[row] === 1 ? 0.5 : i / (sizes[row] - 1)));
      return { angle, r, x: CX + r * Math.cos(angle), y: CY - r * Math.sin(angle) };
    }));
  return found.sort((a, b) => b.angle - a.angle || b.r - a.r);
}

/** The seats in the order they sit, from left to right. */
export function order(holds) {
  const rank = { s: 0, ".": 1, b: 2 };
  return [...holds].map((vote, seat) => ({ vote, seat }))
    .sort((a, b) => rank[a.vote] - rank[b.vote] || a.seat - b.seat)
    .map((item) => item.seat);
}

/** A piece of the arc, from share a to share b of the way from left to right. */
function arc(a, b) {
  const at = (share) => {
    const angle = Math.PI * (1 - share);
    return `${(CX + ARC * Math.cos(angle)).toFixed(2)} ${(CY - ARC * Math.sin(angle)).toFixed(2)}`;
  };
  return `M${at(a)}A${ARC} ${ARC} 0 0 1 ${at(b)}`;
}

export class Chamber {
  /** onSeat is told which seat the person points at, or null. */
  constructor(host, onSeat) {
    this.host = host;
    this.onSeat = onSeat;
    this.seats = [];
  }

  /** Bring in the members of one market. */
  fill(members) {
    this.places = places(members.length);
    const most = Math.max(...members.map((member) => member.votes));
    this.seats = members.map((member, i) => {
      const size = Math.max(1.6, LARGEST * Math.sqrt(member.votes / most));
      const shape = member.invented
        ? svg("rect", { x: -size * 0.89, y: -size * 0.89, width: size * 1.78, height: size * 1.78, transform: "rotate(45)" })
        : svg("circle", { r: size });
      return svg("g", {
        class: "seat", tabindex: -1,
        onpointerenter: () => this.point(i), onpointerleave: () => this.point(null),
      }, svg("circle", { class: "reach", r: 9 }), shape, svg("title", {}, member.words));
    });
    this.sold = svg("path", { class: "arc sell" });
    this.bought = svg("path", { class: "arc buy" });
    this.number = svg("text", { class: "votes", x: CX, y: CY - 14, "text-anchor": "middle" });
    this.side = svg("text", { class: "votes-side", x: CX, y: CY + 4, "text-anchor": "middle" });
    this.drawing = svg("svg", { viewBox: `0 0 ${WIDTH} ${HEIGHT}`, role: "img" },
      svg("path", { class: "arc empty", d: arc(0, 1) }), this.sold, this.bought,
      svg("line", { class: "half", x1: CX, x2: CX, y1: CY - ARC - 7, y2: CY - ARC + 7 }),
      svg("g", {}, this.seats), this.number, this.side);
    this.host.replaceChildren(this.drawing);
  }

  /** Show one vote. Members who changed their mind walk to another seat. */
  show(vote) {
    order(vote.holds).forEach((seat, place) => {
      const { x, y } = this.places[place], letter = vote.holds[seat];
      this.seats[seat].style.transform = `translate(${x.toFixed(2)}px, ${y.toFixed(2)}px)`;
      this.seats[seat].setAttribute("class", `seat ${{ s: "sell", b: "buy", ".": "none" }[letter]}`);
    });
    this.sold.setAttribute("d", vote.selling ? arc(0, vote.selling) : "");
    this.bought.setAttribute("d", vote.buying ? arc(1 - vote.buying, 1) : "");
    const buying = vote.buying > vote.selling, votes = Math.max(vote.buying, vote.selling);
    this.number.textContent = `${Math.floor(votes * 100 + 1e-6)}%`;
    this.side.textContent = votes ? (buying ? "for buying" : "for selling") : "nobody votes";
    this.drawing.setAttribute("aria-label", vote.words);
  }

  point(seat) {
    this.seats.forEach((node, i) => node.classList.toggle("chosen", i === seat));
    this.onSeat(seat);
  }
}
