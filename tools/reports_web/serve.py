"""Serves web/reports on http://localhost:8765 the way CloudFront will: the
same security headers (the CSP of terraform/services/reports/web.tf),
config.js made here instead of by Terraform.

Two ways to run it, from the repo root:

    py -3.14 tools/reports_web/serve.py --mock
        No AWS at all. Sign-in is one click; the page starts empty and every
        question gets a plain note that the model is not enabled yet. No
        invented numbers anywhere.

    py -3.14 tools/reports_web/serve.py --client-id <id> --domain <hosted domain> --runtime-arn <arn>
        The real dev sign-in and the real dev agent (terraform outputs
        reports_web_client_id, reports_hosted_domain, reports_agent_runtime_arn).
        http://localhost:8765/callback is an allowed callback of the dev
        client only.

Standard library only, except for the two fixed reports of the mock („партида“
and „работна карта“), which run the agent's own page builders on the tests'
invented lake and so need duckdb (src/reports_agent/requirements-dev.txt).
Not deployed anywhere; if the CSP changes in web.tf, change it here too.
"""

import argparse
import json
import mimetypes
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "web" / "reports"
PORT = 8765

TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".woff2": "font/woff2",
    ".webp": "image/webp",
    ".txt": "text/plain; charset=utf-8",
}


def page_csp(connect: str) -> str:
    return (
        "default-src 'none'; script-src 'self'; worker-src 'self'; style-src 'self'; font-src 'self'; "
        f"img-src 'self' data:; connect-src {connect}; frame-src 'self'; base-uri 'none'; form-action 'none'; "
        "frame-ancestors 'none'"
    )


# --- the fake agent (--mock) ---------------------------------------------------

MONTHS = [
    ("2025-01-01", 268410.55), ("2025-02-01", 241903.10), ("2025-03-01", 287655.42), ("2025-04-01", 301220.87),
    ("2025-05-01", 318904.33), ("2025-06-01", 296711.09), ("2025-07-01", 289340.76), ("2025-08-01", 305118.20),
    ("2025-09-01", 322870.64), ("2025-10-01", 338455.91), ("2025-11-01", 349206.48), ("2025-12-01", 383164.66),
]
CLIENTS = [
    ("Верига „Изгрев“ ООД", 912340.10), ("Винен свят АД", 644118.75), ("Търговия Балкан ЕООД", 498207.33),
    ("[[контрагент:1234]]", 301455.20), ("Хоризонт Фуудс ООД", 255980.64), ("Други", 1090859.99),
]
TOTAL = round(sum(value for _, value in MONTHS), 2)
# Invented people, for the names-by-reference flow (the `names` action).
PEOPLE = {"1234": "Стоян Примеров Тестов", "2051": "Измислена Образцова Пробна", "2077": "Проба Примерова Нямашка"}
GROWER_KG = [("2051", 18420), ("1234", 15310), ("2077", 9875)]


def money(value: float) -> str:
    whole, frac = f"{value:,.2f}".split(".")
    return whole.replace(",", " ") + "," + frac + " €"


def money0(value: float) -> str:
    return f"{round(value):,}".replace(",", " ") + " €"


def percent(value: float) -> str:
    return f"{value:.1f}".replace(".", ",") + " %"


MONTH_NAMES = ["януари", "февруари", "март", "април", "май", "юни", "юли", "август", "септември", "октомври", "ноември", "декември"]


def mock_report() -> dict:
    rows = "".join(
        f"<tr><td>{MONTH_NAMES[i]}</td><td class=\"num\">{money(value)}</td><td class=\"num\">{percent(value / TOTAL * 100)}</td></tr>"
        for i, (_, value) in enumerate(MONTHS)
    )
    html = (
        f"<p>Приходът по фактури без ДДС за 2025 г. е {money0(TOTAL)}. Най-силният месец е декември, "
        "най-слабият е февруари; второто полугодие е с около 9 % над първото.</p>"
        "<div class=\"kpis\">"
        f"<div class=\"kpi\"><span class=\"kpi-label\">Приход без ДДС</span><span class=\"kpi-value\">{money0(TOTAL)}</span></div>"
        f"<div class=\"kpi\"><span class=\"kpi-label\">Средно на месец</span><span class=\"kpi-value\">{money0(TOTAL / 12)}</span></div>"
        "<div class=\"kpi\"><span class=\"kpi-label\">Клиенти с фактури</span><span class=\"kpi-value\">214</span></div>"
        "</div>"
        "<h3>Приход по месеци</h3><div data-chart=\"po-mesetsi\"></div>"
        "<h3>Приход по клиенти</h3><div data-chart=\"po-klienti\"></div>"
        "<h3>Числата по месеци</h3>"
        "<table><thead><tr><th>Месец</th><th class=\"num\">Приход без ДДС, €</th><th class=\"num\">Дял</th></tr></thead>"
        f"<tbody>{rows}<tr class=\"total\"><td>Общо</td><td class=\"num\">{money(TOTAL)}</td><td class=\"num\">100,0 %</td></tr></tbody></table>"
        "<p class=\"note\">Как е сметнато: фактури с дата от 01.01.2025 г. до 31.12.2025 г., без ДДС, "
        "намалени с кредитните известия за същия период. Експедициите без фактура не са включени. "
        "Числата са измислени, за проба на страницата.</p>"
    )
    return {
        "title": "Приход по фактури без ДДС по месеци, 2025 г.",
        "html": html,
        "charts": [
            {"id": "po-mesetsi", "spec": {
                "data": {"values": [{"Месец": month, "Приход, €": value} for month, value in MONTHS]},
                "mark": "bar",
                "encoding": {
                    "x": {"field": "Месец", "type": "temporal", "timeUnit": "yearmonth"},
                    "y": {"field": "Приход, €", "type": "quantitative"},
                },
            }},
            {"id": "po-klienti", "spec": {
                "data": {"values": [{"Клиент": name, "Приход, €": value} for name, value in CLIENTS]},
                "mark": "bar",
                "encoding": {
                    "y": {"field": "Клиент", "type": "nominal", "sort": "-x"},
                    "x": {"field": "Приход, €", "type": "quantitative"},
                },
            }},
        ],
        "data": [
            {"name": "Приход по месеци", "columns": ["Месец", "Приход без ДДС, €"], "rows": [[m, v] for m, v in MONTHS]},
            {"name": "Приход по клиенти", "columns": ["Клиент", "Приход без ДДС, €"], "rows": [[n, v] for n, v in CLIENTS]},
        ],
        "data_as_of": "2026-03-02",
        "created_by": "demo@winelake.example",
        "created_at": "2026-11-15T09:12:00+00:00",
        "personal_data": False,
    }


def mock_fixed_report(kind: str) -> dict:
    """The batch trace or the work cards, built by the agent's own code
    (src/reports_agent/fixed_reports.py) from the invented lake of its tests."""
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src" / "reports_agent"))
    import fixed_reports
    import test_fixed_reports as sample

    query = sample.lake_query(sample.sample_lake())
    if kind == "trace":
        report, _ = fixed_reports.trace_batch("L214110326", query=query, with_people=True)
    else:
        report, _ = fixed_reports.work_cards_on("2026-03-11", query=query)
    return {**report, "data_as_of": "2026-03-11", "created_by": "demo@winelake.example",
            "created_at": "2026-11-18T09:12:00+00:00", "personal_data": kind == "trace"}


class Mock:
    """A conversation or two and a report, kept in memory."""

    def __init__(self) -> None:
        self.asked: set[str] = set()      # conversations where the agent asked for names
        self.confirmed: set[str] = set()  # ... and the user said yes
        # Starts empty: no invented conversations, reports or numbers.
        self.reports: dict = {}
        self.conversations: dict = {}

    @staticmethod
    def answer() -> str:
        lines = ["Приходът по фактури без ДДС за 2025 г. е **" + money0(TOTAL) + "**. По тримесечия:", "",
                 "| Тримесечие | Приход без ДДС | Дял |", "|---|---:|---:|"]
        for quarter in range(4):
            value = sum(v for _, v in MONTHS[quarter * 3:quarter * 3 + 3])
            lines.append(f"| {quarter + 1}. тримесечие | {money0(value)} | {percent(value / TOTAL * 100)} |")
        lines += [f"| **Общо** | **{money0(TOTAL)}** | **100,0 %** |", "",
                  "Най-силен е декември, най-слаб е февруари. Числата са по фактури, намалени с кредитните известия."]
        return "\n".join(lines)

    def action(self, body: dict) -> dict:
        name, kind, item = body.get("action"), body.get("kind"), body.get("id")
        if name == "list":
            return {
                "conversations": [{"id": key, **{k: v for k, v in c.items() if k != "messages"}} for key, c in self.conversations.items()],
                "reports": [{"id": key, "title": r["title"], "created_at": r["created_at"], "data_as_of": r["data_as_of"],
                             "conversation_id": "conv-0000001", "personal_data": r["personal_data"],
                             "expires_on": r["expires_on"], "expiring_soon": r["expiring_soon"]} for key, r in self.reports.items()],
                "usage": {"percent": 0, "over": False},
            }
        if name == "export":
            print(f"export logged: {item} {body.get('format')}")
            return {"ok": True}
        if name == "confirm_personal_data":
            if body.get("conversation_id") not in self.asked:
                return {"error": "Няма искане за лични данни, което да потвърдите.", "code": 409}
            self.confirmed.add(body["conversation_id"])
            print(f"personal data confirmed: {body['conversation_id']}")
            return {"confirmed": True}
        if name == "names":
            if body.get("conversation_id") not in self.confirmed:
                return {"error": "Достъпът до лични данни не е потвърден за този разговор.", "code": 403}
            return {"names": {str(code): PEOPLE[str(code)] for code in body.get("codes") or [] if str(code) in PEOPLE}}
        store = self.reports if kind == "report" else self.conversations
        if name == "open" and item in store:
            return {"id": item, **store[item]}
        if name == "delete" and item in store:
            del store[item]
            return {"deleted": True}
        if name in ("open", "delete"):
            return {"error": "Няма такъв запис. Може да е изтрит или срокът му да е изтекъл.", "code": 404}
        return {"error": "Това действие още не е налично.", "code": 400}

    def chat(self, body: dict, emit) -> None:
        message = body.get("message", "")
        conversation = self.conversations.setdefault(body.get("conversation_id") or "conv-new", {
            "title": message[:60], "has_report": False, "expires_on": "2027-11-15", "expiring_soon": False, "messages": []})
        conversation["last_message_at"] = "2026-11-15T12:00:00+00:00"
        conversation["messages"].append({"role": "user", "text": message})
        # No invented answers: until Amazon Bedrock is enabled for the account,
        # the page says so plainly instead of making numbers up.
        emit({"type": "status", "text": "Чета данните…"})
        time.sleep(0.8)
        reply = {"role": "assistant", "text": ""}
        text = ("Ботът още не е свързан с езиковия модел: AWS още не е отворил лимита в Amazon Bedrock за този акаунт. "
                "Затова тук няма отговор с числа. Справките в момента се правят с SQL заявки в Amazon Athena.")
        for start in range(0, len(text), 12):
            emit({"type": "text", "text": text[start:start + 12]})
            time.sleep(0.03)
        reply["text"] = text
        conversation["messages"].append(reply)
        emit({"type": "done", "usage": {"input_tokens": 21, "output_tokens": 300}})


# --- the server ------------------------------------------------------------------


def make_handler(config: dict, mock: Mock | None):
    connect = "'self'" if mock else f"https://bedrock-agentcore.{config['region']}.amazonaws.com {config['hosted_domain']}"

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args) -> None:
            pass

        def _send(self, status: int, content_type: str, data: bytes, csp: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Security-Policy", csp)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            path = self.path.split("?")[0]
            csp = page_csp(connect)
            if path == "/config.js":
                text = "window.REPORTS_CONFIG = " + json.dumps(config, ensure_ascii=False) + ";\n"
                return self._send(200, TYPES[".js"], text.encode("utf-8"), csp)
            if path in ("/", "/callback"):
                path = "/index.html"
            file = (ROOT / path.lstrip("/")).resolve()
            if ROOT not in file.parents or not file.is_file():
                return self._send(404, TYPES[".txt"], b"not found", csp)
            content_type = TYPES.get(file.suffix) or mimetypes.guess_type(file.name)[0] or "application/octet-stream"
            self._send(200, content_type, file.read_bytes(), csp)

        def do_POST(self) -> None:
            if not mock or self.path.split("?")[0] != "/mock/invocations":
                return self._send(404, TYPES[".txt"], b"not found", page_csp(connect))
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            if body.get("action", "chat") != "chat":
                data = json.dumps(mock.action(body), ensure_ascii=False).encode("utf-8")
                return self._send(200, "application/json; charset=utf-8", data, page_csp(connect))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()

            def emit(event: dict) -> None:
                data = b"data: " + json.dumps(event, ensure_ascii=False).encode("utf-8") + b"\n\n"
                self.wfile.write(f"{len(data):X}\r\n".encode("ascii") + data + b"\r\n")
                self.wfile.flush()

            try:
                mock.chat(body, emit)
                self.wfile.write(b"0\r\n\r\n")
            except OSError:
                pass

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve the reports page locally.")
    parser.add_argument("--mock", action="store_true", help="no AWS: fake sign-in and a fake agent")
    parser.add_argument("--client-id", default="")
    parser.add_argument("--domain", default="", help="https://<prefix>.auth.eu-central-1.amazoncognito.com")
    parser.add_argument("--runtime-arn", default="")
    parser.add_argument("--region", default="eu-central-1")
    args = parser.parse_args()
    if not args.mock and not (args.client_id and args.domain and args.runtime_arn):
        parser.error("give --mock, or --client-id, --domain and --runtime-arn")

    if args.mock:
        config = {"mock": True, "invoke_url": "/mock/invocations", "region": args.region}
    else:
        config = {
            "region": args.region, "client_id": args.client_id, "hosted_domain": args.domain.rstrip("/"),
            "runtime_arn": args.runtime_arn, "identity_provider": "IdentityCenter",
            "redirect_uri": f"http://localhost:{PORT}/callback",
        }
    server = ThreadingHTTPServer(("127.0.0.1", PORT), make_handler(config, Mock() if args.mock else None))
    server.daemon_threads = True
    print(f"http://localhost:{PORT}/  ({'mock' if args.mock else 'dev agent'})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
