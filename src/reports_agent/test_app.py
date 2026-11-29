import base64
import http.client
import json
import threading
from http.server import ThreadingHTTPServer

import app
import loop
import store
from athena import QueryResult
from groups import Access
from test_loop import FakeBedrock, Throttled, text_answer, tool_call
from test_store import FakeDynamo, FakeS3

EMAIL = "dimitar@winelake.example"
CONVERSATION = "c" * 40
CONFIG = {
    "region": "eu-central-1",
    "model_id": "eu.anthropic.test",
    "general_role_arn": "arn:aws:iam::111111111111:role/datalake/reports-general-dev",
    "pii_role_arn": "arn:aws:iam::111111111111:role/datalake/reports-pii-dev",
    "general_workgroup": "reports",
    "pii_workgroup": "reports-pii",
    "freshness_table": "sales_lines",
    "prompt_cache": True,
}


def token(claims: dict) -> str:
    part = lambda data: base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()
    return f"Bearer {part({'alg': 'RS256'})}.{part(claims)}.signature"


class FakeGroups:
    def __init__(self, access):
        self.access = access
        self.asked = []

    def user_access(self, email):
        self.asked.append(email)
        return self.access


class FakeSts:
    def __init__(self):
        self.calls = []

    def assume_role(self, **kwargs):
        self.calls.append(kwargs)
        return {"Credentials": {"AccessKeyId": "A", "SecretAccessKey": "S", "SessionToken": "T"}}


class FakeAws:
    """What assume_user_role returns: a session whose Glue knows the last night."""

    def __init__(self, **credentials):
        pass

    def client(self, name):
        assert name == "glue"
        return self

    def get_table(self, DatabaseName, Name):
        assert (DatabaseName, Name) == ("curated", "sales_lines")
        return {"Table": {"Parameters": {"merged_night": "2026-11-14"}}}


def make_store():
    return store.Store(s3=FakeS3(), dynamodb=FakeDynamo(), bucket="winelake-dev-reports",
                       table="winelake-dev-reports", log=app.log)


def make_agent(script, access=Access(general=True, personal_data=False), the_store=None):
    bedrock = FakeBedrock(script)
    sts = FakeSts()
    queries = []

    def run_query(aws, sql, workgroup, max_rows=200):
        queries.append((sql, workgroup))
        return QueryResult(["n"], [[42]], False, 2048)

    agent = app.Agent(config=CONFIG, bedrock=bedrock, sts=sts, group_lookup=FakeGroups(access),
                      store=the_store or make_store(),
                      session_factory=FakeAws, run_query=run_query, sleep=lambda seconds: None)
    return agent, bedrock, sts, queries


def chat(agent, message="Колко реда има?", conversation_id=CONVERSATION, email=EMAIL):
    events = []
    agent.chat(email=email, conversation_id=conversation_id, message=message, emit=events.append)
    return events


def test_email_from_token():
    assert app.email_from_token(token({"email": "Dimitar@Winelake.example ", "username": "IdentityCenter_x"})) == EMAIL
    assert app.email_from_token(token({"username": "no-email"})) is None
    assert app.email_from_token("Bearer not.a.token") is None
    assert app.email_from_token("Basic abc") is None
    assert app.email_from_token(None) is None


def test_chat_answers_with_a_query_as_the_user():
    agent, bedrock, sts, queries = make_agent([
        tool_call("run_query", {"sql": "SELECT count(*) AS n FROM marts.sales_lines"}),
        text_answer(["Редовете са 42."]),
    ])
    events = chat(agent)

    assert [e["type"] for e in events] == ["status", "text", "done"]
    assert events[0]["text"] == "Чета данните…"
    assert events[1]["text"] == "Редовете са 42."
    assert events[-1]["usage"]["model_calls"] == 2
    assert queries == [("SELECT count(*) AS n FROM marts.sales_lines", "reports")]
    # Both AWS calls on the data (the last night, the query) were made as the user.
    assert {call["SourceIdentity"] for call in sts.calls} == {EMAIL}
    assert {call["RoleArn"] for call in sts.calls} == {CONFIG["general_role_arn"]}
    # The model was told the date of the data, after the cached part.
    system = bedrock.requests[0]["system"]
    assert "cachePoint" in system[1] and "14.11.2026" in system[2]["text"]
    assert bedrock.requests[0]["modelId"] == "eu.anthropic.test"
    assert bedrock.requests[0]["toolConfig"]["tools"][0]["toolSpec"]["name"] == "run_query"


def test_conversation_is_kept_in_the_store_per_user():
    the_store = make_store()
    agent, bedrock, _, _ = make_agent([text_answer(["Първи."]), text_answer(["Втори."])], the_store=the_store)
    chat(agent, "Въпрос 1")
    chat(agent, "Въпрос 2")
    sent = bedrock.requests[1]["messages"]
    assert [m["content"][0]["text"] for m in sent] == ["Въпрос 1", "Първи.", "Въпрос 2"]

    # A new container (the runtime ended the old one) reopens it from the store.
    later, bedrock_later, _, _ = make_agent([text_answer(["Трети."]), text_answer(["Друг."])], the_store=the_store)
    chat(later, "Въпрос 3")
    assert [m["content"][0]["text"] for m in bedrock_later.requests[0]["messages"]] == [
        "Въпрос 1", "Първи.", "Въпрос 2", "Втори.", "Въпрос 3"]
    # The same conversation id from another user starts empty.
    chat(later, "Чужд въпрос", email="other@winelake.example")
    assert [m["content"][0]["text"] for m in bedrock_later.requests[1]["messages"]] == ["Чужд въпрос"]
    (listed,) = the_store.list(EMAIL)["conversations"]
    assert listed["id"] == CONVERSATION and listed["title"] == "Въпрос 1" and listed["has_report"] is False


def test_report_is_saved_and_the_conversation_keeps_only_its_id():
    report_args = {"title": "Редове", "html": "<p>Редовете са {{num:42}}.</p>"}
    the_store = make_store()
    agent, bedrock, _, _ = make_agent([
        tool_call("make_report", report_args),
        text_answer(["Справката е готова."]),
    ], the_store=the_store)
    events = chat(agent, "Направи справка")

    [report_event] = [e for e in events if e["type"] == "report"]
    report_id = report_event["report"]["id"]
    assert the_store.open(EMAIL, "report", report_id)["html"] == report_event["report"]["html"]
    saved = the_store.load_messages(EMAIL, CONVERSATION)
    tool_use = saved[1]["content"][0]["toolUse"]
    assert tool_use["input"] == {"title": "Редове", "report_id": report_id}
    assert "<p>" not in json.dumps(saved, ensure_ascii=False)
    assert the_store.list(EMAIL)["conversations"][0]["has_report"] is True
    opened = the_store.open(EMAIL, "conversation", CONVERSATION)
    assert opened["messages"][-1]["reports"] == [{"id": report_id, "title": "Редове"}]


def test_long_conversation_sends_the_model_the_tail_but_keeps_it_all():
    the_store = make_store()
    old = []
    for n in range(40):
        old += [{"role": "user", "content": [{"text": f"въпрос {n}"}]},
                {"role": "assistant", "content": [{"text": f"отговор {n}"}]}]
    the_store.save_conversation(EMAIL, CONVERSATION, old)
    agent, bedrock, _, _ = make_agent([text_answer(["Нов отговор."])], the_store=the_store)
    chat(agent, "Нов въпрос")

    assert len(bedrock.requests[0]["messages"]) <= app.MAX_HISTORY
    assert bedrock.requests[0]["messages"][-1]["content"][0]["text"] == "Нов въпрос"
    assert len(the_store.load_messages(EMAIL, CONVERSATION)) == 82


def test_conversation_id_must_be_sane():
    agent, bedrock, _, _ = make_agent([text_answer(["x"])])
    events = chat(agent, conversation_id="../../other")
    assert events[0] == {"type": "error", "text": app.TEXT_BAD_CONVERSATION}
    assert not bedrock.requests


def test_user_without_access_gets_no_model_call():
    agent, bedrock, sts, _ = make_agent([text_answer(["x"])], access=Access(general=False, personal_data=False))
    events = chat(agent)
    assert events == [{"type": "error", "text": app.TEXT_NO_ACCESS},
                      {"type": "done", "usage": loop.Usage().as_dict()}]
    assert not bedrock.requests and not sts.calls


def test_throttled_model_is_reported_in_bulgarian_and_the_question_can_be_asked_again():
    agent, bedrock, _, _ = make_agent([Throttled()])
    events = chat(agent, "Въпрос")
    assert {"type": "error", "text": loop.TEXT_BUSY} in events and events[-1]["type"] == "done"
    assert agent.store.load_messages(EMAIL, CONVERSATION) == []

    bedrock.script = [text_answer(["Сега да."])]
    assert "Сега да." in [e.get("text") for e in chat(agent, "Въпрос")]


def test_unexpected_error_says_nothing_about_itself():
    def explode(request):
        raise RuntimeError("arn:aws:secret-detail")

    agent, *_ = make_agent([explode])
    events = chat(agent)
    assert events[0] == {"type": "error", "text": app.TEXT_FAILED}
    assert "secret-detail" not in json.dumps(events, ensure_ascii=False)


def test_trim_history_cuts_only_in_front_of_a_typed_message():
    def turn(n):
        return [
            {"role": "user", "content": [{"text": f"въпрос {n}"}]},
            {"role": "assistant", "content": [{"toolUse": {"toolUseId": f"t{n}", "name": "run_query", "input": {}}}]},
            {"role": "user", "content": [{"toolResult": {"toolUseId": f"t{n}", "content": [{"text": "{}"}]}}]},
            {"role": "assistant", "content": [{"text": f"отговор {n}"}]},
        ]

    messages = [m for n in range(5) for m in turn(n)]
    app.trim_history(messages, limit=10)
    assert len(messages) == 8 and messages[0]["content"] == [{"text": "въпрос 3"}]

    short = turn(0)
    app.trim_history(short, limit=10)
    assert len(short) == 4


# --- over HTTP, as the runtime calls it ----------------------------------------

def serve(agent):
    server = ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler(agent))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def request(server, method, path, body=None, headers=None):
    connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
    data = json.dumps(body).encode("utf-8") if body is not None else None
    connection.request(method, path, body=data, headers=headers or {})
    response = connection.getresponse()
    raw = response.read().decode("utf-8")  # http.client undoes the chunking
    connection.close()
    return response, raw


def test_http_contract_of_the_runtime():
    agent, *_ = make_agent([text_answer(["Здравейте", ", Димитър."])])
    server = serve(agent)
    try:
        response, raw = request(server, "GET", "/ping")
        assert response.status == 200 and json.loads(raw)["status"] == "Healthy"

        headers = {"Authorization": token({"email": EMAIL}), app.SESSION_HEADER: "s" * 40,
                   "Content-Type": "application/json"}
        response, raw = request(server, "POST", "/invocations", {"action": "chat", "message": "Здравей"}, headers)
        assert response.status == 200
        assert response.getheader("Content-Type").startswith("text/event-stream")
        events = [json.loads(line[len("data: "):]) for line in raw.split("\n\n") if line]
        assert [e["type"] for e in events] == ["text", "text", "done"]
        assert "".join(e["text"] for e in events[:2]) == "Здравейте, Димитър."

        # No token, no answer (the runtime refuses first; this is the second lock).
        # A refusal is a 200 with {error, code}: AgentCore would replace the body of a 401.
        response, raw = request(server, "POST", "/invocations", {"message": "x"}, {"Content-Type": "application/json"})
        assert response.status == 200 and json.loads(raw) == {"error": app.TEXT_NO_ACCESS, "code": 401}

        response, raw = request(server, "POST", "/invocations", {"action": "rename"}, headers)
        assert response.status == 200 and json.loads(raw) == {"error": app.TEXT_NOT_YET, "code": 400}

        response, raw = request(server, "POST", "/invocations", {"action": "chat", "message": "  "}, headers)
        assert response.status == 200 and json.loads(raw) == {"error": app.TEXT_EMPTY, "code": 400}
        assert response.getheader("Content-Type").startswith("application/json")

        response, raw = request(server, "GET", "/other")
        assert response.status == 404
    finally:
        server.shutdown()


# --- the store's actions --------------------------------------------------------

def test_list_open_delete_over_http():
    the_store = make_store()
    agent, *_ = make_agent([text_answer(["Отговор."])], the_store=the_store)
    report = the_store.save_report(EMAIL, CONVERSATION, {"title": "Справка", "html": "<p>1</p>"})
    server = serve(agent)
    headers = {"Authorization": token({"email": EMAIL}), app.SESSION_HEADER: "s" * 40,
               "Content-Type": "application/json"}
    try:
        # The page sends its own conversation id; the session header is only the runtime's.
        response, raw = request(server, "POST", "/invocations",
                                {"action": "chat", "conversation_id": CONVERSATION, "message": "Въпрос"}, headers)
        assert response.status == 200

        response, raw = request(server, "POST", "/invocations", {"action": "list"}, headers)
        listed = json.loads(raw)
        assert response.status == 200
        assert [c["id"] for c in listed["conversations"]] == [CONVERSATION]
        assert [r["id"] for r in listed["reports"]] == [report["id"]]

        response, raw = request(server, "POST", "/invocations",
                                {"action": "open", "kind": "conversation", "id": CONVERSATION}, headers)
        assert response.status == 200
        assert json.loads(raw)["messages"] == [{"role": "user", "text": "Въпрос"},
                                               {"role": "assistant", "text": "Отговор."}]

        response, raw = request(server, "POST", "/invocations",
                                {"action": "open", "kind": "report", "id": report["id"]}, headers)
        assert response.status == 200 and json.loads(raw)["html"] == "<p>1</p>"

        # Someone else's token gets nothing, and cannot delete it.
        other = {**headers, "Authorization": token({"email": "other@winelake.example"})}
        response, raw = request(server, "POST", "/invocations",
                                {"action": "open", "kind": "report", "id": report["id"]}, other)
        assert response.status == 200 and json.loads(raw) == {"error": app.TEXT_NOT_FOUND, "code": 404}
        response, raw = request(server, "POST", "/invocations",
                                {"action": "delete", "kind": "report", "id": report["id"]}, other)
        assert json.loads(raw)["code"] == 404

        response, raw = request(server, "POST", "/invocations",
                                {"action": "delete", "kind": "report", "id": report["id"]}, headers)
        assert response.status == 200 and json.loads(raw) == {"deleted": True}
        response, raw = request(server, "POST", "/invocations",
                                {"action": "open", "kind": "report", "id": report["id"]}, headers)
        assert json.loads(raw)["code"] == 404
    finally:
        server.shutdown()


def test_list_refused_without_access_but_delete_allowed():
    the_store = make_store()
    agent, *_ = make_agent([], access=Access(general=False, personal_data=False), the_store=the_store)
    report = the_store.save_report(EMAIL, CONVERSATION, {"title": "Справка", "html": "<p>1</p>"})
    assert agent.action(EMAIL, {"action": "list"}) == (403, {"error": app.TEXT_NO_ACCESS})
    assert agent.action(EMAIL, {"action": "open", "kind": "report", "id": report["id"]})[0] == 403
    # Taken out of the group, a person can still remove what they left behind.
    assert agent.action(EMAIL, {"action": "delete", "kind": "report", "id": report["id"]}) == (200, {"deleted": True})


def test_export_logged_never_refused(capsys):
    agent, *_ = make_agent([], access=Access(general=False, personal_data=False))
    for body in ({"action": "export", "id": "f" * 32, "format": "csv"},
                 {"action": "export", "id": "../x", "format": "pdf"},
                 {"action": "export"}):
        assert agent.action(EMAIL, body) == (200, {"ok": True})
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    exports = [line for line in lines if line["event"] == "export"]
    assert len(exports) == 3
    assert exports[0] == {"event": "export", "user": EMAIL, "report": "f" * 32, "format": "csv"}

    # Even when the log line itself fails, the page hears yes.
    def broken(**fields):
        raise RuntimeError("log down")

    agent.store.log = broken
    assert agent.action(EMAIL, {"action": "export", "id": "f" * 32, "format": "csv"}) == (200, {"ok": True})
