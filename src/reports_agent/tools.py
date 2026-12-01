"""The tools the model has, and what each does when called.

    run_query(sql)                 one read-only Athena query, as the user
    find_person(text)              a typed name -> contractor codes, never names
    request_personal_data(reason)  asks the user to confirm, with the reason
    make_report(title, html, charts, data)   hands a finished report to the page

The original project this comes from also had fixed reports (a batch trace,
work cards); winelake has none yet.

Every query runs with the user's role (roles.py), never the agent's.

The model works with codes only (plan, Task 7). What it writes itself,
run_query, always runs as the general role, confirmed or not: IAM denies
that role the personal data, and the guard refuses curated_pii before
Athena is asked. The personal-data role is used by two queries written
here, never by the model: find_person (a typed name -> codes) and
person_names (codes -> names, for the page's `names` action; the answer
goes to the browser and never into the conversation). Both need a member of
the personal-data group who has confirmed the request in this conversation.

The descriptions are in Bulgarian because the model reads them together
with the Bulgarian prompt.
"""

import datetime as dt
import hashlib
import json
import re
from dataclasses import dataclass, field
from decimal import Decimal

import format_bg
from athena import QueryFailed
from loop import ToolResult
from roles import GENERAL, PERSONAL_DATA, NotAllowed
from sql_guard import SqlRejected, check_sql

MAX_ROWS = 200
# A result is read by the model on every later step of the loop, so its size
# is money. 200 short rows fit; 200 wide ones are cut here.
MAX_RESULT_CHARS = 40_000
MAX_HTML_CHARS = 200_000
MAX_CHARTS = 4
MAX_CHART_CHARS = 100_000
MAX_DATA_ROWS = 5_000
MAX_NAMES = 500  # codes the page may ask names for at once

# The reports built by our code, not written by the model.
# Fixed reports: pages the app builds itself from a ready query. The original
# project had three (batch trace, work cards); winelake has none yet.
FIXED_REPORT_TOOLS: tuple[str, ...] = ()

DATABASES = {
    GENERAL: ("marts", "curated"),
    PERSONAL_DATA: ("marts", "curated", "curated_pii"),  # only for the two queries written in this file
}

# Goes back with every result of run_query: the prompt says it, and the model
# still worked out a small figure itself now and then (18.11 prod check).
RULE_NUMBERS = (
    "В отговора си пишете само числа, които стоят в тези редове. Сбор, разлика, дял в проценти или "
    "средна стойност, които ги няма тук, се вземат с нова заявка, не се смятат наум."
)

TOOL_SPECS = [
    {
        "name": "run_query",
        "description": (
            "Изпълнява една заявка за четене (SELECT или WITH) в Athena, диалект Trino, с правата на "
            "потребителя. Таблиците се пишат с базата: marts.sales_lines, curated.invoices. Връща "
            "колоните и най-много 200 реда; ако редовете са повече, резултатът е отрязан и това е "
            "отбелязано. Групирайте и сумирайте в заявката. При грешка връща причината от Athena. "
            "Таблиците с лични данни (curated_pii) не се четат със заявка, и след потвърден достъп."
        ),
        "inputSchema": {"json": {
            "type": "object",
            "properties": {"sql": {"type": "string", "description": "Една заявка SELECT или WITH."}},
            "required": ["sql"],
        }},
    },
    {
        "name": "find_person",
        "description": (
            "Търси физическо лице (лозар, доставчик) по част от името, написано от "
            "потребителя. Връща кодове на контрагенти, вид и населено място, никога имена. Работи "
            "само след потвърден достъп до лични данни (request_personal_data). За клиенти и "
            "доставчици не е нужен: техните имена се търсят с run_query."
        ),
        "inputSchema": {"json": {
            "type": "object",
            "properties": {"text": {"type": "string", "description": "Името или част от него, поне три букви."}},
            "required": ["text"],
        }},
    },
    {
        "name": "request_personal_data",
        "description": (
            "Иска от потребителя да потвърди достъп до лични данни (имена на физически лица) за този "
            "разговор. Причината се показва на потребителя и се записва заедно с неговото име; в нея "
            "не пишете имена на хора. След потвърждението страницата показва имената на мястото на "
            "[[контрагент:код]] и find_person започва да работи; Вие продължавате да виждате само "
            "кодове. Използвайте го само когато отговорът наистина изисква имена."
        ),
        "inputSchema": {"json": {
            "type": "object",
            "properties": {"reason": {
                "type": "string",
                "description": "Кратко и конкретно, на български: за какво са нужни имената.",
            }},
            "required": ["reason"],
        }},
    },
    {
        "name": "make_report",
        "description": (
            "Показва на потребителя готова справка на една страница. Извиква се веднъж, след като "
            "числата са събрани със заявки, и само когато потребителят е поискал справка, графика "
            "или страница за печат. Формата е описан в „Как изглежда една справка“."
        ),
        "inputSchema": {"json": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Заглавие: какво и за кой период."},
                "html": {
                    "type": "string",
                    "description": "Съдържанието на страницата (без html, head, body), с числата в {{...}}.",
                },
                "charts": {
                    "type": "array",
                    "description": "Графики за местата <div data-chart=\"id\"></div> в html.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string"},
                            "spec": {"type": "object", "description": "Vega-Lite, с данните в data.values."},
                        },
                        "required": ["id", "spec"],
                    },
                },
                "data": {
                    "type": "array",
                    "description": "Таблиците за „Изтегли данните“: чисти числа и дати ГГГГ-ММ-ДД.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "columns": {"type": "array", "items": {"type": "string"}},
                            "rows": {"type": "array", "items": {"type": "array"}},
                        },
                        "required": ["name", "columns", "rows"],
                    },
                },
            },
            "required": ["title", "html"],
        }},
    },
]


def tool_config(cache: bool = True) -> dict:
    tools = [{"toolSpec": spec} for spec in TOOL_SPECS]
    if cache:
        tools.append({"cachePoint": {"type": "default"}})
    return {"tools": tools}


# What a report may not contain. The page shows it in a sandboxed frame with
# no network, so none of this could do harm there; refusing it here tells the
# model at once, instead of the user finding a broken page.
_FORBIDDEN_HTML = [
    (re.compile(r"<\s*(script|style|iframe|img|link|object|embed|form|meta|base|svg|video|audio)\b", re.I), "елемент <{0}>"),
    (re.compile(r"\son[a-z]+\s*=", re.I), "атрибут за събитие (on…=)"),
    (re.compile(r"\sstyle\s*=", re.I), "атрибут style"),
    (re.compile(r"(https?:)?//[a-z0-9]", re.I), "адрес в интернет"),
    (re.compile(r"javascript\s*:", re.I), "javascript:"),
]
_CHART_SLOT = re.compile(r"data-chart\s*=\s*[\"']([^\"']+)[\"']")


@dataclass
class Session:
    """Who is asking, and what this conversation may see."""

    email: str
    access: object  # groups.Access
    emit: object  # callable(event dict): sends one event to the page
    personal_data_confirmed: bool = False  # the user confirmed a request in this conversation (store.py)
    conversation_id: str = ""
    data_as_of: str | None = None  # the last loaded night, ISO date
    stats: dict = field(default_factory=lambda: {"queries": 0, "bytes_scanned": 0})
    # Reports saved in this turn: fingerprint of the html the model sent (or of
    # the call, for a fixed report) -> report id. app.py uses it to keep only
    # the id in the saved conversation.
    saved_reports: dict = field(default_factory=dict)
    report_titles: dict = field(default_factory=dict)  # report id -> title, for the fixed reports

    @property
    def may_see_names(self) -> bool:
        """In the personal-data group and confirmed here. The group is asked
        again on every request, so being taken out of it ends a confirmation."""
        return bool(self.access.personal_data and self.personal_data_confirmed)


class Tools:
    """`session_for(level)` returns a boto3 session acting as the user's role
    for that level (roles.assume_user_role); `run_query` is athena.run_query;
    `save_report(report)` keeps a finished report (store.Store.save_report)
    and returns its id and expiry; `record_request(reason)` keeps the agent's
    request for personal data until the user answers it
    (store.Store.request_personal_data). All passed in so the tests can use
    fakes."""

    def __init__(self, session: Session, *, session_for, run_query, workgroups: dict[str, str],
                 log=None, now=None, save_report=None, record_request=None):
        self._s = session
        self._save_report = save_report
        self._record_request = record_request
        self._session_for = session_for
        self._run_query = run_query
        self._workgroups = workgroups
        self._log = log or (lambda **fields: None)
        self._now = now or (lambda: dt.datetime.now(dt.timezone.utc))

    def execute(self, name: str, arguments: dict) -> ToolResult:
        handler = {
            "run_query": self._query,
            "find_person": self._find_person,
            "request_personal_data": self._request_personal_data,
            "make_report": self._make_report,
        }.get(name)
        if handler is None:
            return ToolResult(f"Няма инструмент „{name}“.", error=True)
        return handler(arguments)

    # --- run_query ---------------------------------------------------------

    def _athena(self, sql: str, level: str, max_rows: int = MAX_ROWS):
        check_sql(sql, DATABASES[level])
        aws = self._session_for(level)
        result = self._run_query(aws, sql, self._workgroups[level], max_rows=max_rows)
        self._s.stats["queries"] += 1
        self._s.stats["bytes_scanned"] += result.bytes_scanned
        self._log(event="query", user=self._s.email, level=level, rows=len(result.rows),
                  truncated=result.truncated, bytes_scanned=result.bytes_scanned)
        return result

    def _query(self, arguments: dict) -> ToolResult:
        sql = arguments.get("sql")
        if not isinstance(sql, str) or not sql.strip():
            return ToolResult("Липсва заявка (sql).", error=True)
        try:
            # Always the general role: what the model writes never runs with
            # the personal-data one, so no name can come back to it.
            result = self._athena(sql, GENERAL)
        except SqlRejected as error:
            return ToolResult(f"Заявката не е изпълнена: {error}", error=True)
        except NotAllowed as error:
            return ToolResult(str(error), error=True)
        except QueryFailed as error:
            return ToolResult(f"Athena върна грешка: {error}", error=True)

        rows = [[_plain(value) for value in row] for row in result.rows]
        truncated = result.truncated
        while rows and len(json.dumps(rows, ensure_ascii=False)) > MAX_RESULT_CHARS:
            rows = rows[: len(rows) // 2]
            truncated = True
        answer = {"columns": result.columns, "rows": rows, "row_count": len(rows), "truncated": truncated,
                  "rule": RULE_NUMBERS}
        if truncated:
            answer["note"] = (
                f"Показани са първите {len(rows)} реда, има още. Обобщете или стеснете заявката; "
                "не продължавайте на части."
            )
        return ToolResult(json.dumps(answer, ensure_ascii=False))

    # --- personal data -----------------------------------------------------

    def _request_personal_data(self, arguments: dict) -> ToolResult:
        reason = (arguments.get("reason") or "").strip()
        if len(reason) < 10:
            return ToolResult("Дайте конкретна причина: за какво са нужни имената.", error=True)
        if not self._s.access.personal_data:
            return ToolResult(
                "Потребителят няма право да вижда лични данни. Отговорете с кодове и му кажете, че "
                "имената са достъпни само за хората с такова право.",
                error=True,
            )
        if self._s.personal_data_confirmed:
            return ToolResult("Достъпът до лични данни вече е потвърден за този разговор.")
        if self._record_request:
            self._record_request(reason)  # first: a confirmation answers only a request that is on record
        self._log(event="personal_data_requested", user=self._s.email,
                  conversation=self._s.conversation_id, reason=reason)
        self._s.emit({"type": "personal_data_request", "reason": reason})
        return ToolResult(
            "Искането е показано на потребителя. Кажете му с едно изречение какво трябва да потвърди "
            "и отговорете на въпроса му с кодовете във вида [[контрагент:код]]: имената ще се появят "
            "на местата им, щом потвърди. Не искайте достъп втори път."
        )

    def _find_person(self, arguments: dict) -> ToolResult:
        text = (arguments.get("text") or "").strip()
        if len(text) < 3:
            return ToolResult("Нужни са поне три букви от името.", error=True)
        if not self._s.access.personal_data:
            return ToolResult(
                "Потребителят няма право да вижда лични данни, затова не може да се търси по име. "
                "Помолете го за кода на контрагента.",
                error=True,
            )
        if not self._s.personal_data_confirmed:
            return ToolResult(
                "Търсенето по име изисква потвърден достъп до лични данни. Извикайте "
                "request_personal_data с причина.",
                error=True,
            )
        # The text goes into a string literal: quotes doubled, LIKE wildcards
        # escaped. check_sql still sees one SELECT on allowed databases.
        literal = text.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_").replace("'", "''")
        # The people in winelake are the growers (лозари): their names are in
        # curated_pii.growers, the code and the station in curated.growers.
        sql = (
            "SELECT p.grower_id, g.station_id "
            "FROM curated_pii.growers p "
            "LEFT JOIN curated.growers g ON g.grower_id = p.grower_id AND g.is_current "
            f"WHERE p.is_current AND lower(p.grower_name) LIKE '%{literal}%' ESCAPE '\\' "
            "ORDER BY p.grower_id LIMIT 20"
        )
        try:
            result = self._athena(sql, PERSONAL_DATA, max_rows=20)
        except (SqlRejected, NotAllowed, QueryFailed) as error:
            return ToolResult(f"Търсенето не се получи: {error}", error=True)
        found = [
            {"contractor_id": row[0], "station_id": row[1]} for row in result.rows
        ]
        if not found:
            return ToolResult("Няма контрагент с такова име.")
        return ToolResult(json.dumps({"contractors": found}, ensure_ascii=False))

    # --- make_report -------------------------------------------------------

    def _make_report(self, arguments: dict) -> ToolResult:
        try:
            report = build_report(arguments)
        except ValueError as error:
            return ToolResult(f"Справката не е показана: {error} Поправете и извикайте make_report отново.", error=True)
        saved = self._show(report, report_fingerprint(arguments["html"]))
        if saved:
            return ToolResult(
                "Справката е показана на потребителя и е запазена в „Моите справки“ до "
                f"{format_bg.date(saved['expires_on'])}. Кажете му с едно-две изречения какво показва и "
                "до кога се пази; не преразказвайте таблиците."
            )
        return ToolResult(
            "Справката е показана на потребителя, но не успях да я запазя в „Моите справки“. Кажете му "
            "с едно-две изречения какво показва и че ако му трябва, да я разпечата или да изтегли данните сега."
        )


    def _show(self, report: dict, key: str, kind: str = "written") -> dict | None:
        """Stamps a finished report (the header of the page comes from here),
        saves it and sends it to the page. Returns the saved id and expiry, or
        None when saving failed: the user still gets the page."""
        report.update(
            data_as_of=self._s.data_as_of,
            created_by=self._s.access.name or self._s.email,
            created_at=self._now().isoformat(timespec="seconds"),
            personal_data=self._s.may_see_names,
        )
        self._log(event="report", user=self._s.email, kind=kind, charts=len(report["charts"]),
                  tables=len(report["data"]), html_chars=len(report["html"]))
        saved = None
        if self._save_report:
            try:
                saved = self._save_report(report)
            except Exception as error:  # the user still gets the page; only the copy is missing
                self._log(event="report_not_saved", user=self._s.email, error=type(error).__name__)
        if saved:
            report.update(saved)
            self._s.saved_reports[key] = saved["id"]
            self._s.report_titles[saved["id"]] = report["title"]
        self._s.emit({"type": "report", "report": report})
        return saved

    # --- the fixed reports -------------------------------------------------


def call_fingerprint(name: str, arguments: dict) -> str:
    """Finds a fixed-report call again in the conversation by what it was called with."""
    text = json.dumps([name, arguments], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def name_codes(codes) -> list[int]:
    """What the page may ask names for: a short list of contractor codes,
    whole numbers (as numbers or as text, the way they stand in a marker).
    Raises ValueError for anything else: the codes go into a query."""
    if not isinstance(codes, list) or not codes or len(codes) > MAX_NAMES:
        raise ValueError("codes")
    numbers = set()
    for code in codes:
        if isinstance(code, bool) or not isinstance(code, (int, str)):
            raise ValueError("codes")
        text = str(code).strip()
        if not re.fullmatch(r"-?[0-9]{1,18}", text):
            raise ValueError("codes")
        numbers.add(int(text))
    return sorted(numbers)


def person_names(codes: list[int], *, aws, run_query, workgroup: str) -> dict[str, str]:
    """Contractor code -> name, for the page to put in place of the
    [[контрагент:код]] markers. `aws` is the user's personal-data role
    (roles.assume_user_role). The answer is for the browser only: it is never
    added to a conversation, a saved report or a log."""
    sql = (
        "SELECT grower_id, grower_name FROM curated_pii.growers "
        f"WHERE is_current AND grower_id IN ({', '.join(str(code) for code in codes)})"
    )
    check_sql(sql, DATABASES[PERSONAL_DATA])
    result = run_query(aws, sql, workgroup, max_rows=len(codes))
    return {str(row[0]): row[1].strip() for row in result.rows if isinstance(row[1], str) and row[1].strip()}


def report_fingerprint(html: str) -> str:
    """Finds a make_report call again in the conversation by the html it was given."""
    return hashlib.sha256(html.encode("utf-8")).hexdigest()


def _plain(value):
    """A query value as JSON: decimals as text, so no digit is lost on the
    way to the model."""
    if isinstance(value, Decimal):
        return f"{value:f}"
    return value


def build_report(arguments: dict) -> dict:
    """Checks what the model passed to make_report and renders the {{...}}
    placeholders. Raises ValueError with a reason the model can act on."""
    title = arguments.get("title")
    html = arguments.get("html")
    charts = arguments.get("charts") or []
    data = arguments.get("data") or []

    if not isinstance(title, str) or not title.strip():
        raise ValueError("Липсва заглавие.")
    if not isinstance(html, str) or not html.strip():
        raise ValueError("Липсва съдържание (html).")
    if len(html) > MAX_HTML_CHARS:
        raise ValueError("Съдържанието е твърде дълго; покажете по-малко редове, а пълните дайте в data.")
    for pattern, what in _FORBIDDEN_HTML:
        found = pattern.search(html)
        if found:
            raise ValueError(f"В html има {what.format(found.group(1) if found.groups() else '')}, а не е позволено.")

    title = format_bg.render(title.strip())
    html = format_bg.render(html)

    if not isinstance(charts, list) or len(charts) > MAX_CHARTS:
        raise ValueError(f"Най-много {MAX_CHARTS} графики.")
    ids = []
    for chart in charts:
        if not isinstance(chart, dict) or not isinstance(chart.get("id"), str) or not isinstance(chart.get("spec"), dict):
            raise ValueError("Всяка графика има id (текст) и spec (обект).")
        text = json.dumps(chart["spec"], ensure_ascii=False)
        if len(text) > MAX_CHART_CHARS:
            raise ValueError(f"Графиката „{chart['id']}“ носи твърде много данни; обобщете ги.")
        if _has_key(chart["spec"], "url"):
            raise ValueError(f"Графиката „{chart['id']}“ сочи към адрес (url); данните трябва да са в data.values.")
        ids.append(chart["id"])
    if len(set(ids)) != len(ids):
        raise ValueError("Две графики са с еднакъв id.")
    slots = _CHART_SLOT.findall(html)
    missing = sorted(set(slots) - set(ids))
    unused = sorted(set(ids) - set(slots))
    if missing:
        raise ValueError(f"В html има място за графика без графика: {', '.join(missing)}.")
    if unused:
        raise ValueError(f"Графика без място в html (<div data-chart=\"id\"></div>): {', '.join(unused)}.")

    if not isinstance(data, list):
        raise ValueError("data е списък от таблици.")
    total = 0
    for table in data:
        if (
            not isinstance(table, dict)
            or not isinstance(table.get("name"), str)
            or not isinstance(table.get("columns"), list)
            or not isinstance(table.get("rows"), list)
        ):
            raise ValueError("Всяка таблица в data има name, columns и rows.")
        width = len(table["columns"])
        for row in table["rows"]:
            if not isinstance(row, list) or len(row) != width:
                raise ValueError(f"В таблицата „{table['name']}“ има ред с различен брой клетки от колоните.")
        total += len(table["rows"])
    if total > MAX_DATA_ROWS:
        raise ValueError(f"Данните за изтегляне са над {MAX_DATA_ROWS} реда; обобщете ги.")

    return {"title": title, "html": html, "charts": charts, "data": data}


def _has_key(node, key: str) -> bool:
    if isinstance(node, dict):
        return any(k == key or _has_key(v, key) for k, v in node.items())
    if isinstance(node, list):
        return any(_has_key(item, key) for item in node)
    return False
