"""Personal data, end to end with fakes (docs/project plan, Task 7).

The rule under test: the model works with codes only. The personal-data
role is used by two fixed queries of ours and by nothing the model writes:
find_person (a typed name -> codes) and the `names` action (codes -> names,
answered to the page, never to the model). Both need the user to be in the
personal-data group *and* to have confirmed the agent's request in this
conversation.

The people below are invented.
"""

import json

import app
import usage
import store
import tools
from athena import QueryFailed, QueryResult
from groups import Access
from test_loop import FakeBedrock, text_answer, tool_call
from test_store import FakeDynamo, FakeS3

EMAIL = "dimitar@winelake.example"
CONVERSATION = "c" * 40
OTHER_CONVERSATION = "d" * 40
GENERAL_ROLE = "arn:aws:iam::111111111111:role/datalake/reports-general-dev"
PII_ROLE = "arn:aws:iam::111111111111:role/datalake/reports-pii-dev"
CONFIG = {
    "region": "eu-central-1",
    "model_id": "eu.anthropic.test",
    "general_role_arn": GENERAL_ROLE,
    "pii_role_arn": PII_ROLE,
    "general_workgroup": "reports",
    "pii_workgroup": "reports-pii",
    "freshness_table": "sales_lines",
    "prompt_cache": True,
}
MEMBER = Access(general=True, personal_data=True)
ANALYST = Access(general=True, personal_data=False)

PEOPLE = {7001: "Стоянка Примерова Тестова", 7002: "Измислен Образцов Пробен"}
REASON = "списък на лозарите с предадено грозде за октомври 2026 г."


class FakeGroups:
    def __init__(self, access):
        self.access = access

    def user_access(self, email):
        return self.access


class FakeSts:
    def __init__(self):
        self.calls = []

    def assume_role(self, **kwargs):
        self.calls.append(kwargs)
        return {"Credentials": {"AccessKeyId": "A", "SecretAccessKey": "S", "SessionToken": kwargs["RoleArn"]}}

    def roles(self):
        return [call["RoleArn"] for call in self.calls]


class FakeAws:
    """What assume_user_role returns; remembers which role it stands for."""

    def __init__(self, **credentials):
        self.role = credentials["aws_session_token"]

    def client(self, name):
        assert name == "glue"
        return self

    def get_table(self, DatabaseName, Name):
        return {"Table": {"Parameters": {"merged_night": "2026-11-14"}}}


class Lake:
    """A fake Athena that behaves like the two roles: the general one is
    refused personal data by IAM, the personal-data one gets the names."""

    def __init__(self):
        self.queries = []

    def run_query(self, aws, sql, workgroup, max_rows=200):
        self.queries.append({"role": aws.role, "sql": sql, "workgroup": workgroup})
        if "curated_pii" in sql and aws.role != PII_ROLE:
            raise QueryFailed("Insufficient permissions to execute the query.")
        select_list = sql.split("FROM")[0]
        if "contractor_name" in select_list:
            return QueryResult(["contractor_id", "contractor_name"],
                               [[code, name] for code, name in PEOPLE.items() if str(code) in sql], False, 100)
        if "curated_pii" in sql:
            return QueryResult(["contractor_id", "contractor_type", "city"], [[7001, 3, "с. Тополчане"]], False, 100)
        return QueryResult(["contractor_id", "litres"], [[7001, 1250], [7002, 980]], False, 100)


def make(script, access=MEMBER):
    s3 = FakeS3()
    the_store = store.Store(s3=s3, dynamodb=FakeDynamo(), bucket="winelake-dev-reports",
                            table="winelake-dev-reports", log=app.log)
    bedrock, sts, lake = FakeBedrock(script), FakeSts(), Lake()
    agent = app.Agent(config=CONFIG, bedrock=bedrock, sts=sts, group_lookup=FakeGroups(access), store=the_store,
                      session_factory=FakeAws, run_query=lake.run_query, sleep=lambda seconds: None)
    return agent, bedrock, sts, lake, s3


def chat(agent, message, conversation_id=CONVERSATION):
    events = []
    agent.chat(email=EMAIL, conversation_id=conversation_id, message=message, emit=events.append)
    return events


def tool_results(bedrock):
    """Every tool result the model was sent, as (text, status)."""
    found = []
    for message in bedrock.requests[-1]["messages"]:
        for block in message["content"]:
            if "toolResult" in block:
                found.append((block["toolResult"]["content"][0]["text"], block["toolResult"]["status"]))
    return found


def ask_for_names():
    return [tool_call("request_personal_data", {"reason": REASON}), text_answer(["Моля, потвърдете достъпа."])]


def confirm(agent, conversation_id=CONVERSATION, **extra):
    return agent.action(EMAIL, {"action": "confirm_personal_data", "conversation_id": conversation_id, **extra})


def names(agent, codes, **where):
    where = where or {"conversation_id": CONVERSATION}
    return agent.action(EMAIL, {"action": "names", "codes": codes, **where})


# --- the four checks of Task 7 ---------------------------------------------------

def test_step_up_refused_outside_group():
    agent, bedrock, sts, lake, _ = make(
        ask_for_names() + [tool_call("find_person", {"text": "Примерова"}), text_answer(["Работя с кодове."])],
        access=ANALYST)

    events = chat(agent, "Кои производители са предали най-много грозде?")
    # The lookup refuses: nothing is shown to the user, nothing waits to be confirmed.
    assert "personal_data_request" not in [e["type"] for e in events]
    text, status = tool_results(bedrock)[0]
    assert status == "error" and "няма право" in text
    assert confirm(agent) == (403, {"error": app.TEXT_NO_PERSONAL_DATA})
    assert names(agent, [7001]) == (403, {"error": app.TEXT_NO_PERSONAL_DATA})

    # Even with a confirmation in the store (taken out of the group after
    # confirming, or a row that should not be there), the group decides.
    agent.store.request_personal_data(EMAIL, CONVERSATION, REASON)
    agent.store.confirm_personal_data(EMAIL, CONVERSATION)
    chat(agent, "Намерете Примерова.")
    assert tool_results(bedrock)[-1][1] == "error"
    assert names(agent, [7001])[0] == 403

    # The personal-data role was never asked for, so IAM never had to refuse;
    # and what the general role is refused by IAM, the model's own query is too.
    assert PII_ROLE not in sts.roles()
    assert not [q for q in lake.queries if "curated_pii" in q["sql"]]


def test_step_up_needs_user_confirmation():
    agent, bedrock, sts, lake, _ = make(
        [tool_call("find_person", {"text": "Примерова"}), text_answer(["Трябва потвърждение."])]
        + ask_for_names()
        + [tool_call("find_person", {"text": "Примерова"}), text_answer(["Намерих [[контрагент:7001]]."])])

    # Nothing asked by the agent: nothing to confirm, whatever the page sends.
    assert confirm(agent) == (409, {"error": app.TEXT_NOTHING_TO_CONFIRM})

    # A member of the group, not confirmed: no search by name, no names.
    chat(agent, "Намерете Примерова.")
    text, status = tool_results(bedrock)[-1]
    assert status == "error" and "request_personal_data" in text
    assert names(agent, [7001]) == (403, {"error": app.TEXT_NOT_CONFIRMED})

    # The agent asks; asking is not getting.
    events = chat(agent, "Трябват ми имената.")
    assert {"type": "personal_data_request", "reason": REASON} in events
    assert names(agent, [7001])[0] == 403
    assert PII_ROLE not in sts.roles()

    # The user confirms: from now on, in this conversation only.
    assert confirm(agent) == (200, {"confirmed": True})
    chat(agent, "Намерете Примерова.")
    text, status = tool_results(bedrock)[-1]
    assert status == "success" and json.loads(text)["contractors"][0]["contractor_id"] == 7001
    assert names(agent, [7001]) == (200, {"names": {"7001": PEOPLE[7001]}})
    assert names(agent, [7001], conversation_id=OTHER_CONVERSATION)[0] == 403

    # Both ran as the user's personal-data role, in its own workgroup.
    personal = [q for q in lake.queries if "curated_pii" in q["sql"]]
    assert len(personal) == 2
    assert {(q["role"], q["workgroup"]) for q in personal} == {(PII_ROLE, "reports-pii")}
    pii_calls = [call for call in sts.calls if call["RoleArn"] == PII_ROLE]
    assert pii_calls and all(call["SourceIdentity"] == EMAIL for call in pii_calls)


def test_reason_logged_with_user(capsys):
    agent, *_ = make(ask_for_names())
    chat(agent, "Трябват ми имената.")
    # The page cannot put its own words in the record: the reason kept is the
    # one the agent showed the user.
    assert confirm(agent, reason="нещо друго")[0] == 200
    names(agent, [7001, 7002])

    out = capsys.readouterr().out
    lines = [json.loads(line) for line in out.splitlines()]
    asked = next(line for line in lines if line["event"] == "personal_data_requested")
    assert asked == {"event": "personal_data_requested", "user": EMAIL, "conversation": CONVERSATION, "reason": REASON}
    confirmed = next(line for line in lines if line["event"] == "personal_data_confirmed")
    assert confirmed == {"event": "personal_data_confirmed", "user": EMAIL, "conversation": CONVERSATION,
                         "reason": REASON}
    shown = next(line for line in lines if line["event"] == "names")
    assert shown["user"] == EMAIL and shown["asked"] == 2 and shown["found"] == 2
    assert shown["conversation"] == CONVERSATION
    # Who saw names, how many and why: never whose.
    for name in PEOPLE.values():
        assert name not in out and name.split()[0] not in out


def test_model_request_contains_no_names(capsys):
    report = {
        "title": "Изкупено грозде по производители, {{month:2026-10}}",
        "html": "<table><tbody><tr><td>[[контрагент:7001]]</td><td class=\"num\">{{num0:1250}}</td></tr></tbody></table>",
        "data": [{"name": "Грозде", "columns": ["Производител", "Килограми"], "rows": [["[[контрагент:7001]]", 1250]]}],
    }
    agent, bedrock, _, lake, s3 = make(
        ask_for_names() + [
            tool_call("find_person", {"text": "Примерова"}),
            # The model tries to read the names itself: refused before Athena.
            tool_call("run_query", {"sql": "SELECT contractor_id, contractor_name FROM curated_pii.contractors"}),
            tool_call("run_query", {"sql": "SELECT contractor_id, sum(litres) AS litres FROM marts.deliveries GROUP BY 1"}),
            tool_call("make_report", report),
            text_answer(["Най-много е предала [[контрагент:7001]]."]),
        ])
    chat(agent, "Трябват ми имената.")
    confirm(agent)
    events = chat(agent, "Колко грозде е предала Примерова? Направете справка.")

    # The page gets the names, by code, for what it shows.
    assert names(agent, [7001, 7002]) == (200, {"names": {str(code): name for code, name in PEOPLE.items()}})

    # The model's own query on personal data never reached Athena, confirmed or not.
    refused = [text for text, status in tool_results(bedrock) if status == "error"]
    assert len(refused) == 1 and "curated_pii" in refused[0]
    by_model = [q for q in lake.queries if "contractor_name" not in q["sql"].split("FROM")[0] and "LIKE" not in q["sql"]]
    assert by_model and {q["role"] for q in by_model} == {GENERAL_ROLE}

    # Nothing the model was sent, in any call, holds a name from the data ...
    sent = json.dumps(bedrock.requests, ensure_ascii=False)
    assert "[[контрагент:7001]]" in sent and "7001" in sent
    for name in PEOPLE.values():
        for part in (name, *[word for word in name.split() if word != "Примерова"]):
            assert part not in sent
    # ... nor does anything that was streamed, saved or logged.
    kept = b"".join(version["Body"] for version in s3.versions if version["Body"]).decode("utf-8")
    assert "[[контрагент:7001]]" in kept
    everywhere = kept + json.dumps(events, ensure_ascii=False) + capsys.readouterr().out
    for name in PEOPLE.values():
        assert name not in everywhere
    saved = next(e["report"] for e in events if e["type"] == "report")
    assert saved["personal_data"] is True


# --- the names action -------------------------------------------------------------

def test_names_for_a_saved_report_made_with_personal_data():
    agent, _, sts, lake, _ = make([])
    with_names = agent.store.save_report(EMAIL, CONVERSATION, {"title": "С имена", "html": "<p>1</p>", "personal_data": True})
    without = agent.store.save_report(EMAIL, CONVERSATION, {"title": "Без", "html": "<p>1</p>", "personal_data": False})

    # Months later the conversation may be gone; the report says how it was made.
    assert names(agent, [7002], report_id=with_names["id"]) == (200, {"names": {"7002": PEOPLE[7002]}})
    assert names(agent, [7002], report_id=without["id"]) == (403, {"error": app.TEXT_NOT_CONFIRMED})
    assert names(agent, [7002], report_id="f" * 32) == (403, {"error": app.TEXT_NOT_CONFIRMED})
    # Someone else's report is not found, so it opens nothing.
    assert agent.action("other@winelake.example", {"action": "names", "codes": [7002], "report_id": with_names["id"]})[0] == 403
    assert len(lake.queries) == 1


def test_names_takes_only_codes():
    agent, _, _, lake, _ = make([])
    agent.store.request_personal_data(EMAIL, CONVERSATION, REASON)
    agent.store.confirm_personal_data(EMAIL, CONVERSATION)

    for bad in (None, "7001", [], ["7001 OR 1=1"], [7001, "x'; --"], [1.5], [True], list(range(tools.MAX_NAMES + 1))):
        assert names(agent, bad) == (400, {"error": app.TEXT_BAD_CODES}), bad
    assert not lake.queries

    # Numbers, or numbers as text (the page reads them out of markers); asked once each.
    assert names(agent, ["7001", 7001, " 7002 ", -1]) == (200, {"names": {"7001": PEOPLE[7001], "7002": PEOPLE[7002]}})
    sql = lake.queries[0]["sql"]
    assert sql.count("7001") == 1 and "IN (-1, 7001, 7002)" in sql


def test_names_failure_is_quiet_and_in_bulgarian():
    agent, _, _, lake, _ = make([])
    agent.store.request_personal_data(EMAIL, CONVERSATION, REASON)
    agent.store.confirm_personal_data(EMAIL, CONVERSATION)

    def broken(*args, **kwargs):
        raise QueryFailed("TABLE_NOT_FOUND")

    agent.run_query = broken
    assert names(agent, [7001]) == (500, {"error": app.TEXT_NAMES_FAILED})


def test_deleting_the_conversation_takes_the_confirmation_with_it():
    agent, *_ = make(ask_for_names())
    chat(agent, "Трябват ми имената.")
    confirm(agent)
    assert agent.action(EMAIL, {"action": "delete", "kind": "conversation", "id": CONVERSATION}) == (200, {"deleted": True})
    assert names(agent, [7001])[0] == 403
    # Only the month's token count is left: deleting a conversation does not give its tokens back.
    assert [item for _, item in agent.store.db.items] == ["u#" + usage.month_key()]


def test_the_model_is_told_once_it_is_confirmed():
    agent, bedrock, *_ = make(ask_for_names() + [text_answer(["Добре."])])
    chat(agent, "Трябват ми имената.")
    assert "потвърдил" not in bedrock.requests[-1]["system"][-1]["text"]
    confirm(agent)
    chat(agent, "Разрешавам.")
    assert "вече е потвърдил" in bedrock.requests[-1]["system"][-1]["text"]
