// The pages about the past: trades, diary and track record.

import { el, number, scale, signed, smooth, steps, straight, svg } from "./draw.js";

const LEFT = 54, RIGHT = 16;
const MONTHS = ["January", "February", "March", "April", "May", "June", "July",
  "August", "September", "October", "November", "December"];

const percent = (share, digits = 1) => signed(share * 100, digits, "%");
/** Whole percent, or one decimal where the steps between lines need it. */
const roundPercent = (value, size) => percent(value, Number.isInteger(Math.round(size * 1e6) / 1e4) ? 0 : 1);
const month = (text) => `${MONTHS[Number(text.slice(5, 7)) - 1]} ${text.slice(0, 4)}`;

function table(heads, rows) {
  const cell = (kind) => (value, i) =>
    el(kind, { class: heads[i].startsWith(">") ? "right" : null, scope: kind === "th" ? "col" : null }, value);
  return el("div", { class: "wide" }, el("table", {},
    el("thead", {}, el("tr", {}, heads.map((head, i) => cell("th")(head.replace(/^>/, ""), i)))),
    el("tbody", {}, rows.map((row) => el("tr", {}, row.map(cell("td")))))));
}

// Trades

export function showTrades(main, data, choose) {
  const heads = ["When", "Market", "Trade", ">In", ">Out", `>Result, ${data.currency}`, "Why it ended", ""];
  const row = (trade) => [
    `${trade.when[0].toUpperCase()}${trade.when.slice(1)}${trade.until ? ` to ${trade.until}` : ""}`,
    trade.name,
    el("span", { class: `side-of ${trade.side > 0 ? "buy" : "sell"}` }, `${trade.side > 0 ? "bought" : "sold"} ${trade.units}`),
    `${trade.open_price}`, `${trade.close_price ?? ""}`,
    trade.result === null ? "" : signed(trade.result, 2),
    el("span", { class: "reason" }, trade.why),
    el("button", { class: "plain", type: "button", onclick: () => choose(trade.market, trade.day) }, "See the map"),
  ];
  const own = data.rows.filter((trade) => !trade.apprentice);
  const practice = data.rows.filter((trade) => trade.apprentice);
  main.replaceChildren(
    el("h1", {}, data.headline),
    own.length ? table(heads, own.map(row)) : null,
    ...(practice.length ? [
      el("h2", {}, "The trades of the first apprentice"),
      el("p", { class: "hint" }, data.first_apprentice),
      table(heads, practice.map(row)),
    ] : []),
    ...(data.month_ends?.length ? [
      el("h2", {}, "The second apprentice, month by month"),
      el("p", { class: "hint" }, data.second_apprentice),
      table(["Month", "What it did", "Why", `>Result, ${data.currency}`], data.month_ends.map((one) => [
        one.month, one.did, el("span", { class: "reason" }, one.why),
        `${signed(one.result, 2)}${one.over ? "" : " so far"}`,
      ])),
    ] : []),
  );
}

// The diary: one evening at a time, with all evenings on the side

export function showDiary(main, data, choose, day) {
  const entry = data.entries.find((one) => one.day === day) ?? data.entries[0];
  main.replaceChildren(
    el("h1", {}, entry ? entry.date : "The diary is still empty"),
    el("p", { class: "hint" }, data.next),
    el("div", { class: "diary" },
      el("article", {}, (entry?.parts ?? []).map((part) => [
        el("h2", {}, part.title), ...part.lines.map((line) => el("p", {}, line)),
      ]).flat()),
      data.entries.length > 1 ? el("nav", { "aria-label": "Evenings" }, data.entries.map((one) =>
        el("a", { href: `#/diary/${one.day}`, "aria-current": one === entry ? "true" : null }, one.date))) : null),
  );
}

// The track record

export function showRecord(main, data) {
  if (!data.ready) {
    main.replaceChildren(el("h1", {}, "The track record comes with the first evening of learning"));
    return;
  }
  main.replaceChildren(
    el("h1", {}, data.live_words),
    el("h2", {}, "The account against what is normal for this design"),
    fan(data.expected, data.live),
    el("p", { class: "hint" }, data.expected_words),
    el("h2", {}, "The same design on past prices"),
    el("p", {}, data.replay_words),
    data.edge ? el("p", { class: data.fading ? "notice" : null }, data.edge) : null,
    history(data.growth, data.years),
    el("details", {}, el("summary", {}, "The years as a table"),
      table(["Year", ">Result", ">Worst fall"], data.years.map((year) =>
        [`${year.year}`, percent(year.result), percent(-year.worst_fall)]))),
    ...(data.trust.rows.length ? [
      el("h2", {}, "How it moved its trust between markets"),
      el("p", {}, "Every evening it weighs the record of each market again. The stronger the colour of a month, the more trust, and the more money, a market had."),
      heat(data.trust),
    ] : []),
    el("h2", {}, "The apprentices"),
    ...data.apprentices.map((words) => el("p", {}, words)),
    el("h2", {}, "Before it may use the practice account"),
    data.missing.length
      ? el("ul", {}, data.missing.map((what) => el("li", {}, what)))
      : el("p", {}, "Everything is in place."),
  );
}

/** A drawing that is made again when its place gets another width, with a
 *  line of words above it for the point somebody looks at. */
function figure(height, draw) {
  const reading = el("p", { class: "reading" }), place = el("div");
  place.style.height = `${height}px`;   // so that drawing does not change its size
  new ResizeObserver(() => {
    if (place.clientWidth) place.replaceChildren(draw(place.clientWidth, height, reading));
  }).observe(place);
  return el("div", { class: "figure" }, reading, place);
}

function canvas(width, height, label, look, rest) {
  const find = (event) => look(event.clientX - drawing.getBoundingClientRect().left, event.clientY - drawing.getBoundingClientRect().top);
  const drawing = svg("svg", {
    width, height, viewBox: `0 0 ${width} ${height}`, role: "img", "aria-label": label,
    onpointermove: find, onpointerdown: find, onpointerleave: rest,
  });
  return drawing;
}

/** Lines for round values, with their names on the left. */
function grid(y, low, high, right, wanted, words) {
  const { size, found } = steps(low, high, wanted);
  return svg("g", { class: "grid" }, found.map((value) => [
    svg("line", { x1: LEFT, x2: right, y1: y(value), y2: y(value), class: Math.abs(value) < 1e-9 ? "zero" : null }),
    svg("text", { x: LEFT - 8, y: y(value) + 4, "text-anchor": "end" }, words(value, size)),
  ]).flat());
}

function fan({ low, middle, high }, live) {
  const days = low.length - 1;
  return figure(260, (width, height, reading) => {
    const right = width - RIGHT, bottom = height - 26;
    const bottomValue = Math.min(...low, ...live.map((p) => p.result)), topValue = Math.max(...high, ...live.map((p) => p.result));
    const x = scale(0, days, LEFT, right), y = scale(bottomValue, topValue, bottom - 6, 12);
    const line = (values) => values.map((value, k) => [x(k), y(value)]);
    const track = live.map((point, k) => [x(k), y(point.result)]);
    const guide = svg("line", { class: "guide off", y1: 8, y2: bottom });
    const say = (k) => {
      const now = live[Math.min(k, live.length - 1)];
      reading.textContent = `After ${k} ${k === 1 ? "day" : "days"}: nine of ten stretches in the replay lay between ${percent(low[k])} and ${percent(high[k])}.`
        + (k < live.length ? ` The account: ${percent(now.result, 2)}.` : "");
    };
    const rest = () => { guide.classList.add("off"); say(live.length - 1 || 1); };
    const drawing = canvas(width, height, "The live result inside the range that the replay would expect", (px) => {
      const k = Math.max(0, Math.min(days, Math.round(((px - LEFT) / (right - LEFT)) * days)));
      guide.classList.remove("off");
      guide.setAttribute("x1", x(k)); guide.setAttribute("x2", x(k));
      say(k);
    }, rest);
    drawing.append(
      svg("path", { class: "river", d: `${straight(line(high))}${straight(line(low).reverse()).replace("M", "L")}Z` }),
      svg("path", { class: "shore", d: straight(line(high)) }), svg("path", { class: "shore", d: straight(line(low)) }),
      grid(y, bottomValue, topValue, right, 5, roundPercent),
      svg("path", { class: "middle", d: straight(line(middle)) }),
      svg("g", { class: "grid" }, steps(0, days, 6).found.map((k) =>
        svg("text", { x: x(k), y: height - 6, "text-anchor": k ? "middle" : "start" }, k ? `${k}` : "Day 0"))),
      guide,
      svg("path", { class: "trail-edge", d: straight(track) }), svg("path", { class: "trail", d: straight(track) }),
      svg("circle", { class: "here", cx: track.at(-1)[0], cy: track.at(-1)[1], r: 5 }),
    );
    rest();
    return drawing;
  });
}

/** What 100 became, and below it the result of each year on the same time line. */
function history(growth, years) {
  const when = (text) => Date.UTC(...text.split("-").map((part, i) => part - (i === 1 ? 1 : 0)));
  const times = growth.map(([day]) => when(day)), values = growth.map(([, value]) => value);
  return figure(380, (width, height, reading) => {
    const right = width - RIGHT, middle = 226, bottom = height - 26;
    const x = scale(when(`${years[0].year}-01-01`), when(`${years.at(-1).year + 1}-01-01`), LEFT, right);
    const low = Math.min(100, ...values), high = Math.max(...values), y = scale(low, high, middle, 12);
    const results = years.map((year) => year.result), worst = Math.min(0, ...results), best = Math.max(...results);
    const bar = scale(worst, best, bottom - 8, middle + 34);
    const guide = svg("line", { class: "guide off", y1: 8, y2: bottom });
    const say = (i) => {
      const year = years.find((one) => `${one.year}` === growth[i][0].slice(0, 4)) ?? years.at(-1);
      reading.textContent = `${month(growth[i][0])}: 100 at the start had become ${number(values[i])}. The year ${year.year} brought ${percent(year.result)}.`;
    };
    const rest = () => { guide.classList.add("off"); say(values.length - 1); };
    const drawing = canvas(width, height, "Growth of 100 on past prices, and the result of each year", (px) => {
      const i = times.findIndex((t) => x(t) >= px), k = i < 0 ? values.length - 1 : i;
      guide.classList.remove("off");
      guide.setAttribute("x1", x(times[k])); guide.setAttribute("x2", x(times[k]));
      say(k);
    }, rest);
    drawing.append(
      grid(y, low, high, right, 4, (value) => number(value)),
      grid(bar, worst, best, right, 3, roundPercent),
      ...years.map((year) => {
        const from = x(when(`${year.year}-01-01`)), to = x(when(`${year.year + 1}-01-01`)), gap = (to - from) * 0.16;
        const [top, end] = [bar(Math.max(0, year.result)), bar(Math.min(0, year.result))];
        return [
          svg("rect", { class: `year ${year.result < 0 ? "loss" : ""}`, x: from + gap, y: top, width: to - from - 2 * gap, height: Math.max(1, end - top) }),
          to - from > 34 || year.year % 2 === 0
            ? svg("text", { class: "hour", x: (from + to) / 2, y: height - 6, "text-anchor": "middle" }, `${year.year}`) : null,
        ];
      }).flat(),
      guide,
      svg("path", { class: "trail", d: straight(values.map((value, i) => [x(times[i]), y(value)])) }),
    );
    rest();
    return drawing;
  });
}

function heat({ months, rows }) {
  const ROW = 22, NAME = 196;
  return figure(rows.length * ROW + 30, (width, height, reading) => {
    const x = scale(0, months.length, NAME, width - RIGHT), most = Math.max(...rows.flatMap((row) => row.values));
    const rest = () => {
      const now = rows.map((row) => [row.name, row.values.at(-1)]).filter(([, value]) => value >= 0.005).sort((a, b) => b[1] - a[1]);
      reading.textContent = `${month(months.at(-1))}: ${now.map(([name, value]) => `${name} ${Math.round(value * 100)}%`).join(", ")}.`;
    };
    const drawing = canvas(width, height, "The trust in each market, month by month", (px, py) => {
      const m = Math.floor(((px - NAME) / (width - RIGHT - NAME)) * months.length), row = rows[Math.floor(py / ROW)];
      if (!row || m < 0 || m >= months.length) rest();
      else reading.textContent = `${row.name}, ${month(months[m])}: ${row.values[m] >= 0.005 ? `${Math.round(row.values[m] * 100)}% trust` : "no trust"}.`;
    }, rest);
    drawing.append(
      ...rows.map((row, r) => [
        svg("text", { class: "row-name", x: 0, y: r * ROW + 15 }, row.name),
        svg("rect", { class: "row", x: NAME, y: r * ROW + 2, width: width - RIGHT - NAME, height: ROW - 4 }),
        // Neighbours with the same trust are one block, so there are fewer of them.
        ...blocks(row.values).map(([from, to, value]) => svg("rect", {
          class: "trust", x: x(from), y: r * ROW + 2, width: x(to) - x(from), height: ROW - 4,
          "fill-opacity": (0.12 + 0.88 * (value / most)).toFixed(3),
        })),
      ]).flat(),
      ...months.map((text, m) => (text.endsWith("-01") && Number(text.slice(0, 4)) % 2 === 0
        ? svg("text", { class: "hour", x: x(m), y: height - 8, "text-anchor": "start" }, text.slice(0, 4)) : null)).filter(Boolean),
    );
    rest();
    return drawing;
  });
}

function blocks(values) {
  const found = [];
  values.forEach((value, i) => {
    if (value < 0.005) return;
    const last = found.at(-1);
    if (last && last[1] === i && Math.abs(last[2] - value) < 0.005) last[1] = i + 1;
    else found.push([i, i + 1, value]);
  });
  return found;
}
