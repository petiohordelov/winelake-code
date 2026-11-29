import datetime as dt
import json
from decimal import Decimal

import pytest

import tools
from athena import QueryFailed, QueryResult
from format_bg import NBSP
from groups import Access
from roles import GENERAL, PERSONAL_DATA, NotAllowed, assume_user_role

EMAIL = "dimitar@winelake.example"
ROLES = {
    GENERAL: "arn:aws:iam::111111111111:role/datalake/reports-general-dev",
    PERSONAL_DATA: "arn:aws:iam::111111111111:role/datalake/reports-pii-dev",
}
WORKGROUPS = {GENERAL: "reports", PERSONAL_DATA: "reports-pii"}


class FakeSts:
    def __init__(self):
        self.calls = []

    def assume_role(self, **kwargs):
        self.calls.append(kwargs)
        return {"Credentials": {"AccessKeyId": "A", "SecretAccessKey": "S", "SessionToken": kwargs["RoleArn"]}}


def make(access=Access(general=True, personal_data=False), result=None, confirmed=False, save_report=None,
         record_request=None):
    """A Tools wired like app.py wires it, with a fake STS and a fake Athena."""
    events, queries, logs = [], [], []
    sts = FakeSts()
    session = tools.Session(email=EMAIL, access=access, emit=events.append,
                            personal_data_confirmed=confirmed, data_as_of="2026-11-14",
                            conversation_id="c" * 40)

    def session_for(level):
        return assume_user_role(access, level, EMAIL, sts=sts, role_arns=ROLES,
                                session_factory=lambda **creds: creds)

    def run_query(aws, sql, workgroup, max_rows=200):
        queries.append({"role": aws["aws_session_token"], "sql": sql, "workgroup": workgroup, "max_rows": max_rows})
        if isinstance(result, Exception):
            raise result
        return result or QueryResult(["n"], [[1]], False, 1000)

    toolbox = tools.Tools(session, session_for=session_for, run_query=run_query, workgroups=WORKGROUPS,
                          log=lambda **fields: logs.append(fields), save_report=save_report,
                          record_request=record_request,
                          now=lambda: dt.datetime(2026, 11, 15, 9, 30, tzinfo=dt.timezone.utc))
    return toolbox, session, events, queries, sts, logs


def test_queries_use_user_role():
    toolbox, session, _, queries, sts, _ = make()
    result = toolbox.execute("run_query", {"sql": "SELECT count(*) AS n FROM marts.sales_lines"})

    assert not result.error
    # The agent's own credentials never reach Athena: the query ran with what
    # STS gave for the user's general role, with the e-mail as source identity
    # (that is what CloudTrail shows on the query).
    assert sts.calls == [{
        "RoleArn": ROLES[GENERAL], "RoleSessionName": EMAIL, "SourceIdentity": EMAIL, "DurationSeconds": 900,
    }]
    assert queries == [{
        "role": ROLES[GENERAL], "sql": "SELECT count(*) AS n FROM marts.sales_lines",
        "workgroup": "reports", "max_rows": 200,
    }]
    assert session.stats == {"queries": 1, "bytes_scanned": 1000}


def test_general_session_cannot_query_personal_data():
    toolbox, _, _, queries, sts, _ = make(access=Access(general=True, personal_data=True))
    # Even a member of the personal-data group stays general until the
    # confirmation: the guard refuses before anything is asked of AWS.
    result = toolbox.execute("run_query", {"sql": "SELECT contractor_name FROM curated_pii.contractors"})
    assert result.error and "curated_pii" in result.text
    assert not queries and not sts.calls


def test_the_models_queries_stay_general_after_confirmation():
    # The model works with codes only: confirming opens find_person and the
    # names on the page, not the personal data to what the model writes.
    toolbox, _, _, queries, sts, _ = make(access=Access(general=True, personal_data=True), confirmed=True)
    result = toolbox.execute("run_query", {"sql": "SELECT contractor_name FROM curated_pii.contractors"})
    assert result.error and "curated_pii" in result.text
    assert not queries and not sts.calls

    assert not toolbox.execute("run_query", {"sql": "SELECT count(*) AS n FROM marts.sales_lines"}).error
    assert sts.calls[0]["RoleArn"] == ROLES[GENERAL]
    assert queries[0]["role"] == ROLES[GENERAL] and queries[0]["workgroup"] == "reports"


def test_confirmed_flag_without_membership_opens_nothing():
    toolbox, session, _, queries, sts, _ = make(access=Access(general=True, personal_data=False), confirmed=True)
    result = toolbox.execute("find_person", {"text": "Иван Петров"})
    assert result.error and "няма право" in result.text
    assert not queries and not sts.calls
    assert not session.may_see_names


def test_name_codes_are_whole_numbers_only():
    assert tools.name_codes(["12", 7, " 7 ", -1]) == [-1, 7, 12]
    for bad in (None, "12", [], [None], [1.0], [True], ["1,2"], ["1 OR 1=1"], ["١٢"], list(range(tools.MAX_NAMES + 1))):
        with pytest.raises(ValueError):
            tools.name_codes(bad)


def test_person_names_reads_them_as_the_personal_data_role():
    people = QueryResult(["contractor_id", "contractor_name"], [[7, " Иван Примеров "], [12, None], [13, " "]], False, 5)
    toolbox, _, _, queries, sts, _ = make(access=Access(general=True, personal_data=True), result=people)
    names = tools.person_names([7, 12, 13], aws={"aws_session_token": ROLES[PERSONAL_DATA]},
                               run_query=toolbox._run_query, workgroup="reports-pii")
    assert names == {"7": "Иван Примеров"}  # no name, no entry: the page shows the code
    assert queries == [{
        "role": ROLES[PERSONAL_DATA], "workgroup": "reports-pii", "max_rows": 3,
        "sql": "SELECT contractor_id, contractor_name FROM curated_pii.contractors "
               "WHERE is_current AND contractor_id IN (7, 12, 13)",
    }]


@pytest.mark.parametrize("sql", [
    "DROP TABLE curated.invoices",
    "SELECT 1 FROM marts.sales_lines; SELECT 2 FROM marts.sales_lines",
    "SELECT * FROM raw.obj100",
    "",
])
def test_bad_sql_goes_back_with_a_reason(sql):
    toolbox, _, _, queries, _, _ = make()
    result = toolbox.execute("run_query", {"sql": sql})
    assert result.error and result.text
    assert not queries


def test_athena_error_goes_back_to_the_model():
    toolbox, *_ = make(result=QueryFailed("line 1:8: Column 'x' cannot be resolved"))
    result = toolbox.execute("run_query", {"sql": "SELECT x FROM marts.sales_lines"})
    assert result.error and "Column 'x' cannot be resolved" in result.text


def test_query_result_as_the_model_reads_it():
    rows = [[dt.date(2026, 10, 1).isoformat(), Decimal("1234567.8900"), None, "ЛИДЛ"]]
    toolbox, *_ = make(result=QueryResult(["mesets", "prihod", "x", "klient"], rows, False, 5))
    answer = json.loads(toolbox.execute("run_query", {"sql": "SELECT 1 FROM marts.sales_lines"}).text)
    # Decimals as text: no digit lost, ready for {{eur:...}}.
    assert answer == {
        "columns": ["mesets", "prihod", "x", "klient"],
        "rows": [["2026-10-01", "1234567.8900", None, "ЛИДЛ"]],
        "row_count": 1, "truncated": False,
        # With every result: the figures of the answer are the figures of these rows.
        "rule": tools.RULE_NUMBERS,
    }


def test_truncated_result_says_so():
    toolbox, *_ = make(result=QueryResult(["n"], [[i] for i in range(200)], True, 5))
    answer = json.loads(toolbox.execute("run_query", {"sql": "SELECT n FROM marts.sales_lines"}).text)
    assert answer["truncated"] and "първите 200 реда" in answer["note"]

    # A result too wide for the model is cut further, and says so too.
    wide = [["x" * 1000] for _ in range(200)]
    toolbox, *_ = make(result=QueryResult(["t"], wide, False, 5))
    answer = json.loads(toolbox.execute("run_query", {"sql": "SELECT t FROM marts.sales_lines"}).text)
    assert answer["truncated"] and answer["row_count"] < 200
    assert len(json.dumps(answer["rows"])) <= tools.MAX_RESULT_CHARS


def test_unknown_tool():
    toolbox, *_ = make()
    assert toolbox.execute("send_email", {}).error


# --- personal data -----------------------------------------------------------

def test_request_personal_data_refused_outside_the_group():
    toolbox, _, events, _, _, _ = make()
    result = toolbox.execute("request_personal_data", {"reason": "списък на лозарите за октомври"})
    assert result.error and "няма право" in result.text
    assert not events  # nothing is shown to the user


def test_request_personal_data_asks_the_user_with_the_reason():
    recorded = []
    toolbox, session, events, _, _, logs = make(access=Access(general=True, personal_data=True),
                                                record_request=recorded.append)
    reason = "списък на лозарите с предадено грозде за октомври 2026 г."
    result = toolbox.execute("request_personal_data", {"reason": reason})

    assert not result.error
    assert events == [{"type": "personal_data_request", "reason": reason}]
    assert recorded == [reason]  # kept, so that a confirmation has something to answer
    assert {"event": "personal_data_requested", "user": EMAIL, "conversation": "c" * 40, "reason": reason} in logs
    # Asking is not getting: nothing is open until the user confirms.
    assert not session.may_see_names

    assert toolbox.execute("request_personal_data", {"reason": "имена"}).error  # not a reason


def test_find_person_needs_confirmed_access():
    toolbox, _, _, queries, _, _ = make(access=Access(general=True, personal_data=True))
    result = toolbox.execute("find_person", {"text": "Иван Петров"})
    assert result.error and "request_personal_data" in result.text
    assert not queries


def test_find_person_returns_codes_never_names():
    found = QueryResult(["contractor_id", "contractor_type", "city"], [[1234, 3, "с. Тополчане"]], False, 5)
    toolbox, _, _, queries, _, _ = make(access=Access(general=True, personal_data=True), confirmed=True, result=found)
    result = toolbox.execute("find_person", {"text": "Иван Петров"})

    assert json.loads(result.text) == {"contractors": [{"contractor_id": 1234, "contractor_type": 3, "city": "с. Тополчане"}]}
    assert queries[0]["role"] == ROLES[PERSONAL_DATA] and queries[0]["workgroup"] == "reports-pii"
    # The name column is searched, never selected.
    select_list = queries[0]["sql"].split("FROM")[0]
    assert "contractor_name" not in select_list
    assert "like '%иван петров%'" in queries[0]["sql"].lower()


def test_find_person_text_cannot_break_out_of_the_string():
    nobody = QueryResult(["contractor_id", "contractor_type", "city"], [], False, 5)
    toolbox, _, _, queries, _, _ = make(access=Access(general=True, personal_data=True), confirmed=True, result=nobody)
    result = toolbox.execute("find_person", {"text": "x' OR 1=1 --%_"})
    assert not result.error and "Няма контрагент" in result.text  # still one valid SELECT for the guard
    assert "'%x'' or 1=1 --\\%\\_%'" in queries[0]["sql"].lower()
    assert toolbox.execute("find_person", {"text": "ив"}).error


# --- make_report ---------------------------------------------------------------

REPORT = {
    "title": "Приход по месеци, {{month:2026-09}} – {{month:2026-10}}",
    "html": (
        "<p>Приходът за октомври е <strong>{{eur0:1234567.891}}</strong>.</p>"
        "<h3>Приход по месеци</h3><div data-chart=\"po-mesetsi\"></div>"
        "<table><thead><tr><th>Месец</th><th class=\"num\">Приход без ДДС, €</th></tr></thead>"
        "<tbody><tr><td>{{month:2026-10}}</td><td class=\"num\">{{eur:1234567.891}}</td></tr></tbody></table>"
        "<p class=\"note\">По фактури, без ДДС.</p>"
    ),
    "charts": [{"id": "po-mesetsi", "spec": {
        "mark": "bar",
        "data": {"values": [{"Месец": "2026-10-01", "Приход, €": 1234567.89}]},
        "encoding": {"x": {"field": "Месец", "type": "temporal"}, "y": {"field": "Приход, €", "type": "quantitative"}},
    }}],
    "data": [{"name": "Приход по месеци", "columns": ["Месец", "Приход без ДДС, €"], "rows": [["2026-10-01", 1234567.89]]}],
}


def test_make_report_formats_the_numbers_and_shows_it():
    toolbox, _, events, _, _, _ = make()
    result = toolbox.execute("make_report", REPORT)

    assert not result.error
    [event] = events
    report = event["report"]
    assert event["type"] == "report"
    assert report["title"].replace(NBSP, " ") == "Приход по месеци, септември 2026 г. – октомври 2026 г."
    html = report["html"].replace(NBSP, " ")
    assert "<strong>1 234 568 €</strong>" in html
    assert "<td class=\"num\">1 234 567,89 €</td>" in html
    assert "{{" not in report["html"]
    # Charts and the data for the CSV go through as they are.
    assert report["charts"] == REPORT["charts"] and report["data"] == REPORT["data"]
    # The header of the page comes from here, not from the model.
    assert report["data_as_of"] == "2026-11-14"
    assert report["created_by"] == EMAIL
    assert report["created_at"] == "2026-11-15T09:30:00+00:00"
    assert report["personal_data"] is False


def test_make_report_saves_it_and_tells_the_model_until_when():
    saved = []

    def save_report(report):
        saved.append(report)
        return {"id": "a" * 32, "expires_on": "2027-11-15", "expiring_soon": False}

    toolbox, session, events, _, _, _ = make(save_report=save_report)
    result = toolbox.execute("make_report", REPORT)

    assert not result.error
    [report] = saved
    assert events[0]["report"]["id"] == "a" * 32
    assert events[0]["report"]["expires_on"] == "2027-11-15"
    assert "{{" not in report["html"]  # saved as shown
    assert "15.11.2027" in result.text and "Моите справки" in result.text
    # The conversation keeps only the id of the report, found by the html the model sent.
    assert session.saved_reports == {tools.report_fingerprint(REPORT["html"]): "a" * 32}


def test_make_report_still_shown_when_saving_fails():
    def save_report(report):
        raise RuntimeError("S3 down")

    toolbox, session, events, _, _, logs = make(save_report=save_report)
    result = toolbox.execute("make_report", REPORT)

    assert not result.error
    assert events[0]["type"] == "report" and "id" not in events[0]["report"]
    assert "не успях да я запазя" in result.text
    assert session.saved_reports == {}
    assert {"event": "report_not_saved", "user": EMAIL, "error": "RuntimeError"} in logs


@pytest.mark.parametrize("change, expected", [
    ({"html": "<p>x</p><script>fetch('/')</script>"}, "<script>"),
    ({"html": "<p onclick=\"x()\">x</p>"}, "събитие"),
    ({"html": "<img src=\"data:image/png;base64,AAAA\">"}, "<img>"),
    ({"html": "<p>виж https://example.com</p>"}, "адрес"),
    ({"html": "<p style=\"color:red\">x</p>"}, "style"),
    ({"html": "<p>{{eur:много}}</p>"}, "{{eur:много}}"),
    ({"html": "<p>без място за графиката</p>"}, "po-mesetsi"),
    ({"html": REPORT["html"] + "<div data-chart=\"druga\"></div>"}, "druga"),
    ({"charts": [{"id": "po-mesetsi", "spec": {"data": {"url": "data.csv"}}}]}, "url"),
    ({"data": [{"name": "t", "columns": ["a", "b"], "rows": [[1]]}]}, "различен брой"),
    ({"title": " "}, "заглавие"),
])
def test_make_report_refuses_with_a_reason(change, expected):
    toolbox, _, events, _, _, _ = make()
    result = toolbox.execute("make_report", {**REPORT, **change})
    assert result.error and expected in result.text
    assert not events  # nothing half-made reaches the user


def test_tool_specs_are_valid_for_converse():
    config = tools.tool_config()
    assert config["tools"][-1] == {"cachePoint": {"type": "default"}}
    specs = [t["toolSpec"] for t in config["tools"] if "toolSpec" in t]
    assert [s["name"] for s in specs] == ["run_query", "find_person", "request_personal_data", "make_report"]
    for spec in specs:
        schema = spec["inputSchema"]["json"]
        assert schema["type"] == "object" and set(schema["required"]) <= set(schema["properties"])
        assert spec["description"]
    assert "cachePoint" not in json.dumps(tools.tool_config(cache=False))


def test_report_author_is_the_name_when_known():
    toolbox, _, events, _, _, _ = make(access=Access(general=True, personal_data=False, name="Иван Иванов"))
    toolbox.execute("make_report", REPORT)
    assert events[0]["report"]["created_by"] == "Иван Иванов"
