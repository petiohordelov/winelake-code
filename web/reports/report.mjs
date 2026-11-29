// Shows one report in the locked frame.
//
// The frame is an <iframe sandbox="allow-same-origin allow-modals">: no
// allow-scripts, so nothing in it can ever run, whatever the report contains.
// It starts as an empty shell (three style sheets of ours) and this module
// fills it through the DOM: the header, the agent's HTML copied tag by tag
// through an allow-list, and the charts as SVG drawn by chart-worker.js.
// The page's CSP applies inside the frame too: no connections, images only
// from this site, so nothing in a report can send data anywhere.

import { bgQuotes, fillMarkers, formatDate } from "./lib.mjs";

const NBSP = " ";
const CHART_WIDTH = 760; // px of the drawing; the SVG scales to the page and to A4
const CHART_TIMEOUT = 20_000;

export const FRAME_SHELL =
  '<!doctype html><html lang="bg"><head><meta charset="utf-8">' +
  '<link rel="stylesheet" href="fonts.css"><link rel="stylesheet" href="report.css">' +
  '<link rel="stylesheet" href="print.css" media="print"></head>' +
  '<body><header id="head"></header><main id="content"></main></body></html>';

// What knowledge/30-spravka.md allows the agent to write. The agent's
// make_report already refuses anything else; this is the second net.
// The classes page and facts are written only by the fixed reports
// (src/reports_agent/fixed_reports.py): one work card per printed page, and
// the short table of a card's or a batch's own facts.
const TAGS = new Set(["H2", "H3", "P", "UL", "OL", "LI", "TABLE", "THEAD", "TBODY", "TFOOT", "TR", "TH", "TD", "STRONG", "EM", "BR", "DIV", "SPAN"]);
const DROPPED = new Set(["SCRIPT", "STYLE", "IFRAME", "OBJECT", "EMBED", "TEMPLATE", "NOSCRIPT", "SVG", "MATH", "FORM", "HEAD", "TITLE"]);
const CLASSES = new Set(["num", "total", "note", "kpis", "kpi", "kpi-label", "kpi-value", "page", "facts"]);

// What Vega's SVG is made of. Anything else in the worker's answer is left out.
const SVG_NS = "http://www.w3.org/2000/svg";
const SVG_TAGS = new Set(["svg", "g", "path", "rect", "line", "circle", "ellipse", "polygon", "polyline", "text", "tspan", "title", "desc", "defs", "clipPath", "linearGradient", "radialGradient", "stop"]);
const SVG_ATTRIBUTES = new Set([
  "class", "width", "height", "viewBox", "transform", "d", "x", "y", "x1", "y1", "x2", "y2", "cx", "cy", "r", "rx", "ry", "dx", "dy",
  "points", "fill", "fill-opacity", "stroke", "stroke-width", "stroke-opacity", "stroke-dasharray", "stroke-dashoffset",
  "stroke-linecap", "stroke-linejoin", "stroke-miterlimit", "opacity", "text-anchor", "font-family", "font-size", "font-weight",
  "font-style", "id", "clip-path", "offset", "stop-color", "stop-opacity", "gradientUnits", "role", "aria-label",
  "aria-roledescription", "aria-hidden", "pointer-events",
]);
const LOCAL_REFERENCE = /^(none|[#\w .,()%-]*|url\(#[\w-]+\))$/; // a colour, a number, or a reference inside this SVG

const fill = (text, values) => text.replace(/\{(\w+)\}/g, (_, key) => values[key] ?? "");

function copyClean(source, target, doc, texts) {
  for (const child of source.childNodes) {
    if (child.nodeType === Node.TEXT_NODE) {
      target.append(doc.createTextNode(fillMarkers(bgQuotes(child.nodeValue), texts.contractor, texts.names)));
      continue;
    }
    if (child.nodeType !== Node.ELEMENT_NODE || DROPPED.has(child.tagName)) continue;
    if (!TAGS.has(child.tagName)) {
      copyClean(child, target, doc, texts); // an unknown tag is dropped, its text kept
      continue;
    }
    const copy = doc.createElement(child.tagName);
    const kept = [...child.classList].filter((name) => CLASSES.has(name));
    if (kept.length) copy.className = kept.join(" ");
    for (const name of ["colspan", "rowspan"]) {
      const value = child.getAttribute(name);
      if (value && /^\d{1,3}$/.test(value)) copy.setAttribute(name, value);
    }
    if (child.tagName === "DIV" && child.hasAttribute("data-chart")) {
      copy.setAttribute("data-chart", child.getAttribute("data-chart"));
      copy.className = "chart";
    } else {
      copyClean(child, copy, doc, texts);
    }
    target.append(copy);
  }
}

function copySvg(source, doc) {
  if (!SVG_TAGS.has(source.localName)) return null;
  const copy = doc.createElementNS(SVG_NS, source.localName);
  for (const attribute of source.attributes) {
    if (SVG_ATTRIBUTES.has(attribute.name) && LOCAL_REFERENCE.test(attribute.value)) copy.setAttribute(attribute.name, attribute.value);
  }
  for (const child of source.childNodes) {
    if (child.nodeType === Node.TEXT_NODE) copy.append(doc.createTextNode(child.nodeValue));
    else if (child.nodeType === Node.ELEMENT_NODE) {
      const inner = copySvg(child, doc);
      if (inner) copy.append(inner);
    }
  }
  return copy;
}

// --- charts ----------------------------------------------------------------------

function chartConfig() {
  const ink = "#1c2422";
  const soft = "#55615e";
  const accent = "#1f5f57";
  return {
    font: "Sofia Sans",
    background: null,
    fieldTitle: "plain", // the field's own Bulgarian name on the axis, without "(year-month)" or "Sum of"
    view: { stroke: null },
    mark: { color: accent },
    bar: { color: accent },
    line: { color: accent, strokeWidth: 2.5 },
    point: { color: accent, filled: true, size: 50 },
    area: { color: accent, opacity: 0.25 },
    range: { category: [accent, "#c8742a", "#3b6ea5", "#8a5a9c", "#7a8b2e", "#b0463c", "#4f9aa0", "#8c7b6b"] },
    axis: {
      labelFontSize: 13, titleFontSize: 13, titleFontWeight: 600, labelColor: soft, titleColor: ink,
      gridColor: "#e6eae7", domainColor: "#c3cbc7", tickColor: "#c3cbc7", labelLimit: 260, titlePadding: 10,
    },
    axisX: { labelAngle: 0, labelOverlap: "parity" },
    legend: { labelFontSize: 13, titleFontSize: 13, titleFontWeight: 600, labelColor: ink, titleColor: ink, orient: "bottom" },
    text: { fontSize: 13, color: ink },
  };
}

function chartLocale(format) {
  return {
    number: { decimal: ",", thousands: NBSP, grouping: [3], currency: ["", `${NBSP}€`], percent: `${NBSP}%` },
    time: {
      dateTime: "%d.%m.%Y г. %H:%M", date: "%d.%m.%Y г.", time: "%H:%M", periods: ["", ""],
      days: format.days, shortDays: format.shortDays, months: format.months, shortMonths: format.shortMonths,
    },
  };
}

// The app decides the size (30-spravka.md): as wide as the page; our height
// for charts over time, Vega-Lite's own step per bar when names run down the side.
function sizedSpec(original) {
  const spec = structuredClone(original);
  delete spec.$schema;
  delete spec.title;
  delete spec.config;
  delete spec.autosize;
  const y = spec.encoding && spec.encoding.y;
  const namesDown = y && (y.type === "nominal" || y.type === "ordinal");
  spec.width = CHART_WIDTH - (namesDown ? 280 : 110); // room for the axis labels beside the plot
  if (!namesDown && typeof spec.height !== "number") spec.height = 300;
  return spec;
}

const CHART_FONTS = [
  { family: "Sofia Sans", url: "fonts/sofia-sans-cyrillic-wght-normal.woff2", descriptors: { weight: "100 900", unicodeRange: "U+0301, U+0400-045F, U+0490-0491, U+04B0-04B1, U+2116" } },
  { family: "Sofia Sans", url: "fonts/sofia-sans-latin-wght-normal.woff2", descriptors: { weight: "100 900", unicodeRange: "U+0000-00FF, U+0131, U+0152-0153, U+02BB-02BC, U+02C6, U+02DA, U+02DC, U+2000-206F, U+20AC, U+2122, U+2212, U+2215" } },
];

let worker = null;
let nextJob = 0;
const jobs = new Map();

// Names by reference inside a chart's data ([[контрагент:1234]]) are filled like everywhere else.
function withNames(node, label, names) {
  if (typeof node === "string") return fillMarkers(node, label, names);
  if (Array.isArray(node)) return node.map((item) => withNames(item, label, names));
  if (node && typeof node === "object") return Object.fromEntries(Object.entries(node).map(([key, value]) => [key, withNames(value, label, names)]));
  return node;
}

function draw(spec, format) {
  if (!worker) {
    worker = new Worker("chart-worker.js");
    worker.onmessage = (event) => {
      const job = jobs.get(event.data.id);
      if (!job) return;
      jobs.delete(event.data.id);
      clearTimeout(job.timer);
      if (event.data.svg) job.resolve(event.data.svg);
      else job.reject(new Error(event.data.error));
    };
    worker.onerror = () => {
      for (const job of jobs.values()) job.reject(new Error("worker"));
      jobs.clear();
      worker = null;
    };
  }
  return new Promise((resolve, reject) => {
    const id = ++nextJob;
    const timer = setTimeout(() => {
      jobs.delete(id);
      reject(new Error("timeout"));
    }, CHART_TIMEOUT);
    jobs.set(id, { resolve, reject, timer });
    worker.postMessage({ id, spec: sizedSpec(spec), config: chartConfig(), locale: chartLocale(format), fonts: CHART_FONTS });
  });
}

async function fillChart(slot, chart, doc, texts) {
  try {
    const text = await draw(withNames(chart.spec, texts.contractor, texts.names), texts.format);
    const parsed = new DOMParser().parseFromString(text, "image/svg+xml");
    const svg = parsed.documentElement.localName === "svg" ? copySvg(parsed.documentElement, doc) : null;
    if (!svg) throw new Error("not svg");
    svg.setAttribute("role", "img");
    slot.replaceChildren(svg);
  } catch {
    const failed = doc.createElement("p");
    failed.className = "chart-failed";
    failed.textContent = texts.chartFailed;
    slot.replaceChildren(failed);
  }
}

// --- the report --------------------------------------------------------------------

function line(doc, className, text) {
  const node = doc.createElement("p");
  node.className = className;
  node.textContent = text;
  return node;
}

// Fills the frame's document (the FRAME_SHELL, already loaded). Returns a
// promise that settles when the charts are in. `texts.names` (code -> name)
// is what the viewer may see in place of the [[контрагент:код]] markers; the
// report itself never holds a name.
export function renderReport(doc, report, texts) {
  const title = fillMarkers(report.title || "", texts.contractor, texts.names);
  doc.title = title;

  const facts = [report.data_as_of ? fill(texts.dataAsOf, { date: formatDate(report.data_as_of) }) : texts.dataAsOfUnknown];
  if (report.created_by) facts.push(fill(texts.createdBy, { who: report.created_by, date: formatDate(report.created_at) }));
  const heading = doc.createElement("h1");
  heading.textContent = title;
  const head = doc.getElementById("head");
  const about = doc.createElement("div");
  about.className = "about";
  about.append(line(doc, "brand", texts.printFooter), heading, line(doc, "facts", facts.join(" · ")));
  if (report.personal_data) about.append(line(doc, "personal", texts.personalData));
  head.replaceChildren(about);
  if (texts.logo) {
    const logo = doc.createElement("img"); // from this site only: the CSP allows no other image
    logo.className = "logo";
    logo.src = texts.logo;
    logo.alt = texts.logoAlt || "";
    head.append(logo);
  }

  // DOMParser builds an inert document: nothing in it runs or loads.
  const parsed = new DOMParser().parseFromString(`<!doctype html><body>${report.html || ""}`, "text/html");
  const content = doc.getElementById("content");
  content.replaceChildren();
  copyClean(parsed.body, content, doc, texts);

  const charts = new Map((report.charts || []).map((chart) => [chart.id, chart]));
  const drawn = [];
  for (const slot of content.querySelectorAll("[data-chart]")) {
    const chart = charts.get(slot.getAttribute("data-chart"));
    if (chart) drawn.push(fillChart(slot, chart, doc, texts));
    else slot.remove();
  }
  return Promise.all(drawn);
}
