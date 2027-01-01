// Small helpers for drawing and for numbers. Nothing here knows about trading.

const SVG = "http://www.w3.org/2000/svg";

function build(node, attributes, children) {
  for (const [name, value] of Object.entries(attributes)) {
    if (value === null || value === undefined || value === false) continue;
    if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else node.setAttribute(name, value === true ? "" : value);
  }
  // Text always goes in as text, never as code.
  node.append(...children.flat().filter((child) => child !== null && child !== undefined));
  return node;
}

/** An HTML element: el("p", {class: "hint"}, "words", otherElement) */
export const el = (name, attributes = {}, ...children) =>
  build(document.createElement(name), attributes, children);

/** The same for the inside of a drawing. */
export const svg = (name, attributes = {}, ...children) =>
  build(document.createElementNS(SVG, name), attributes, children);

/** A straight scale: turns values from a to b into places from start to end. */
export const scale = (a, b, start, end) => (value) =>
  start + ((value - a) / (b - a)) * (end - start);

/** Round steps between two values, about as many as wanted. */
export function steps(low, high, wanted) {
  const rough = (high - low) / wanted;
  const ten = 10 ** Math.floor(Math.log10(rough));
  const size = [1, 2, 2.5, 5, 10].map((n) => n * ten).find((n) => n >= rough);
  const found = [];
  for (let i = Math.ceil(low / size - 1e-9); i * size <= high + size * 1e-9; i++) found.push(i * size);
  return { size, found };
}

/** A path that goes straight from point to point. */
export const straight = (points) =>
  points.map(([x, y], i) => `${i ? "L" : "M"}${x.toFixed(1)} ${y.toFixed(1)}`).join("");

/**
 * A smooth path through every point that never swings beyond them, so a line
 * on the map never shows a price that was not there (Fritsch and Carlson).
 */
export function smooth(points) {
  const n = points.length;
  if (n < 3) return straight(points);
  const slope = [];
  for (let i = 0; i < n - 1; i++)
    slope.push((points[i + 1][1] - points[i][1]) / (points[i + 1][0] - points[i][0]));
  const lean = [slope[0]];
  for (let i = 1; i < n - 1; i++) {
    const [a, b] = [slope[i - 1], slope[i]];
    lean.push(a * b <= 0 ? 0 : (2 * a * b) / (a + b));
  }
  lean.push(slope[n - 2]);
  let path = `M${points[0][0].toFixed(1)} ${points[0][1].toFixed(1)}`;
  for (let i = 0; i < n - 1; i++) {
    const [x0, y0] = points[i], [x1, y1] = points[i + 1], third = (x1 - x0) / 3;
    path += `C${[x0 + third, y0 + lean[i] * third, x1 - third, y1 - lean[i + 1] * third, x1, y1]
      .map((v) => v.toFixed(1)).join(" ")}`;
  }
  return path;
}

/** The y of a line of points at x, between its two neighbours. */
export function heightAt(points, x) {
  for (let i = 1; i < points.length; i++) {
    const [x0, y0] = points[i - 1], [x1, y1] = points[i];
    if (x <= x1) return x1 === x0 ? y1 : y0 + ((x - x0) / (x1 - x0)) * (y1 - y0);
  }
  return points[points.length - 1][1];
}

// Numbers and times

export const number = (value, digits = 0) =>
  value.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });

/** With a real minus sign, and a plus for gains. */
export function signed(value, digits = 0, unit = "") {
  const text = number(Math.abs(value), digits);
  const zero = Number(text.replaceAll(",", "")) === 0;
  return `${zero ? "" : value > 0 ? "+" : "\u2212"}${text}${unit}`;
}

export const time = (seconds) =>
  new Date(seconds * 1000)
    .toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" })
    .toLowerCase().replace(/\s/, " ");
