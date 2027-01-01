// Uses the page the way a person would and writes down what it saw.
// test_page.py adds this file to a copy of the page and reads the notes.

import { places } from "./chamber.js";
import { heightAt, signed, smooth, steps } from "./draw.js";

const saw = { problems: [] };
const problem = (what) => saw.problems.push(`${what}`);
addEventListener("error", (event) => problem(event.message));
addEventListener("unhandledrejection", (event) => problem(event.reason));
addEventListener("securitypolicyviolation", (event) => problem(`${event.violatedDirective} ${event.blockedURI}`));
console.warn = problem;

const one = (selector) => document.querySelector(selector);
const all = (selector) => [...document.querySelectorAll(selector)];
const text = (selector) => one(selector)?.textContent;
const texts = (selector) => all(selector).map((node) => node.textContent);
const at = (node, ...names) => names.map((name) => Number(node.getAttribute(name)));

const pause = (milliseconds) => new Promise((done) => setTimeout(done, milliseconds));

async function until(isTrue, what) {
  for (let i = 0; i < 400; i++) {
    if (isTrue()) return;
    await pause(25);
  }
  throw new Error(`It never happened: ${what}`);
}

const go = async (address, isThere) => {
  location.hash = address;
  await until(isThere, address);
};
/** How far to the right the members of one opinion sit, on average. */
const seatsAt = (name) => {
  const places = all(`.seat.${name}`).map((seat) => Number(seat.style.transform.match(/-?[\d.]+/)[0]));
  return places.reduce((sum, x) => sum + x, 0) / places.length;
};
const vote = () => ({
  title: text("#vote-title"), words: text("#vote-words"), did: text("#vote-did"), share: text(".votes"),
  side: text(".votes-side"), sell: all(".seat.sell").length, buy: all(".seat.buy").length, none: all(".seat.none").length,
});

async function firstPage() {
  await until(() => one("#map .here"), "the map");
  saw.first = {
    status: text("#status"), headline: [text("#first"), text("#second")], account: text("#account"),
    doubt: one("#doubt").hidden ? "" : text("#doubt"),
    tabs: texts("#tabs button"), others: texts("#others option"), date: text("#date"), vote: vote(),
    notices: all(".notice").filter((node) => node.offsetParent).length, waiting: document.body.className,
    contours: all(".contour").length, gate: texts(".gate-name"), events: texts(".event"), stops: texts(".stop-name"),
    cards: all(".card").map((card) => [...card.querySelectorAll("button, .result, p")].map((node) => node.textContent)),
    log: texts("#log li"), markets: texts("#markets tbody th"), votes: all("#votes tbody tr").length,
  };
  saw.sides = [seatsAt("sell"), seatsAt("none")];
  saw.drawn = {
    ticks: all("text.price").map((tick) => [Number(tick.textContent.replaceAll(",", "")), at(tick, "y")[0] - 4]),
    here: at(one(".here"), "cx", "cy"), marks: all("circle.mark").map((mark) => at(mark, "cx", "cy")),
    frame: at(one(".frame"), "x", "y", "width", "height"), flag: text(".flag"),
    gate: all(".gate-price").map((edge) => [Number(edge.textContent.replaceAll(",", "")), at(edge, "y")[0] - 4]),
    gateAt: at(one(".gate-edge"), "x1", "x2"),
  };
}

/** Move the mouse over the map to one of the half hour marks. */
function pointAt(mark) {
  const { left, top } = one("#map").getBoundingClientRect();
  const [x, y] = at(all("circle.mark")[mark], "cx", "cy");
  one(".touch").dispatchEvent(new PointerEvent("pointermove", { clientX: left + x + 3, clientY: top + y }));
}

async function lookAround() {
  one("#play").click();              // while the page still draws the track for the first time
  saw.earlyPlay = text("#play");
  one("#play").click();
  saw.stopped = [text("#play"), text("#vote-title")];

  pointAt(2);
  saw.hover = vote();
  one(".touch").dispatchEvent(new PointerEvent("pointerleave"));
  saw.left = vote();

  const press = (key) => one("#map").dispatchEvent(new KeyboardEvent("keydown", { key }));
  press("ArrowLeft");
  press("ArrowLeft");
  saw.keys = vote();
  press("Escape");
  saw.escape = vote();

  const seat = all(".seat")[1];
  seat.dispatchEvent(new PointerEvent("pointerenter"));
  saw.seat = { words: text("#vote-words"), chosen: all(".contour.chosen").map((line) => line.dataset.seat) };
  seat.dispatchEvent(new PointerEvent("pointerleave"));
  saw.seatLeft = { words: text("#vote-words"), chosen: all(".contour.chosen").length };

  const titles = new Set();
  one("#play").click();
  saw.play = { button: text("#play") };
  await until(() => titles.add(text("#vote-title")) && text("#play") === "Play the day", "the end of the day");
  saw.play.titles = [...titles];
  one("#play").click();              // and leave for another market in the middle of it
  await pause(700);
  saw.play.middle = text("#vote-title");

  one("#how").click();
  saw.help = { open: one("#help").open, points: texts("#help dt").length };

  const light = () => [document.documentElement.dataset.light, text("#light")];
  saw.light = [light()];
  one("#light").click();
  saw.light.push(light());
  one("#light").click();
}

async function otherMarket() {
  const others = one("#others");
  others.value = others.options[1].value;
  others.dispatchEvent(new Event("change"));
  const asking = document.body.className;
  await until(() => one("#map").ariaLabel?.startsWith("Euro"), "the map of another market");
  saw.other = { asking, address: location.hash, vote: vote(), play: text("#play"), gate: texts(".gate-name"), contours: all(".contour").length };
  one("#tabs button").click();
  await until(() => one("#map").ariaLabel.startsWith("S&P"), "the first market again");
}

/** A Sunday has no plan, so there is no map and nothing old may stay on the page. */
async function noMap() {
  await go("#/today/SPX500_USD%3AUS/2024-05-19", () => !one("#no-map").hidden);
  const seen = (selector) => one(selector).offsetParent !== null;
  saw.noMap = {
    words: text("#no-map"), date: text("#date"), map: seen("#map"), chamber: seen("#chamber"),
    votes: seen(".votes-table"), cards: seen(".card"),
  };
}

async function past() {
  await go("#/trades", () => one("#trades table"));
  saw.trades = {
    title: text("#trades h1"), hidden: one("#today").hidden,
    rows: all("#trades tbody tr").map((row) => [...row.children].map((cell) => cell.textContent)),
    parts: texts("#trades h2"),
    current: texts("nav [aria-current]"),
  };
  all("#trades tbody button").at(-1).click();
  await until(() => text("#date").includes("May 21"), "the map of the day before");
  saw.dayBefore = { address: location.hash, vote: vote(), gate: texts(".gate-name"), fog: at(one(".fog"), "width")[0] };

  await go("#/diary", () => one("#diary article p"));
  saw.diary = {
    title: text("#diary h1"), hint: text("#diary .hint"), parts: texts("#diary article h2"),
    evenings: texts("#diary nav a"), current: texts("#diary nav [aria-current]"),
  };
  await go("#/today", () => !one("#today").hidden);
  one("#doubt a").click();
  await until(() => all("#record .figure svg").length === 3, "the track record behind the doubt");
  saw.record = {
    address: location.hash, title: text("#record h1"), readings: texts("#record .reading"), notices: all("#record .notice").length,
    years: texts("#record details tbody td:first-child"), missing: all("#record li").length,
    trust: all("#record rect.trust").length, names: texts("#record .row-name"),
    parts: texts("#record h2"),
  };
}

async function trouble() {
  await go("#/today/NOTHING", () => location.hash === "#/today");
  await until(() => one("#map .here"), "the usual map after an address that does not exist");
  saw.badAddress = { lost: !one("#lost").hidden, body: document.body.className };

  const real = window.fetch;
  window.fetch = async () => { throw new TypeError("no connection"); };
  dispatchEvent(new HashChangeEvent("hashchange"));
  await until(() => !one("#lost").hidden, "the message that the app is gone");
  saw.gone = { words: text("#lost"), headline: text("#first") };
  window.fetch = async () => new Response("The app has a problem.", { status: 500 });
  dispatchEvent(new HashChangeEvent("hashchange"));
  await until(() => text("#lost") !== saw.gone.words, "the message about an answer that failed");
  saw.failed = { words: text("#lost") };
  window.fetch = real;
  await until(() => one("#lost").hidden, "the page goes on by itself");
}

/** The small helpers for drawing, asked directly. */
function numbers() {
  const line = [[0, 10], [10, 0], [20, 0], [30, 40]];
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  path.setAttribute("d", smooth(line));
  const along = Array.from({ length: 200 }, (_, i) => path.getPointAtLength((i / 199) * path.getTotalLength()));
  saw.numbers = {
    steps: [steps(0, 10, 5), steps(7012, 7391, 6), steps(-0.031, 0.044, 5)],
    height: [heightAt(line, 5), heightAt(line, 25), heightAt(line, 99)],
    smooth: { low: Math.min(...along.map((p) => p.y)), high: Math.max(...along.map((p) => p.y)) },
    signed: [signed(12.345, 1), signed(-12.345, 2, "%"), signed(-0.004, 2), signed(0)],
    places: [1, 20, 96, 97].map((count) => places(count).map(({ x, y }) => [x, y])),
  };
}

try {
  await firstPage();
  await lookAround();
  await otherMarket();
  await noMap();
  await past();
  const problems = saw.problems.length;
  await trouble();
  saw.problems.length = problems;    // the messages of made up trouble are wanted
  numbers();
} catch (problemOnTheWay) {
  saw.stuck = `${problemOnTheWay}`;
}
const notes = document.createElement("pre");
notes.id = "notes";
notes.textContent = JSON.stringify(saw);
document.body.append(notes);
fetch("/api/walked");   // the browser may write the page down and end
