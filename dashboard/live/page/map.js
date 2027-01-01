// The map of one market day.
//
// The river is where the price usually is, and nobody votes there. Every
// thin line is the price at which one member of the council votes, so the
// land rises with the number of votes. The track is the way price went.

import { heightAt, number, scale, smooth, steps, straight, svg, time } from "./draw.js";

const TOP = 10, BOTTOM = 38, LEFT = 68, RIGHT = 14;
const GATE_ROOM = 150;     // for the words beside the next vote
const HOUR_ROOM = 62;      // for the name of an hour
const FAR = 4000;          // beyond the edge of any map
const WALK_THE_DAY = 9000; // milliseconds for "Play the day"

const sideName = (side) => (side > 0 ? "buy" : side < 0 ? "sell" : "none");
const calm = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

export class DayMap {
  /** onMark is told which half hour the person looks at, or null for now. */
  constructor(host, onMark) {
    this.host = host;
    this.onMark = onMark;
    this.data = null;
    this.mark = null;
    this.walk = null;
    // The keys belong to the place of the map, because the drawing in it is
    // replaced every few seconds.
    host.tabIndex = 0;
    host.setAttribute("role", "img");
    host.addEventListener("keydown", (event) => this.data && this.steer(event));
    host.addEventListener("blur", () => this.data && this.choose(null));
    new ResizeObserver(() => this.data && this.draw(this.data)).observe(host);
  }

  draw(data) {
    this.data = data;
    if (!this.host.clientWidth) return;  // another page is open
    this.measure();
    this.host.setAttribute(
      "aria-label", `${data.name}, ${data.date}. ${data.votes.at(-1)?.words ?? ""} ${data.next_words}`);
    const drawing = svg("svg", { viewBox: `0 0 ${this.width} ${this.height}` });
    drawing.append(
      svg("defs", {},
        svg("clipPath", { id: "inside" }, svg("rect", this.box)),
        svg("clipPath", { id: "walked" }, svg("rect", { ...this.box, y: 0, height: this.height })),
      ),
      svg("g", { "clip-path": "url(#inside)" },
        this.ground(), this.contours(), this.hours(), this.fog(), this.names()),
      this.trades(), this.trail(), this.gate(), this.frame(), this.pointer(), this.touch(),
    );
    this.host.replaceChildren(drawing);
    this.look(this.mark);
  }

  // Where things go

  measure() {
    const { data } = this;
    this.width = this.host.clientWidth;
    this.height = this.host.clientHeight;
    let right = RIGHT;
    if (data.next) {  // late in the day the words of the gate need a wider edge
      const rest = 1 - data.next.slot / data.slots;
      right = Math.max(RIGHT, (GATE_ROOM - rest * (this.width - LEFT)) / (1 - rest));
    }
    this.right = this.width - right;
    this.bottom = this.height - BOTTOM;
    this.box = { x: LEFT, y: TOP, width: this.right - LEFT, height: this.bottom - TOP };
    this.x = scale(data.marks[0], data.marks.at(-1), LEFT, this.right);

    const seen = data.track.map((point) => point[1]);
    const half = data.levels.find((level) => level.share === data.enter_at) ?? data.levels[1];
    for (const line of [half.buys, half.sells]) seen.push(...line.slice(1).filter((v) => v !== null));
    if (seen.length < 4) seen.push(...data.river.top, ...data.river.bottom);
    for (const trade of data.trades) if (!trade.closed) seen.push(trade.stop_price);
    const low = Math.min(...seen), high = Math.max(...seen), spare = (high - low) * 0.09;
    this.y = scale(low - spare, high + spare, this.bottom, TOP);
    this.track = data.track.map(([t, price]) => [this.x(t), this.y(price)]);
    this.events = data.trades.flatMap((trade) => this.eventsOf(trade));
  }

  /** The words beside the start and the end of a trade, and where they go. */
  eventsOf(trade) {
    const { digits } = this.data, WIDTH = 104;
    const words = (text, moment, price, side, above) => {
      const x = this.x(moment), y = this.y(price) + (above ? -20 : 26), late = x > this.right - WIDTH;
      return {
        text, side, late, width: WIDTH, x: late ? x + 6 : x - 4,
        left: late ? x + 6 - WIDTH : x - 4, y: Math.min(this.bottom - 8, Math.max(TOP + 14, y)),
      };
    };
    const found = [words(
      `${trade.side > 0 ? "bought" : "sold"} ${number(trade.open_price, digits)}`,
      trade.opened, trade.open_price, trade.side, trade.side < 0)];
    if (trade.closed)
      found.push(words(`out ${number(trade.close_price, digits)}`, trade.closed, trade.close_price, 0, trade.side > 0));
    return found;
  }

  /** A line of prices, one per half hour, as points. Without a price it is far away. */
  points(prices, side) {
    return prices.map((price, k) => [
      this.x(this.data.marks[k]),
      price === null ? (side > 0 ? -FAR : FAR) : Math.max(-FAR, Math.min(FAR, this.y(price))),
    ]);
  }

  // The land

  ground() {
    const { river, levels } = this.data;
    const [top, bottom] = [this.points(river.top, 1), this.points(river.bottom, -1)];
    this.middle = top.map(([x, y], k) => [x, (y + bottom[k][1]) / 2]);
    const area = (line, name) => svg("path", {
      class: name, d: `${smooth(line)}${smooth([...this.middle].reverse()).replace("M", "L")}Z`,
    });
    const layers = [svg("rect", { ...this.box, class: "land4" })];
    for (const [i, level] of [...levels.entries()].reverse())
      layers.push(
        area(this.points(level.buys, 1), `land${i + 1}`),
        area(this.points(level.sells, -1), `land${i + 1}`),
      );
    layers.push(area(top, "river"), area(bottom, "river"));
    layers.push(svg("path", { class: "shore", d: smooth(top) }), svg("path", { class: "shore", d: smooth(bottom) }));
    return svg("g", {}, layers);
  }

  contours() {
    const lines = [];
    for (const [side, name] of [[1, "buys"], [-1, "sells"]])
      this.data.lines[name].forEach((prices, seat) => {
        if (prices.some((price) => price === null)) return;
        lines.push(svg("path", { class: "contour", "data-seat": seat, d: smooth(this.points(prices, side)) }));
      });
    return svg("g", {}, lines);
  }

  /** Thin lines at every full hour, to find the time of a turn. */
  hours() {
    const full = this.data.marks.slice(1, -1).filter((t) => t % 3600 === 0);
    return svg("g", { class: "hours" }, full.map((t) =>
      svg("line", { x1: this.x(t), x2: this.x(t), y1: TOP, y2: this.bottom })));
  }

  /** What has not happened yet lies in a light fog. */
  fog() {
    const from = this.data.running ? this.track.at(-1)?.[0] ?? LEFT : this.right;
    return svg("rect", { class: "fog", x: from, y: TOP, width: Math.max(0, this.right - from), height: this.box.height });
  }

  /** Names lie along the lines, where the track leaves the most room. */
  names() {
    const { levels, enter_at: act, next } = this.data, parts = [];
    const taken = this.events.map((event) => [event.left, event.y - 4, event.width]);
    const gate = next ? this.x(next.time) : FAR;
    const room = (line, from, width) => {
      if (from < gate + 100 && from + width > gate - 14) return 0;
      let least = Infinity;
      for (let x = from; x <= from + width; x += 12) {
        const y = heightAt(line, x);
        if (y < TOP + 16 || y > this.bottom - 8) return 0;
        const end = this.track.at(-1)?.[0] ?? 0;
        if (x < end + 10) least = Math.min(least, Math.abs(y - heightAt(this.track, x)));
        for (const [tx, ty, tw] of taken)
          if (x > tx - 14 && x < tx + tw + 14) least = Math.min(least, Math.abs(y - ty) - 8);
      }
      return least;
    };
    const place = (line, text, name, width, shift) => {
      const starts = Array.from({ length: 15 }, (_, i) => LEFT + 24 + (i / 14) * (this.box.width - width - 48));
      const [best, from] = starts.map((x) => [Math.min(60, room(line, x, width)), x])
        .reduce((a, b) => (b[0] >= a[0] ? b : a));
      if (best < 13) return;
      taken.push([from, heightAt(line, from + width / 2), width]);
      const id = `along${parts.length}`;
      const piece = Array.from({ length: 12 }, (_, i) => {
        const x = from + (i / 11) * (width + 30);
        return [x, heightAt(line, Math.min(x, this.right)) + shift];
      });
      parts.push(
        svg("path", { id, d: straight(piece), fill: "none" }),
        svg("text", { class: name }, svg("textPath", { href: `#${id}` }, text)),
      );
    };
    for (const level of levels) {
      const whole = `${level.share * 100}%`;
      for (const [side, prices] of [[1, level.buys], [-1, level.sells]]) {
        const line = this.points(prices, side), name = sideName(side);
        if (level.share === act) {
          parts.push(svg("path", { class: `act ${name}`, d: smooth(line) }));
          const words = side > 0 ? `${whole} of the votes, it buys above` : `${whole} of the votes, it sells below`;
          place(line, words, `on-line ${name}`, 178, side > 0 ? -5 : 13);
        } else {
          parts.push(svg("path", { class: "level", d: smooth(line) }));
        }
      }
    }
    for (const level of levels)
      if (level.share !== act)
        for (const [side, prices] of [[1, level.buys], [-1, level.sells]])
          place(this.points(prices, side), `${level.share * 100}%`, "height", 26, 4);
    const wide = this.middle.at(-3)[1] && Math.abs(
      this.y(this.data.river.top.at(-3)) - this.y(this.data.river.bottom.at(-3)));
    if (wide > 22) place(this.middle, "usual range", "water", 92, 5);
    return svg("g", {}, parts);
  }

  // What happened

  trades() {
    const parts = [];
    for (const trade of this.data.trades) {
      const [from, to] = [this.x(trade.opened), trade.closed ? this.x(trade.closed) : this.track.at(-1)[0]];
      if (!trade.closed) {
        const y = this.y(trade.stop_price);
        parts.push(
          svg("line", { class: "stop", x1: from, x2: to, y1: y, y2: y }),
          svg("text", { class: "stop-name", x: from, y: y - 6 }, `stop ${number(trade.stop_price, this.data.digits)}`),
        );
      }
      const part = this.track.filter(([x]) => x > from && x < to);
      const route = [[from, this.y(trade.open_price)], ...part];
      if (trade.closed) route.push([to, this.y(trade.close_price)]);
      parts.push(svg("path", { class: `held ${sideName(trade.side)}`, d: straight(route) }));
    }
    return svg("g", { "clip-path": "url(#walked)" }, parts);
  }

  trail() {
    if (!this.track.length) return svg("g");
    const line = straight(this.track), { votes } = this.data;
    const parts = [svg("path", { class: "trail-edge", d: line }), svg("path", { class: "trail", d: line })];
    for (const vote of votes)
      parts.push(svg("circle", {
        class: `mark ${sideName(vote.held)}`, cx: this.x(vote.time), cy: this.y(vote.price), r: vote.slot ? 4 : 3,
      }));
    for (const { text, side, late, x, y } of this.events)
      parts.push(svg("text", { class: `event ${sideName(side)}`, x, y, "text-anchor": late ? "end" : "start" }, text));
    const [x, y] = this.track.at(-1);
    parts.push(svg("circle", { class: "here", cx: x, cy: y, r: 5.5 }));
    return svg("g", { "clip-path": "url(#walked)" }, parts);
  }

  /** The next vote: what it will do at which price. */
  gate() {
    const { next, digits } = this.data;
    if (!next || !next.ranges.length) return svg("g");
    const x = this.x(next.time), parts = [];
    const inside = (price, edge) => (price === null ? edge : Math.max(TOP, Math.min(this.bottom, this.y(price))));
    for (const range of next.ranges) {
      const [top, bottom] = [inside(range.to, TOP), inside(range.from, this.bottom)];
      if (bottom - top < 2) continue;
      parts.push(svg("rect", { class: `gate ${sideName(range.wants)}`, x: x - 4, y: top, width: 8, height: bottom - top }));
      if (bottom - top > 16)
        parts.push(svg("text", { class: `gate-name ${sideName(range.wants)}`, x: x + 11, y: (top + bottom) / 2 + 4 }, range.label));
      if (range.from !== null && bottom < this.bottom && bottom > TOP)
        parts.push(
          svg("line", { class: "gate-edge", x1: x - 8, x2: x + 8, y1: bottom, y2: bottom }),
          svg("text", { class: "gate-price", x: x + 11, y: bottom + 4 }, number(range.from, digits > 2 ? digits - 1 : 0)),
        );
    }
    return svg("g", { class: "gates" }, parts);
  }

  // The frame, with half hours and prices in light and dark like on a sea chart

  frame() {
    const { marks, slot, running, now } = this.data, parts = [];
    for (let k = 0; k < marks.length - 1; k++) {
      const [from, to] = [this.x(marks[k]), this.x(marks[k + 1])];
      const over = !running || k < slot;
      parts.push(svg("rect", { class: `beat ${k % 2 ? "light" : "dark"} ${over ? "" : "ahead"}`, x: from, y: this.bottom, width: to - from, height: 7 }));
      if (running && k === slot)
        parts.push(svg("rect", { class: "beat now", x: from, y: this.bottom, width: Math.max(0, Math.min(to, this.x(now)) - from), height: 7 }));
    }
    let last = -Infinity;
    marks.forEach((moment, k) => {
      const x = this.x(moment), end = k === marks.length - 1;
      if ((k && !end && moment % 3600) || x - last < HOUR_ROOM) return;
      if (k && !end && this.right - x < HOUR_ROOM * 1.4) return;
      last = k ? x : x + HOUR_ROOM * 0.4;  // the first name starts at its mark
      parts.push(svg("text", { class: "hour", x, y: this.bottom + 24, "text-anchor": k ? (end ? "end" : "middle") : "start" }, time(moment)));
    });

    const wanted = Math.max(3, Math.round(this.box.height / 62));
    const [low, high] = [this.price(this.bottom), this.price(TOP)];
    const { size, found } = steps(low, high, wanted);
    const digits = Math.max(0, Math.min(6, Math.ceil(-Math.log10(size) - 1e-9) + (`${size}`.includes("25") && size < 10 ? 1 : 0)));
    this.ticks = [];
    for (const price of [found[0] - size, ...found]) {
      const [top, bottom] = [Math.max(TOP, this.y(price + size)), Math.min(this.bottom, this.y(price))];
      if (bottom > top)
        parts.push(svg("rect", { class: `beat ${Math.round(price / size) % 2 ? "light" : "dark"}`, x: LEFT - 5, y: top, width: 5, height: bottom - top }));
      if (price < low) continue;
      const text = svg("text", { class: "price", x: LEFT - 11, y: this.y(price) + 4, "text-anchor": "end" }, number(price, digits));
      this.ticks.push([this.y(price), text]);
      parts.push(text);
    }
    parts.push(svg("rect", { class: "frame", ...this.box }));
    return svg("g", {}, parts);
  }

  price(y) {
    const [a, b] = [this.y(0), this.y(1)];
    return (y - a) / (b - a);
  }

  // Looking around

  pointer() {
    this.guide = svg("line", { class: "guide", y1: TOP, y2: this.bottom });
    this.ring = svg("circle", { class: "ring", r: 8 });
    this.flag = svg("g", { class: "flag" }, svg("rect", { x: 1, width: LEFT - 7, height: 19, rx: 2 }), svg("text", { x: LEFT - 11, "text-anchor": "end" }));
    return svg("g", {}, this.guide, this.ring, this.flag);
  }

  touch() {
    const find = (event) => {
      const { left, width } = this.host.getBoundingClientRect();
      const x = ((event.clientX - left) / width) * this.width;
      const step = this.box.width / this.data.slots;
      const k = Math.round((x - LEFT) / step);
      this.choose(k > this.data.votes.length - 1 ? null : Math.max(0, k));
    };
    return svg("rect", {
      ...this.box, class: "touch", onpointermove: find, onpointerdown: find, onpointerleave: () => this.choose(null),
    });
  }

  steer(event) {
    const last = this.data.votes.length - 1;
    const now = this.mark ?? last + 1;
    const to = { ArrowLeft: now - 1, ArrowRight: now + 1, Home: 0, End: last, Escape: last + 1 }[event.key];
    if (to === undefined) return;
    event.preventDefault();
    this.choose(to > last ? null : Math.max(0, to));
  }

  choose(k) {
    if (this.walk || k === this.mark) return;
    this.look(k);
    this.onMark(k);
  }

  /** Point at one half hour, or at the latest price when k is null. */
  look(k) {
    this.mark = k !== null && k < this.data.votes.length ? k : null;
    const vote = this.mark === null ? null : this.data.votes[this.mark];
    const end = this.data.track.at(-1);
    for (const part of [this.guide, this.ring]) part.classList.toggle("off", !vote);
    this.flag.classList.toggle("off", !vote && !end);
    if (!vote && !end) return;
    const price = vote ? vote.price : end[1], y = this.y(price);
    if (vote) {
      const x = this.x(vote.time);
      for (const name of ["x1", "x2"]) this.guide.setAttribute(name, x);
      this.ring.setAttribute("cx", x);
      this.ring.setAttribute("cy", y);
    }
    const [box, text] = this.flag.children;
    box.setAttribute("y", y - 9.5);
    text.setAttribute("y", y + 4.5);
    text.textContent = number(price, this.data.digits);
    for (const [at, tick] of this.ticks) tick.classList.toggle("off", Math.abs(at - y) < 17);
  }

  /** Show the two lines of one member, or all lines again with null. */
  showSeat(seat) {
    this.host.classList.toggle("one-seat", seat !== null);
    for (const line of this.host.querySelectorAll(".contour"))
      line.classList.toggle("chosen", seat !== null && line.dataset.seat === `${seat}`);
  }

  /** Walk along the track. quick draws it once when the page opens. onEnd is
   *  called when the walk is over, also when something else ends it early. */
  play({ quick = false, onEnd = () => {} } = {}) {
    this.stop();
    if (!this.track.length || (quick && calm())) return onEnd();
    this.onEnd = () => {
      if (!quick) {
        this.look(null);
        this.onMark(null);
      }
      onEnd();
    };
    const start = performance.now(), length = quick ? 1100 : calm() ? 1 : WALK_THE_DAY;
    const end = this.data.track.at(-1)[0];
    const step = (moment) => {
      const share = Math.min(1, Math.max(0, moment - start) / length);
      const eased = quick ? 1 - (1 - share) ** 3 : share;
      const until = this.data.marks[0] + eased * (end - this.data.marks[0]);
      const clip = this.host.querySelector("#walked rect");
      clip.setAttribute("width", share < 1 ? Math.max(0, this.x(until) + 7 - LEFT) : this.box.width);
      if (!quick) {
        const k = this.data.votes.findLastIndex((vote) => vote.time <= until);
        if (share < 1 && k !== this.mark) {
          this.look(k);
          this.onMark(k);
        }
      }
      if (share < 1) this.walk = requestAnimationFrame(step);
      else this.stop();
    };
    this.walk = requestAnimationFrame(step);
  }

  stop() {
    if (!this.walk) return;
    cancelAnimationFrame(this.walk);
    this.walk = null;
    this.host.querySelector("#walked rect").setAttribute("width", this.box.width);
    this.onEnd();
  }
}
