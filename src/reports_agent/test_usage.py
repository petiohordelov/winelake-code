"""The per-user count of model tokens and the monthly cap (#127)."""

import datetime as dt

import pytest

import app
import usage
from test_app import CONFIG, CONVERSATION, EMAIL, chat, make_agent, make_store
from test_loop import text_answer, tool_call

PRICES = {"input": 5.5, "output": 27.5, "cache_read": 0.55, "cache_write": 6.875}
# One answer of the fake model: a million of each kind, so the sums are easy to read.
BIG = {"inputTokens": 1_000_000, "outputTokens": 1_000_000,
       "cacheReadInputTokens": 1_000_000, "cacheWriteInputTokens": 1_000_000}
ONE_ANSWER_USD = 5.5 + 27.5 + 0.55 + 6.875  # 40.425


def capped_agent(script, limit=100.0, when=dt.datetime(2026, 11, 18, 10, 0, tzinfo=dt.timezone.utc), **kwargs):
    agent, bedrock, sts, queries = make_agent(script, **kwargs)
    agent.config = {**CONFIG, "user_monthly_limit_usd": limit, "model_prices": PRICES}
    clock = {"now": when}
    agent.now = lambda: clock["now"]
    return agent, bedrock, clock


def errors(events):
    return [event["text"] for event in events if event["type"] == "error"]


def test_cost_is_priced_per_kind_of_token():
    counts = {"input_tokens": 2_000_000, "output_tokens": 100_000, "cache_read_tokens": 10_000_000,
              "cache_write_tokens": 400_000, "model_calls": 7}
    # 2 x 5.5 + 0.1 x 27.5 + 10 x 0.55 + 0.4 x 6.875; the number of calls costs nothing
    assert usage.cost_usd(counts, PRICES) == pytest.approx(11 + 2.75 + 5.5 + 2.75)
    assert usage.cost_usd({}, PRICES) == 0 and usage.cost_usd(counts, {}) == 0

    assert usage.state(counts, PRICES, 44) == {"spent_usd": 22.0, "limit_usd": 44, "percent": 50, "over": False}
    # Rounded up: a little used is 1 %, not 0 %, and nothing used is 0 %.
    assert usage.state({"output_tokens": 10_000}, PRICES, 40)["percent"] == 1   # 0.275 of 40 dollars
    assert usage.state({}, PRICES, 40)["percent"] == 0
    assert usage.state(counts, PRICES, 43)["percent"] == 52                       # 51.2 %
    assert usage.state(counts, PRICES, 22)["over"] is True and usage.state(counts, PRICES, 22)["percent"] == 100
    # No limit: nothing is ever over, and the page gets no percentage to show.
    assert usage.state(counts, PRICES, 0) == {"spent_usd": 22.0, "limit_usd": None, "percent": None, "over": False}


def test_the_month_is_the_users_month_not_utcs():
    # 22:30 UTC on 30 November is already 1 December in Sofia.
    assert usage.month_key(dt.datetime(2026, 11, 30, 22, 30, tzinfo=dt.timezone.utc)) == "2026-12"
    assert usage.month_key(dt.datetime(2026, 11, 30, 21, 30, tzinfo=dt.timezone.utc)) == "2026-11"


def test_every_answer_is_counted_for_its_user_and_month():
    agent, bedrock, clock = capped_agent([
        tool_call("run_query", {"sql": "SELECT count(*) AS n FROM marts.sales_lines"},
                  usage={"inputTokens": 100, "outputTokens": 20, "cacheWriteInputTokens": 9000}),
        text_answer(["42 реда."], usage={"inputTokens": 30, "outputTokens": 10, "cacheReadInputTokens": 9000}),
    ])
    assert not errors(chat(agent))
    # Both model calls of the one question, added up.
    assert agent.store.usage(EMAIL, "2026-11") == {
        "model_calls": 2, "input_tokens": 130, "output_tokens": 30, "cache_read_tokens": 9000, "cache_write_tokens": 9000}
    chat(agent, conversation_id="d" * 40)
    assert agent.store.usage(EMAIL, "2026-11")["model_calls"] == 3  # the script's last answer again
    # Somebody else, and another month, start from nothing.
    assert agent.store.usage("drug@winelake.example", "2026-11")["model_calls"] == 0
    assert agent.store.usage(EMAIL, "2026-12")["model_calls"] == 0


def test_a_user_at_the_limit_is_stopped_before_the_model_is_asked():
    agent, bedrock, clock = capped_agent([text_answer(["Готово."], usage=BIG)], limit=100.0)
    for _ in range(3):  # 40.4, 80.9, 121.3 dollars: the third answer goes over
        assert not errors(chat(agent))
    asked = len(bedrock.requests)
    assert agent.month_usage(EMAIL) == {"spent_usd": round(3 * ONE_ANSWER_USD, 4), "limit_usd": 100.0,
                                        "percent": 122, "over": True}

    events = chat(agent)
    assert errors(events) == [usage.TEXT_OVER_LIMIT] and events[-1]["type"] == "done"
    assert len(bedrock.requests) == asked            # the model was not called
    assert agent.store.usage(EMAIL, "2026-11")["model_calls"] == 3
    assert "първо число" in usage.TEXT_OVER_LIMIT and "администратора" in usage.TEXT_OVER_LIMIT

    # Another user is not touched by it.
    assert not errors(chat(agent, email="drug@winelake.example"))
    # What is saved stays readable: the page shows the limit as reached.
    status, listed = agent.action(EMAIL, {"action": "list"})
    assert status == 200 and listed["usage"] == {"percent": 122, "over": True}
    assert len(listed["conversations"]) == 1

    # On the first of the next month (Sofia time) the user asks again.
    clock["now"] = dt.datetime(2026, 11, 30, 22, 30, tzinfo=dt.timezone.utc)
    assert not errors(chat(agent))
    assert agent.action(EMAIL, {"action": "list"})[1]["usage"] == {"percent": 41, "over": False}


def test_one_user_can_be_given_a_limit_of_their_own_by_hand():
    agent, bedrock, clock = capped_agent([text_answer(["Готово."], usage=BIG)], limit=100.0)
    assert not errors(chat(agent))                                   # 40.4 of 100 dollars
    # An administrator writes the row; the agent only reads it.
    agent.store.db.put_item(TableName="t", Item={"user": {"S": EMAIL}, "item": {"S": "limit"},
                                                 "monthly_limit_usd": {"N": "2"}})   # by hand: no kind, no expiry
    assert agent.store.user_limit(EMAIL) == 2.0
    assert agent.month_usage(EMAIL)["over"] is True and agent.month_usage(EMAIL)["limit_usd"] == 2.0
    assert errors(chat(agent)) == [usage.TEXT_OVER_LIMIT]
    assert agent.action(EMAIL, {"action": "list"})[1]["usage"]["over"] is True      # and the lists still load
    # Everybody else stays on the common limit.
    assert not errors(chat(agent, email="drug@winelake.example"))
    assert agent.store.user_limit("drug@winelake.example") is None

    # A higher one lets the user go on past the common limit; the row gone, the common limit is back.
    agent.store.db.put_item(TableName="t", Item={"user": {"S": EMAIL}, "item": {"S": "limit"}, "kind": {"S": "limit"},
                                                 "monthly_limit_usd": {"N": "500"}})
    for _ in range(3):
        assert not errors(chat(agent))                               # 161.7 dollars now
    agent.store.db.delete_item(TableName="t", Key={"user": {"S": EMAIL}, "item": {"S": "limit"}})
    assert errors(chat(agent)) == [usage.TEXT_OVER_LIMIT]
    # A row that is not a number is ignored, not obeyed.
    agent.store.db.put_item(TableName="t", Item={"user": {"S": EMAIL}, "item": {"S": "limit"},
                                                 "monthly_limit_usd": {"S": "много"}})
    assert agent.store.user_limit(EMAIL) is None


def test_no_limit_means_nobody_is_stopped_and_nothing_is_shown():
    agent, bedrock, clock = capped_agent([text_answer(["Готово."], usage=BIG)], limit=0)
    for _ in range(5):
        assert not errors(chat(agent))
    assert agent.store.usage(EMAIL, "2026-11")["model_calls"] == 5  # still counted
    assert agent.action(EMAIL, {"action": "list"})[1]["usage"] == {"percent": None, "over": False}


def test_a_broken_counter_does_not_stop_the_work():
    logs = []
    agent, bedrock, clock = capped_agent([text_answer(["Готово."])])

    def broken(*args, **kwargs):
        raise RuntimeError("DynamoDB is away")

    agent.store.usage = broken
    agent.store.add_usage = broken
    real_log, app.log = app.log, lambda **fields: logs.append(fields)
    try:
        events = chat(agent)
        status, listed = agent.action(EMAIL, {"action": "list"})
    finally:
        app.log = real_log
    assert not errors(events) and events[-1]["type"] == "done"      # the question was answered
    assert status == 200 and "usage" not in listed and "conversations" in listed
    assert {entry["event"] for entry in logs} >= {"usage_not_read", "usage_not_counted"}
    assert all("Готово" not in str(entry) for entry in logs)       # still never the answer


def test_config_reads_the_limit_and_the_prices():
    env = {
        "REGION": "eu-central-1", "MODEL_ID": "m", "GENERAL_ROLE_ARN": "g", "PII_ROLE_ARN": "p",
        "GENERAL_WORKGROUP": "reports", "PII_WORKGROUP": "reports-pii", "GROUP_LOOKUP_ROLE_ARN": "l",
        "IDENTITY_STORE_ID": "d", "ANALYSTS_GROUP_ID": "a", "PERSONAL_DATA_GROUP_ID": "b",
        "STORE_BUCKET": "bucket", "STORE_TABLE": "table",
    }
    config = app.config_from_env(env)
    assert config["user_monthly_limit_usd"] == 0 and config["model_prices"] == {}  # not set: no cap
    config = app.config_from_env({**env, "USER_MONTHLY_LIMIT_USD": "40",
                                  "MODEL_PRICES": '{"input":5.5,"output":27.5,"cache_read":0.55,"cache_write":6.875}'})
    assert config["user_monthly_limit_usd"] == 40.0 and config["model_prices"] == PRICES


def test_the_counter_row_is_not_listed_and_expires_like_the_rest():
    the_store = make_store()
    the_store.add_usage(EMAIL, "2026-11", {"model_calls": 1, "input_tokens": 10, "output_tokens": 0})
    the_store.add_usage(EMAIL, "2026-11", {"model_calls": 2, "input_tokens": 5, "output_tokens": 7})
    the_store.add_usage(EMAIL, "2026-11", {})  # nothing to add, nothing written
    assert the_store.usage(EMAIL, "2026-11") == {
        "model_calls": 3, "input_tokens": 15, "output_tokens": 7, "cache_read_tokens": 0, "cache_write_tokens": 0}
    assert the_store.list(EMAIL) == {"conversations": [], "reports": []}
    row = the_store.db.items[(EMAIL, "u#2026-11")]
    assert row["kind"] == {"S": "usage"} and int(row["expires_at"]["N"]) > 0
    assert CONVERSATION  # (imported for the chats above)
