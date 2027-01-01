// The app: asks the server what is going on and puts it on the page.

import { Chamber } from "./chamber.js";
import { el, number, signed, time } from "./draw.js";
import { DayMap } from "./map.js";
import { showDiary, showRecord, showTrades } from "./past.js";

const LIVE = 5000, IDLE = 10000;   // milliseconds between two looks
const LOG_LENGTH = 9, MARKETS_LENGTH = 10;   // rows until "Show ..." is pressed
const $ = (id) => document.getElementById(id);
const page = { market: null, day: null, data: null, mark: null, skew: 0, fullLog: false, allMarkets: false, first: true };

const map = new DayMap($("map"), (mark) => { page.mark = mark; showVote(); });
const chamber = new Chamber($("chamber"), (seat) => {
  map.showSeat(seat);
  if (seat === null) showVote();
  else $("vote-words").textContent = page.data.map.seats[seat].words;
});

async function ask(path) {
  const reply = await fetch(path);
  if (!reply.ok) throw Object.assign(new Error(await reply.text()), { status: reply.status });
  return reply.json();
}

// Today

let next = 0, asked = 0;

async function look() {
  clearTimeout(next);
  const mine = ++asked;
  let wait = LIVE;
  try {
    const query = new URLSearchParams();
    if (page.market) query.set("market", page.market);
    if (page.day) query.set("day", page.day);
    const data = await ask(`/api/today?${query}`);
    if (mine !== asked) return;    // a newer question is on its way
    page.skew = Date.now() / 1000 - data.now;
    $("lost").hidden = true;
    $("status").textContent = data.status;
    $("status").dataset.state = data.state;
    if (view() === "today") showToday(data);
    if (data.state === "at work" && !data.map?.running && !data.trades.some((t) => t.open)) wait = IDLE;
  } catch (problem) {
    if (mine !== asked) return;
    if (problem.status === 400) {    // an old address, so back to the usual one
      page.market = page.day = null;
      history.replaceState(null, "", "#/today");
      return look();
    }
    console.warn(problem);
    $("lost").textContent = problem instanceof TypeError
      ? "The app is not running any more. Start AegisFX again, then this page goes on by itself."
      : "The app could not answer just now. It tries again in a few seconds.";
    $("lost").hidden = false;
  }
  if (!document.hidden) next = setTimeout(look, wait);
}

function showToday(data) {
  const walking = map.walk !== null;
  const newMap = data.map && (data.map.key !== page.data?.map?.key || data.map.day !== page.data?.map?.day);
  page.data = walking ? { ...data, map: page.data.map } : data;
  document.body.classList.toggle("waiting", !data.markets.length);
  [$("first").textContent, $("second").textContent] = data.headline;
  $("doubt").firstElementChild.textContent = data.doubt;
  $("doubt").hidden = !data.doubt;
  showAccount(data.money);
  showTabs(data);
  showLog(data.log);
  showMarkets(data.markets);
  showCards(data);
  document.body.classList.remove("asking");
  const missing = data.trouble || (data.map ? "" : data.why_no_map);
  $("no-map").textContent = missing;
  $("no-map").hidden = !missing;
  document.body.classList.toggle("no-map", !data.map);
  $("date").textContent = data.map?.date ?? "";
  if (!data.map || walking) return;
  if (newMap) page.mark = map.mark = null;
  map.draw(data.map);
  if (newMap) chamber.fill(data.map.seats);
  showVotes(data.map);
  showVote();
  if (page.first) map.play({ quick: true });
  page.first = false;
}

function showAccount(money) {
  $("account").replaceChildren(...(money ? [
    el("p", { class: "value" }, `${number(money.value)} ${money.currency}`),
    el("p", {}, money.words),
  ] : []));
}

function showTabs(data) {
  const shown = data.map?.key ?? page.market;
  const paid = data.markets.filter((market) => market.risk_money > 0);
  $("tabs").replaceChildren(...paid.map((market) =>
    el("button", { type: "button", "aria-pressed": `${market.key === shown}`, onclick: () => choose(market.key) }, market.name)));
  const others = data.markets.filter((market) => !market.risk_money);
  const hidden = !others.length;
  $("others").parentElement.hidden = hidden;
  if (hidden || document.activeElement === $("others")) return;
  $("others").replaceChildren(
    el("option", { value: "" }, `${others.length} more`),
    ...others.map((market) => el("option", { value: market.key, selected: market.key === shown }, market.name)));
}

function choose(market, day = null) {
  Object.assign(page, { market, day, mark: null });
  map.stop();
  document.body.classList.add("asking");   // the old map fades until the new one is there
  location.hash = `#/today/${encodeURIComponent(market)}${day ? `/${day}` : ""}`;
  look();
}

/** The chamber and the words beside it: one half hour, or right now. */
function showVote() {
  const day = page.data?.map;
  if (!day) return;
  const vote = page.mark === null ? day.live ?? day.votes.at(-1) : day.votes[page.mark];
  if (!vote) return;
  chamber.show(vote);
  $("vote-title").textContent = vote.title;
  $("vote-words").textContent = day.rules;
  $("vote-did").textContent = page.mark === null ? day.next_words : vote.did;
  countDown();
}

/** Minutes until the next vote, in front of what it will bring. */
function countDown() {
  const day = page.data?.map;
  if (page.mark !== null || !day?.next) return;
  const seconds = day.next.time - Date.now() / 1000 + page.skew;
  const minutes = Math.ceil(seconds / 60);
  const left = seconds < 0 ? "Voting now." : minutes > 1 ? `Next vote in ${minutes} minutes.` : "Next vote in less than a minute.";
  $("vote-did").textContent = `${left} ${day.next_words}`;
}

function showCards(data) {
  $("cards").replaceChildren(...data.trades.map((trade) =>
    el("article", { class: `card ${trade.side > 0 ? "buy" : "sell"} ${trade.open ? "open" : ""}` },
      el("h3", {}, el("button", { class: "plain", type: "button", onclick: () => choose(trade.market) }, trade.name),
        trade.result === null ? null : el("span", { class: "result" }, signed(trade.result, 0, ` ${data.money.currency}`))),
      trade.lines.map((line) => el("p", {}, line)))));
}

function showLog(log) {
  const rows = page.fullLog ? log : log.slice(0, LOG_LENGTH);
  $("log").replaceChildren(...rows.map((item, i) =>
    el("li", { class: item.kind },
      el("span", { class: "when" }, i && rows[i - 1].day === item.day ? "" : `${item.day[0].toUpperCase()}${item.day.slice(1)} `, el("time", {}, item.clock)),
      el("span", {}, item.words))));
  $("more-log").hidden = page.fullLog || log.length <= LOG_LENGTH;
}

const cells = (kind, values) => values.map((value) => el(kind, {}, value));

function showMarkets(markets) {
  const row = (market) => el("tr", {},
    el("th", { scope: "row" }, el("button", { class: "plain", type: "button", onclick: () => { choose(market.key); scrollTo({ top: 0, behavior: "smooth" }); } }, market.name)),
    el("td", { class: "trust" }, market.trust
      ? [el("span", { class: "bar" }, bar(market.trust)), `${Math.round(market.trust * 100)}%`] : "none"),
    el("td", { class: "right" }, market.risk_money ? number(market.risk_money) : ""),
    el("td", { class: "right" }, market.price ?? ""),
    el("td", {}, market.now));
  $("markets").replaceChildren(
    el("thead", {}, el("tr", {}, ...cells("th", ["Market", "Trust"]), el("th", { class: "right" }, `At stake, ${page.data.money?.currency ?? ""}`), el("th", { class: "right" }, "Price"), el("th", {}, "Now"))),
    el("tbody", {}, (page.allMarkets ? markets : markets.slice(0, MARKETS_LENGTH)).map(row)));
  $("more-markets").textContent = `Show all ${markets.length} markets`;
  $("more-markets").hidden = page.allMarkets || markets.length <= MARKETS_LENGTH;
}

function bar(share) {
  const fill = el("span");
  fill.style.width = `${share * 100}%`;
  return fill;
}

function showVotes(day) {
  $("votes").replaceChildren(
    el("thead", {}, el("tr", {}, el("th", {}, "Time"), ...["Price", "For buying", "For selling"].map((name) => el("th", { class: "right" }, name)), el("th", {}, "What it did"))),
    el("tbody", {}, day.votes.map((vote) => el("tr", {},
      el("th", { scope: "row" }, time(vote.time)),
      ...[number(vote.price, day.digits), `${(vote.buying * 100).toFixed(1)}%`, `${(vote.selling * 100).toFixed(1)}%`].map((text) => el("td", { class: "right" }, text)),
      el("td", {}, vote.did)))));
}

// Pages, light, and life

const view = () => location.hash.split("/")[1] || "today";
const PAST = { trades: showTrades, diary: showDiary, record: showRecord };

async function open() {
  const [, name = "today", first, second] = location.hash.split("/");
  const shown = name in PAST ? name : "today";
  for (const main of document.querySelectorAll("main")) main.hidden = main.id !== shown;
  for (const link of document.querySelectorAll("nav a"))
    link.toggleAttribute("aria-current", link.hash === `#/${shown}`);
  if (shown === "today" && first)
    Object.assign(page, { market: decodeURIComponent(first), day: second || null });
  look();
  if (shown === "today") return;
  try {
    PAST[shown]($(shown), await ask(`/api/${shown}`), choose, first);
  } catch (problem) {
    console.warn(problem);
    $(shown).replaceChildren(el("p", { class: "notice" }, "This page could not be read just now. Open it again in a moment."));
  }
}

function setLight(light) {
  document.documentElement.dataset.light = light;
  $("light").textContent = light === "night" ? "Day" : "Night";
  $("light").setAttribute("aria-label", light === "night" ? "Switch to the light map" : "Switch to the dark map");
}

$("light").addEventListener("click", () => {
  const light = document.documentElement.dataset.light === "night" ? "day" : "night";
  localStorage.setItem("light", light);
  setLight(light);
});
$("others").addEventListener("change", (event) => event.target.value && choose(event.target.value));
$("more-log").addEventListener("click", () => { page.fullLog = true; showLog(page.data.log); });
$("more-markets").addEventListener("click", () => { page.allMarkets = true; showMarkets(page.data.markets); });
$("play").addEventListener("click", () => {
  const playing = $("play").textContent === "Stop";
  map.stop();
  if (playing) return;
  $("play").textContent = "Stop";
  map.play({ onEnd: () => { $("play").textContent = "Play the day"; } });
});
$("how").addEventListener("click", () => {
  $("help").open = true;
  $("help").scrollIntoView({ behavior: "smooth" });
});
document.addEventListener("visibilitychange", () => !document.hidden && look());
addEventListener("hashchange", open);
setInterval(countDown, 1000);

setLight(localStorage.getItem("light") ?? (matchMedia("(prefers-color-scheme: dark)").matches ? "night" : "day"));
open();
