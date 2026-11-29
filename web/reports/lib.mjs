// The parts of the page that need no browser: Bulgarian dates, the CSV behind
// „Изтегли данните“, the event stream of an answer, and the Markdown the
// agent writes in chat. Kept apart so they can be tested with `node --test`
// (web/tests). Nothing here touches the DOM.

const NBSP = " ";

// --- dates -------------------------------------------------------------------

// "2026-11-15" or "2026-11-15T10:00:00+00:00" -> "15.11.2026 г." (the same
// form as format_bg.date in the agent). Anything else comes back unchanged.
export function formatDate(value) {
  const found = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(value ?? ""));
  return found ? `${found[3]}.${found[2]}.${found[1]}${NBSP}г.` : String(value ?? "");
}

// --- names by reference --------------------------------------------------------

// The agent never writes a person's name: it writes [[контрагент:1234]] and the
// page fills the name in for a confirmed member of the personal-data group
// (Task 7). Until a name is known the code is shown.
const MARKER = /\[\[\s*контрагент\s*:\s*([^\]\s]+)\s*\]\]/g;

export function fillMarkers(text, label, names = {}) {
  return String(text).replace(MARKER, (_, code) => (Object.hasOwn(names, code) ? names[code] : `${label}${NBSP}${code}`));
}

// The codes behind every marker in a value: a text, or anything made of lists
// and objects with texts in them (a message, a whole report). Only whole
// numbers: that is what a contractor code is, and what the agent will look up.
export function markerCodes(value, found = new Set()) {
  if (typeof value === "string") {
    for (const match of value.matchAll(MARKER)) if (/^-?\d{1,18}$/.test(match[1])) found.add(match[1]);
  } else if (Array.isArray(value)) {
    for (const item of value) markerCodes(item, found);
  } else if (value && typeof value === "object") {
    for (const item of Object.values(value)) markerCodes(item, found);
  }
  return found;
}

// --- CSV -----------------------------------------------------------------------

const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/;
const FORMULA_START = /^[=+\-@\t\r]/; // Excel runs a cell that starts like this

// The same rules as format_bg._csv_cell: decimal comma and no thousands
// separator (Excel reads it as a number), dd.mm.yyyy, formulas defused.
export function csvCell(value, words = { yes: "да", no: "не" }) {
  if (value === null || value === undefined) return "";
  if (typeof value === "boolean") return value ? words.yes : words.no;
  if (typeof value === "number") {
    if (!Number.isFinite(value)) return "";
    let text = String(value);
    if (text.includes("e")) text = value.toFixed(10).replace(/\.?0+$/, "");
    return text.replace(".", ",");
  }
  const text = String(value);
  if (ISO_DATE.test(text)) return `${text.slice(8, 10)}.${text.slice(5, 7)}.${text.slice(0, 4)}`;
  return FORMULA_START.test(text) ? `'${text}` : text;
}

function csvLine(cells) {
  return cells.map((cell) => (/[";\r\n]/.test(cell) ? `"${cell.replaceAll('"', '""')}"` : cell)).join(";");
}

// One file for the whole report, made for a Bulgarian Excel: UTF-8 with a BOM,
// `;` between cells, CRLF. With more than one table each starts with its name
// on a line of its own and they are separated by an empty line.
export function csvText(tables, words) {
  const lines = [];
  tables.forEach((table, index) => {
    if (index > 0) lines.push("");
    if (tables.length > 1) lines.push(csvLine([csvCell(table.name, words)]));
    lines.push(csvLine(table.columns.map((column) => csvCell(column, words))));
    for (const row of table.rows) lines.push(csvLine(row.map((cell) => csvCell(cell, words))));
  });
  return "﻿" + lines.join("\r\n") + "\r\n";
}

// A file name from a report's title: what Windows refuses is taken out.
export function fileName(title, extension) {
  const clean = String(title).replace(/[\\/:*?"<>|\u0000-\u001f]/g, " ").replace(/\s+/g, " ").trim().replace(/[. ]+$/, "");
  return `${clean.slice(0, 80) || "spravka"}.${extension}`;
}

// --- Excel -----------------------------------------------------------------------

// „Изтегли за Excel“: a real .xlsx, written here so that no library has to be
// loaded next to the user's token. One sheet per table, the column titles
// bold and frozen. A number stays a number and a date a date (Excel shows
// them the Bulgarian way by itself); text is written as text, so a cell that
// starts with "=" is never run as a formula.

const XML_ESCAPES = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" };
const xml = (text) => String(text)
  .replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f￾￿]/g, "") // not allowed in XML at all
  .replace(/[&<>"]/g, (char) => XML_ESCAPES[char]);

function columnLetters(index) {
  let name = "";
  for (let n = index + 1; n > 0; n = Math.floor((n - 1) / 26)) name = String.fromCharCode(65 + ((n - 1) % 26)) + name;
  return name;
}

// Excel's day number of a date: days since 30.12.1899.
const excelDay = (iso) => Math.round(Date.UTC(+iso.slice(0, 4), +iso.slice(5, 7) - 1, +iso.slice(8, 10)) / 86_400_000) + 25_569;

// Styles (xl/styles.xml below): 1 bold title, 2 date, 3 number with two decimals.
function sheetCell(value, ref, words) {
  if (value === null || value === undefined || value === "") return { xml: "", width: 0 };
  if (typeof value === "number") {
    if (!Number.isFinite(value)) return { xml: "", width: 0 };
    const whole = Number.isInteger(value);
    return { xml: `<c r="${ref}"${whole ? "" : ' s="3"'}><v>${value}</v></c>`, width: (whole ? String(value) : value.toFixed(2)).length + 2 };
  }
  if (typeof value === "string" && ISO_DATE.test(value)) return { xml: `<c r="${ref}" s="2"><v>${excelDay(value)}</v></c>`, width: 11 };
  const text = typeof value === "boolean" ? (value ? words.yes : words.no) : String(value);
  return { xml: `<c r="${ref}" t="inlineStr"><is><t xml:space="preserve">${xml(text)}</t></is></c>`, width: text.length };
}

function sheetXml(table, words) {
  const widths = table.columns.map((column) => String(column).length);
  const rows = [
    `<row r="1">${table.columns.map((column, c) =>
      `<c r="${columnLetters(c)}1" s="1" t="inlineStr"><is><t xml:space="preserve">${xml(column)}</t></is></c>`).join("")}</row>`,
  ];
  table.rows.forEach((row, r) => {
    const cells = row.map((value, c) => {
      const cell = sheetCell(value, `${columnLetters(c)}${r + 2}`, words);
      widths[c] = Math.max(widths[c] ?? 0, cell.width);
      return cell.xml;
    });
    rows.push(`<row r="${r + 2}">${cells.join("")}</row>`);
  });
  const cols = widths.map((width, c) => `<col min="${c + 1}" max="${c + 1}" width="${Math.min(Math.max(width + 2, 8), 60)}" customWidth="1"/>`).join("");
  return '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' +
    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">' +
    '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>' +
    (cols ? `<cols>${cols}</cols>` : "") + `<sheetData>${rows.join("")}</sheetData></worksheet>`;
}

// Excel refuses a sheet name over 31 characters, with one of []:*?/\ in it, or used twice.
export function sheetNames(names, fallback = "Данни") {
  const used = new Set();
  return names.map((name, index) => {
    const base = String(name ?? "").replace(/[[\]:*?/\\\u0000-\u001f]/g, " ").replace(/\s+/g, " ").trim().replace(/^'+|'+$/g, "")
      || (names.length > 1 ? `${fallback} ${index + 1}` : fallback);
    let unique = base.slice(0, 31).trim();
    for (let n = 2; used.has(unique.toLowerCase()); n += 1) unique = `${base.slice(0, 31 - ` (${n})`.length).trim()} (${n})`;
    used.add(unique.toLowerCase());
    return unique;
  });
}

const CRC_TABLE = Uint32Array.from({ length: 256 }, (_, n) => {
  let c = n;
  for (let k = 0; k < 8; k += 1) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
  return c >>> 0;
});

function crc32(bytes) {
  let crc = 0xffffffff;
  for (const byte of bytes) crc = CRC_TABLE[(crc ^ byte) & 0xff] ^ (crc >>> 8);
  return (crc ^ 0xffffffff) >>> 0;
}

// A zip with the files stored as they are (no compression): a report's tables
// are small, and it keeps this to a page of code. Names are ASCII.
function zipStored(files) {
  const encoder = new TextEncoder();
  const parts = [];
  const central = [];
  let offset = 0;
  const header = (signature, size) => {
    const view = new DataView(new ArrayBuffer(size));
    view.setUint32(0, signature, true);
    return view;
  };
  for (const file of files) {
    const name = encoder.encode(file.name);
    const data = encoder.encode(file.text);
    const crc = crc32(data);
    const local = header(0x04034b50, 30);
    const entry = header(0x02014b50, 46);
    for (const [view, at] of [[local, 4], [entry, 6]]) {
      view.setUint16(at, 20, true);          // version needed
      view.setUint16(at + 2, 0x0800, true);  // names are UTF-8
      view.setUint16(at + 4, 0, true);       // stored
      view.setUint16(at + 6, 0, true);       // time 00:00
      view.setUint16(at + 8, 0x5821, true);  // date 01.01.2024: the same file for the same report
      view.setUint32(at + 10, crc, true);
      view.setUint32(at + 14, data.length, true);
      view.setUint32(at + 18, data.length, true);
      view.setUint16(at + 22, name.length, true);
    }
    entry.setUint16(4, 20, true); // version made by
    entry.setUint32(42, offset, true);
    parts.push(new Uint8Array(local.buffer), name, data);
    central.push(new Uint8Array(entry.buffer), name);
    offset += 30 + name.length + data.length;
  }
  const centralSize = central.reduce((sum, part) => sum + part.length, 0);
  const end = header(0x06054b50, 22);
  end.setUint16(8, files.length, true);
  end.setUint16(10, files.length, true);
  end.setUint32(12, centralSize, true);
  end.setUint32(16, offset, true);
  const all = [...parts, ...central, new Uint8Array(end.buffer)];
  const out = new Uint8Array(all.reduce((sum, part) => sum + part.length, 0));
  let at = 0;
  for (const part of all) {
    out.set(part, at);
    at += part.length;
  }
  return out;
}

// The bytes of the workbook for the tables of a report ({name, columns, rows}).
export function xlsxBytes(tables, words = { yes: "да", no: "не", sheet: "Данни" }) {
  const head = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>';
  const names = sheetNames(tables.map((table) => table.name), words.sheet);
  const main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main";
  const rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships";
  const pkg = "http://schemas.openxmlformats.org/package/2006";
  const files = [
    { name: "[Content_Types].xml", text: `${head}<Types xmlns="${pkg}/content-types">` +
      '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>' +
      '<Default Extension="xml" ContentType="application/xml"/>' +
      '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>' +
      '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>' +
      tables.map((_, i) => `<Override PartName="/xl/worksheets/sheet${i + 1}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>`).join("") +
      "</Types>" },
    { name: "_rels/.rels", text: `${head}<Relationships xmlns="${pkg}/relationships">` +
      `<Relationship Id="rId1" Type="${rel}/officeDocument" Target="xl/workbook.xml"/></Relationships>` },
    { name: "xl/workbook.xml", text: `${head}<workbook xmlns="${main}" xmlns:r="${rel}"><sheets>` +
      names.map((name, i) => `<sheet name="${xml(name)}" sheetId="${i + 1}" r:id="rId${i + 1}"/>`).join("") + "</sheets></workbook>" },
    { name: "xl/_rels/workbook.xml.rels", text: `${head}<Relationships xmlns="${pkg}/relationships">` +
      tables.map((_, i) => `<Relationship Id="rId${i + 1}" Type="${rel}/worksheet" Target="worksheets/sheet${i + 1}.xml"/>`).join("") +
      `<Relationship Id="rId${tables.length + 1}" Type="${rel}/styles" Target="styles.xml"/></Relationships>` },
    { name: "xl/styles.xml", text: `${head}<styleSheet xmlns="${main}">` +
      '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts>' +
      '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>' +
      '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>' +
      '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>' +
      '<cellXfs count="4"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>' +
      '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>' +
      '<xf numFmtId="14" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>' +
      '<xf numFmtId="4" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/></cellXfs>' +
      '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>' +
      "</styleSheet>" },
    ...tables.map((table, i) => ({ name: `xl/worksheets/sheet${i + 1}.xml`, text: sheetXml(table, words) })),
  ];
  return zipStored(files);
}

// --- the answer's event stream ---------------------------------------------------

// Server-sent events, one JSON object per `data:` line (src/reports_agent/app.py).
// Returns feed(text): call it with each decoded piece of the response.
export function sseParser(onEvent) {
  let buffer = "";
  return (piece) => {
    buffer += piece;
    let end;
    while ((end = buffer.indexOf("\n\n")) >= 0) {
      const block = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      const data = block.split("\n").filter((line) => line.startsWith("data:")).map((line) => line.slice(5).trim()).join("\n");
      if (!data) continue;
      try {
        onEvent(JSON.parse(data));
      } catch {
        // a broken event is skipped; the stream goes on
      }
    }
  };
}

// --- sign-in helpers ---------------------------------------------------------------

export function base64Url(bytes) {
  let text = "";
  for (const byte of bytes) text += String.fromCharCode(byte);
  return btoa(text).replaceAll("+", "-").replaceAll("/", "_").replace(/=+$/, "");
}

// The claims of a token, read without checking it: the page only uses them to
// show who is signed in and to know when to refresh. The runtime checks it.
export function tokenClaims(token) {
  try {
    const part = token.split(".")[1].replaceAll("-", "+").replaceAll("_", "/");
    const bytes = Uint8Array.from(atob(part), (char) => char.charCodeAt(0));
    return JSON.parse(new TextDecoder().decode(bytes));
  } catch {
    return {};
  }
}

// --- Markdown ------------------------------------------------------------------------

// The agent answers in chat with paragraphs, bold, lists and small tables.
// parseMarkdown turns that into a plain tree; app.mjs builds DOM nodes from it,
// so nothing the model writes is ever set as HTML.
//
//   blocks: {type: "p", inline} | {type: "h", level, inline} | {type: "code", text}
//           {type: "ul" | "ol", items: [inline]} | {type: "table", head: [inline], align: [..], rows: [[inline]]}
//   inline: [{t: "text" | "b" | "i" | "code", text}]

const INLINE = /\*\*([^*\n]+?)\*\*|\*([^*\s][^*\n]*?)\*|`([^`\n]+?)`/g;

export function parseInline(text) {
  const out = [];
  let last = 0;
  for (const found of text.matchAll(INLINE)) {
    if (found.index > last) out.push({ t: "text", text: text.slice(last, found.index) });
    if (found[1] !== undefined) out.push({ t: "b", text: found[1] });
    else if (found[2] !== undefined) out.push({ t: "i", text: found[2] });
    else out.push({ t: "code", text: found[3] });
    last = found.index + found[0].length;
  }
  if (last < text.length) out.push({ t: "text", text: text.slice(last) });
  return out;
}

function tableCells(line) {
  let text = line.trim();
  if (text.startsWith("|")) text = text.slice(1);
  if (text.endsWith("|")) text = text.slice(0, -1);
  return text.split("|").map((cell) => cell.trim());
}

const TABLE_RULE = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;
const BULLET = /^\s*[-*•]\s+(.*)$/;
const NUMBERED = /^\s*\d+[.)]\s+(.*)$/;
const HEADING = /^(#{1,4})\s+(.*)$/;

// The model opens Bulgarian quotes right („) and sometimes closes them with a
// straight " (seen in prod 18.11 despite the prompt). Close them right here.
export function bgQuotes(text) {
  return String(text).replace(/„([^"“”„\n]*)"/g, "„$1“");
}

export function parseMarkdown(source) {
  const lines = bgQuotes(source).replace(/\r\n?/g, "\n").split("\n");
  const blocks = [];
  let index = 0;

  while (index < lines.length) {
    const line = lines[index];
    if (!line.trim()) {
      index += 1;
      continue;
    }

    if (line.trim().startsWith("```")) {
      const code = [];
      index += 1;
      while (index < lines.length && !lines[index].trim().startsWith("```")) code.push(lines[index++]);
      index += 1;
      blocks.push({ type: "code", text: code.join("\n") });
      continue;
    }

    const heading = HEADING.exec(line);
    if (heading) {
      blocks.push({ type: "h", level: heading[1].length, inline: parseInline(heading[2].trim()) });
      index += 1;
      continue;
    }

    if (line.includes("|") && index + 1 < lines.length && TABLE_RULE.test(lines[index + 1]) && lines[index + 1].includes("-")) {
      const head = tableCells(line);
      const align = tableCells(lines[index + 1]).map((rule) => (rule.endsWith(":") && !rule.startsWith(":") ? "right" : ""));
      const rows = [];
      index += 2;
      while (index < lines.length && lines[index].trim() && lines[index].includes("|")) {
        const cells = tableCells(lines[index++]);
        while (cells.length < head.length) cells.push("");
        rows.push(cells.slice(0, head.length).map(parseInline));
      }
      blocks.push({ type: "table", head: head.map(parseInline), align, rows });
      continue;
    }

    const list = BULLET.test(line) ? BULLET : NUMBERED.test(line) ? NUMBERED : null;
    if (list) {
      const items = [];
      while (index < lines.length && list.test(lines[index])) {
        let text = list.exec(lines[index++])[1];
        // a wrapped line of the same item is indented
        while (index < lines.length && /^\s{2,}\S/.test(lines[index]) && !BULLET.test(lines[index]) && !NUMBERED.test(lines[index])) {
          text += " " + lines[index++].trim();
        }
        items.push(parseInline(text));
      }
      blocks.push({ type: list === BULLET ? "ul" : "ol", items });
      continue;
    }

    const paragraph = [];
    while (
      index < lines.length && lines[index].trim() && !lines[index].trim().startsWith("```") &&
      !HEADING.test(lines[index]) && !BULLET.test(lines[index]) && !NUMBERED.test(lines[index]) &&
      !(lines[index].includes("|") && index + 1 < lines.length && TABLE_RULE.test(lines[index + 1]))
    ) {
      paragraph.push(lines[index++].trim());
    }
    blocks.push({ type: "p", inline: parseInline(paragraph.join("\n")) });
  }
  return blocks;
}

// A cell that holds only a number (with a unit) is set to the right, like in a report.
const NUMERIC_CELL = /^[+\-−]?\d[\d\s .,]*\s*(%|€|лв\.?|кг|л|бр\.?|т)?$/;

export function isNumericCell(inline) {
  const text = inline.map((piece) => piece.text).join("").trim();
  return NUMERIC_CELL.test(text);
}
