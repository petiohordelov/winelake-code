// Run with: node --test web/tests
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  base64Url, bgQuotes, csvCell, csvText, fileName, fillMarkers, formatDate, isNumericCell, markerCodes, parseInline, parseMarkdown,
  sheetNames, sseParser, tokenClaims, xlsxBytes,
} from "../reports/lib.mjs";

test("dates are written the Bulgarian way", () => {
  assert.equal(formatDate("2026-11-15"), "15.11.2026 г.");
  assert.equal(formatDate("2027-11-15T09:30:00+00:00"), "15.11.2027 г.");
  assert.equal(formatDate(null), "");
  assert.equal(formatDate("скоро"), "скоро");
});

test("a name marker shows the code until the name is known", () => {
  assert.equal(fillMarkers("от [[контрагент:1234]] и [[ контрагент : 77 ]]", "контрагент"), "от контрагент 1234 и контрагент 77");
  assert.equal(fillMarkers("[[контрагент:1234]]", "контрагент", { 1234: "Иван Иванов" }), "Иван Иванов");
  // Only a name the agent returned for that code: nothing inherited from Object.
  assert.equal(fillMarkers("[[контрагент:constructor]]", "контрагент", {}), "контрагент\u00a0constructor");
  assert.equal(fillMarkers("[[контрагент:7]] и [[контрагент:8]]", "контрагент", { 7: "Иван Иванов" }), "Иван Иванов и контрагент\u00a08");
});

test("the codes to ask names for are read out of everything the page shows", () => {
  const report = {
    title: "Грозде от [[контрагент:7]]",
    html: "<td>[[контрагент:1234]]</td><td>[[ контрагент : 77 ]]</td>",
    charts: [{ id: "a", spec: { data: { values: [{ who: "[[контрагент:88]]", litres: 5 }] } } }],
    data: [{ name: "Грозде", columns: ["Производител"], rows: [["[[контрагент:1234]]", 12], ["[[контрагент:-1]]", null]] }],
  };
  assert.deepEqual([...markerCodes(report)].sort(), ["-1", "1234", "7", "77", "88"]);
  assert.deepEqual([...markerCodes(["текст без кодове", null, 5, { a: undefined }])], []);
  // What is not a whole number is not a code, and is never sent to the agent.
  assert.deepEqual([...markerCodes("[[контрагент:1 OR 1=1]] [[контрагент:abc]] [[контрагент:12.5]] [[контрагент:9]]")], ["9"]);
});

test("csv cells follow the agent's format_bg", () => {
  assert.equal(csvCell(1234567.89), "1234567,89");
  assert.equal(csvCell(-0.5), "-0,5");
  assert.equal(csvCell(12), "12");
  assert.equal(csvCell(1e-7), "0,0000001");
  assert.equal(csvCell(null), "");
  assert.equal(csvCell(true), "да");
  assert.equal(csvCell("2026-10-31"), "31.10.2026");
  assert.equal(csvCell("=SUM(A1)"), "'=SUM(A1)");
  assert.equal(csvCell("-5 лв."), "'-5 лв.");
  assert.equal(csvCell("Каберне"), "Каберне");
});

test("csv opens in a Bulgarian Excel", () => {
  const text = csvText([{ name: "Приход", columns: ["Месец", "Приход, €"], rows: [["2025-01-01", 1500.5], ["Общо; \"всичко\"", 3]] }]);
  assert.equal(text, "﻿Месец;Приход, €\r\n01.01.2025;1500,5\r\n\"Общо; \"\"всичко\"\"\";3\r\n");
});

test("csv with two tables names each of them", () => {
  const text = csvText([
    { name: "По месеци", columns: ["А"], rows: [[1]] },
    { name: "По клиенти", columns: ["Б"], rows: [[2]] },
  ]);
  assert.equal(text, "﻿По месеци\r\nА\r\n1\r\n\r\nПо клиенти\r\nБ\r\n2\r\n");
});

test("file names lose what Windows refuses", () => {
  assert.equal(fileName("Приход: по месеци / 2025 г.", "csv"), "Приход по месеци 2025 г.csv");
  assert.equal(fileName("???", "csv"), "spravka.csv");
});

test("the event stream is cut into events across pieces", () => {
  const events = [];
  const feed = sseParser((event) => events.push(event));
  feed('data: {"type":"status","text":"Чета');
  feed(' данните…"}\n\ndata: {"type":"text","text":"а"}\n\ndata: не е json\n\ndata: {"type":"done"}\n');
  assert.equal(events.length, 2);
  feed("\n");
  assert.deepEqual(events.map((event) => event.type), ["status", "text", "done"]);
  assert.equal(events[0].text, "Чета данните…");
});

test("token claims are read, a broken token gives none", () => {
  const payload = base64Url(new TextEncoder().encode(JSON.stringify({ email: "някой@winelake.bg", exp: 5 })));
  assert.deepEqual(tokenClaims(`x.${payload}.y`), { email: "някой@winelake.bg", exp: 5 });
  assert.deepEqual(tokenClaims("nonsense"), {});
});

test("inline bold, italic and code", () => {
  assert.deepEqual(parseInline("Общо **3 702 962 €** за *2025 г.* от `marts`"), [
    { t: "text", text: "Общо " }, { t: "b", text: "3 702 962 €" }, { t: "text", text: " за " },
    { t: "i", text: "2025 г." }, { t: "text", text: " от " }, { t: "code", text: "marts" },
  ]);
  assert.deepEqual(parseInline("2 * 3 * 4"), [{ t: "text", text: "2 * 3 * 4" }]);
});

test("a chat answer with a table, a list and a heading", () => {
  const blocks = parseMarkdown([
    "Приходът по месеци:", "",
    "| Месец | Приход, € |", "|---|---:|", "| януари | 250 000 |", "| **Общо** | **3 702 962** |", "",
    "- първо", "- второ", "  продължение", "",
    "1. едно", "2. две", "",
    "## Как е сметнато", "По фактури,", "без ДДС.",
  ].join("\n"));
  assert.deepEqual(blocks.map((block) => block.type), ["p", "table", "ul", "ol", "h", "p"]);
  const table = blocks[1];
  assert.deepEqual(table.align, ["", "right"]);
  assert.equal(table.rows.length, 2);
  assert.deepEqual(table.rows[1][1], [{ t: "b", text: "3 702 962" }]);
  assert.equal(blocks[2].items[1][0].text, "второ продължение");
  assert.equal(blocks[3].items.length, 2);
  assert.equal(blocks[4].level, 2);
  assert.equal(blocks[5].inline[0].text, "По фактури,\nбез ДДС.");
});

test("script in an answer stays text", () => {
  const blocks = parseMarkdown("<script>alert(1)</script>");
  assert.deepEqual(blocks, [{ type: "p", inline: [{ t: "text", text: "<script>alert(1)</script>" }] }]);
});

test("numeric cells are recognised", () => {
  assert.equal(isNumericCell(parseInline("**3 702 962 €**")), true);
  assert.equal(isNumericCell(parseInline("12,5 %")), true);
  assert.equal(isNumericCell(parseInline("-1 250 кг")), true);
  assert.equal(isNumericCell(parseInline("януари 2025")), false);
  assert.equal(isNumericCell(parseInline("")), false);
});

// The workbook is a zip with the files stored as they are, so its XML can be read straight from the bytes.
const workbookText = (tables) => new TextDecoder().decode(xlsxBytes(tables, { yes: "да", no: "не", sheet: "Данни" }));

test("the Excel file keeps numbers, dates and text apart", () => {
  const text = workbookText([{ name: "Приход", columns: ["Месец", "Приход, €", "Брой", "Активен"], rows: [["2026-03-01", 1234.5, 12, true], ["=SUM(A1)", null, -3, false]] }]);
  assert.ok(text.startsWith("PK"));
  assert.ok(text.includes('<sheet name="Приход" sheetId="1" r:id="rId1"/>'));
  assert.ok(text.includes('<c r="A1" s="1" t="inlineStr"><is><t xml:space="preserve">Месец</t></is></c>'));
  assert.ok(text.includes('<c r="A2" s="2"><v>46082</v></c>')); // 01.03.2026 as Excel's day number
  assert.ok(text.includes('<c r="B2" s="3"><v>1234.5</v></c>'));
  assert.ok(text.includes('<c r="C2"><v>12</v></c>'));
  assert.ok(text.includes('<c r="D2" t="inlineStr"><is><t xml:space="preserve">да</t></is></c>'));
  // a formula from the data is text, and an empty cell is left out
  assert.ok(text.includes('<c r="A3" t="inlineStr"><is><t xml:space="preserve">=SUM(A1)</t></is></c>'));
  assert.ok(!text.includes('r="B3"'));
  assert.ok(!text.includes("<f>"));
});

test("the Excel file has a sheet per table and escapes what XML needs", () => {
  const text = workbookText([
    { name: "По клиенти", columns: ["Клиент"], rows: [["Иванов & син <ООД>"]] },
    { name: "По клиенти", columns: ["A"], rows: [] },
  ]);
  assert.ok(text.includes("Иванов &amp; син &lt;ООД&gt;"));
  assert.ok(text.includes('<sheet name="По клиенти" sheetId="1"'));
  assert.ok(text.includes('<sheet name="По клиенти (2)" sheetId="2"'));
  assert.ok(text.includes("xl/worksheets/sheet2.xml"));
});

test("sheet names are what Excel accepts", () => {
  assert.deepEqual(sheetNames(["Продажби: 01/2026 [€]?"]), ["Продажби 01 2026 €"]);
  assert.deepEqual(sheetNames([""]), ["Данни"]);
  assert.deepEqual(sheetNames(["", null]), ["Данни 1", "Данни 2"]);
  const long = sheetNames(["Много дълго име на таблица с продажбите по клиенти", "Много дълго име на таблица с продажбите по артикули"]);
  assert.ok(long.every((name) => name.length <= 31));
  assert.notEqual(long[0], long[1]);
});

test("a Bulgarian quote closed with a straight one is closed right", () => {
  assert.equal(bgQuotes('пази се в „Моите справки" до'), "пази се в „Моите справки“ до");
  assert.equal(bgQuotes("вече е „правилно“ тук"), "вече е „правилно“ тук");
  assert.equal(bgQuotes('код "x" остава'), 'код "x" остава');
  assert.equal(parseMarkdown('В „Моите справки".')[0].inline[0].text, "В „Моите справки“.");
});
