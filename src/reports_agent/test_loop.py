import json

import pytest

import loop
from loop import ToolResult


class Throttled(Exception):
    """Shaped like botocore's ClientError, which the tests do not import."""

    def __init__(self, code="ThrottlingException"):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


def text_answer(text, usage=None):
    return [
        {"messageStart": {"role": "assistant"}},
        *[{"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": piece}}} for piece in text],
        {"contentBlockStop": {"contentBlockIndex": 0}},
        {"messageStop": {"stopReason": "end_turn"}},
        {"metadata": {"usage": usage or {"inputTokens": 10, "outputTokens": 5}}},
    ]


def tool_call(name, arguments, tool_id="t1", say=None, usage=None):
    raw = json.dumps(arguments, ensure_ascii=False)
    half = len(raw) // 2
    events = [{"messageStart": {"role": "assistant"}}]
    index = 0
    if say:
        events += [{"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": say}}},
                   {"contentBlockStop": {"contentBlockIndex": 0}}]
        index = 1
    events += [
        {"contentBlockStart": {"contentBlockIndex": index, "start": {"toolUse": {"toolUseId": tool_id, "name": name}}}},
        # the arguments arrive as pieces of JSON text
        {"contentBlockDelta": {"contentBlockIndex": index, "delta": {"toolUse": {"input": raw[:half]}}}},
        {"contentBlockDelta": {"contentBlockIndex": index, "delta": {"toolUse": {"input": raw[half:]}}}},
        {"contentBlockStop": {"contentBlockIndex": index}},
        {"messageStop": {"stopReason": "tool_use"}},
        {"metadata": {"usage": usage or {"inputTokens": 100, "outputTokens": 20,
                                         "cacheReadInputTokens": 7000, "cacheWriteInputTokens": 300}}},
    ]
    return events


class FakeBedrock:
    """Answers each converse_stream call with the next script entry: a list
    of stream events, an exception to raise, or a callable(request)."""

    def __init__(self, script):
        self.script = list(script)
        self.requests = []

    def converse_stream(self, **request):
        # Keep what was sent as it was at that moment (the loop reuses the list).
        self.requests.append(json.loads(json.dumps(request, ensure_ascii=False)))
        step = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if callable(step):
            step = step(request)
        if isinstance(step, Exception):
            raise step
        return {"stream": iter(step)}


def run(bedrock, execute_tool=None, messages=None, **kwargs):
    events = []
    messages = messages if messages is not None else [{"role": "user", "content": [{"text": "Колко продадохме?"}]}]
    waits = []
    usage = loop.run_turn(
        bedrock=bedrock,
        model_id="eu.anthropic.test",
        system=[{"text": "system"}],
        tool_config={"tools": []},
        messages=messages,
        execute_tool=execute_tool or (lambda name, arguments: ToolResult("{}")),
        emit=events.append,
        sleep=waits.append,
        **kwargs,
    )
    return usage, events, messages, waits


def text_of(events):
    out = ""
    for event in events:
        if event["type"] == "text_reset":
            out = ""
        elif event["type"] == "text":
            out += event["text"]
    return out


def test_loop_runs_tools_until_end_turn():
    bedrock = FakeBedrock([
        tool_call("run_query", {"sql": "SELECT 1"}, "t1", say="Проверявам."),
        tool_call("run_query", {"sql": "SELECT 2"}, "t2"),
        text_answer(["Приходът е ", "1 234,50 €."]),
    ])
    called = []

    def execute(name, arguments):
        called.append((name, arguments))
        return ToolResult(json.dumps({"rows": [[len(called)]]}))

    usage, events, messages, _ = run(bedrock, execute)

    assert called == [("run_query", {"sql": "SELECT 1"}), ("run_query", {"sql": "SELECT 2"})]
    # "Проверявам." before a reading tool is an announcement: taken back.
    assert text_of(events) == "Приходът е 1 234,50 €."
    assert [e["text"] for e in events if e["type"] == "status"] == ["Чета данните…", "Чета данните…"]
    # The status is sent when the model starts the call, before its arguments
    # have arrived: a report takes a minute to write and the page must not sit silent.
    kinds = [e["type"] for e in events]
    assert kinds[:3] == ["text", "text_reset", "status"]
    # user, assistant(tool), user(result), assistant(tool), user(result), assistant
    assert [m["role"] for m in messages] == ["user", "assistant", "user", "assistant", "user", "assistant"]
    assert messages[1]["content"] == [{"toolUse": {"toolUseId": "t1", "name": "run_query", "input": {"sql": "SELECT 1"}}}]
    assert messages[2]["content"][0]["toolResult"] == {
        "toolUseId": "t1", "content": [{"text": '{"rows": [[1]]}'}], "status": "success"
    }
    assert messages[-1]["content"] == [{"text": "Приходът е 1 234,50 €."}]
    # The second call saw the first tool's result.
    assert bedrock.requests[1]["messages"][2]["content"][0]["toolResult"]["toolUseId"] == "t1"
    assert usage.model_calls == 3
    assert (usage.input_tokens, usage.output_tokens) == (210, 45)
    assert (usage.cache_read_tokens, usage.cache_write_tokens) == (14000, 600)


def test_loop_stops_after_max_turns():
    bedrock = FakeBedrock([tool_call("run_query", {"sql": "SELECT 1"}, say="Още една заявка.")])  # never stops asking
    called = []

    def execute(name, arguments):
        called.append(name)
        return ToolResult("{}")

    usage, events, messages, _ = run(bedrock, execute, max_turns=3)

    assert len(called) == 2  # turns 1 and 2 ran their tool
    assert usage.model_calls == 4  # 3 turns, and one last chance to answer without a tool
    # On the last turn the tool was not run; the model was told to stop.
    last_result = messages[-2]["content"][0]["toolResult"]
    assert last_result["status"] == "error" and last_result["content"][0]["text"] == loop.TEXT_STEPS_OVER
    # The user gets a Bulgarian sentence, not half a thought.
    assert text_of(events) == loop.TEXT_TOO_MANY_STEPS
    # And the conversation can go on: it ends with an assistant text, no dangling tool call.
    assert messages[-1] == {"role": "assistant", "content": [{"text": loop.TEXT_TOO_MANY_STEPS}]}


def test_loop_answers_when_told_to_stop():
    bedrock = FakeBedrock([
        tool_call("run_query", {"sql": "SELECT 1"}),
        tool_call("run_query", {"sql": "SELECT 2"}),
        text_answer(["Ето какво имам."]),
    ])
    usage, events, messages, _ = run(bedrock, max_turns=2)
    assert text_of(events) == "Ето какво имам."
    assert usage.model_calls == 3


def test_tool_error_goes_back_to_model():
    bedrock = FakeBedrock([
        tool_call("run_query", {"sql": "SELECT * FROM raw.x"}, "t1"),
        tool_call("run_query", {"sql": "SELECT 1"}, "t2"),
        text_answer(["Готово."]),
    ])
    answers = iter([ToolResult("Заявката не е изпълнена: базата raw не е разрешена.", error=True), ToolResult("{}")])

    usage, events, messages, _ = run(bedrock, lambda name, arguments: next(answers))

    first = messages[2]["content"][0]["toolResult"]
    assert first["status"] == "error"
    assert "raw не е разрешена" in first["content"][0]["text"]
    # The model saw the reason and tried again; the user sees no error.
    assert "raw не е разрешена" in bedrock.requests[1]["messages"][2]["content"][0]["toolResult"]["content"][0]["text"]
    assert not [e for e in events if e["type"] == "error"]
    assert text_of(events) == "Готово."


def test_tool_that_raises_does_not_end_the_conversation():
    bedrock = FakeBedrock([tool_call("run_query", {"sql": "SELECT 1"}), text_answer(["Не се получи."])])

    def broken(name, arguments):
        raise RuntimeError("secret detail")

    _, events, messages, _ = run(bedrock, broken)

    result = messages[2]["content"][0]["toolResult"]
    assert result["status"] == "error" and result["content"][0]["text"] == loop.TEXT_TOOL_FAILED
    assert "secret detail" not in json.dumps(messages, ensure_ascii=False)
    assert text_of(events) == "Не се получи."


def test_invalid_tool_arguments_go_back_to_model():
    events_in = tool_call("run_query", {"sql": "SELECT 1"})
    events_in[2]["contentBlockDelta"]["delta"]["toolUse"]["input"] = '{"sql": '
    events_in[3]["contentBlockDelta"]["delta"]["toolUse"]["input"] = "oops"
    bedrock = FakeBedrock([events_in, text_answer(["Добре."])])
    called = []

    _, _, messages, _ = run(bedrock, lambda name, arguments: called.append(name) or ToolResult("{}"))

    assert not called
    assert messages[2]["content"][0]["toolResult"]["status"] == "error"


def test_throttle_retried_then_reported_in_bulgarian():
    # Twice throttled, then it answers: the user sees „Изчаквам…" and the answer.
    bedrock = FakeBedrock([Throttled(), Throttled("TooManyRequestsException"), text_answer(["Готово."])])
    usage, events, messages, waits = run(bedrock)
    assert [e["text"] for e in events if e["type"] == "status"] == ["Изчаквам…", "Изчаквам…"]
    assert waits == list(loop.THROTTLE_WAITS[:2])
    assert text_of(events) == "Готово."
    assert usage.model_calls == 1

    # Throttled on every try: a Bulgarian sentence for the user, and the
    # conversation is as it was before the question.
    bedrock = FakeBedrock([Throttled()])
    history = [
        {"role": "user", "content": [{"text": "Първи въпрос"}]},
        {"role": "assistant", "content": [{"text": "Първи отговор"}]},
        {"role": "user", "content": [{"text": "Втори въпрос"}]},
    ]
    events, waits = [], []
    with pytest.raises(loop.ModelBusy) as busy:
        loop.run_turn(bedrock=bedrock, model_id="m", system=[], tool_config={"tools": []}, messages=history,
                      execute_tool=None, emit=events.append, sleep=waits.append)
    assert str(busy.value) == loop.TEXT_BUSY
    assert "претоварен" in str(busy.value) and "опитайте отново" in str(busy.value)
    assert waits == list(loop.THROTTLE_WAITS)
    assert len(bedrock.requests) == len(loop.THROTTLE_WAITS) + 1
    assert [m["content"][0]["text"] for m in history] == ["Първи въпрос", "Първи отговор"]


def test_throttle_in_the_middle_of_an_answer_resets_the_text():
    def half_then_throttle(request):
        def stream():
            yield {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": "Прихо"}}}
            raise Throttled("throttlingException")
        return stream()

    bedrock = FakeBedrock([half_then_throttle, text_answer(["Приходът е 5 €."])])
    _, events, _, _ = run(bedrock)
    assert {"type": "text_reset"} in events
    assert text_of(events) == "Приходът е 5 €."


def test_other_errors_are_not_retried():
    class Denied(Exception):
        response = {"Error": {"Code": "AccessDeniedException"}}

    bedrock = FakeBedrock([Denied()])
    history = [{"role": "user", "content": [{"text": "Въпрос"}]}]
    with pytest.raises(Denied):
        loop.run_turn(bedrock=bedrock, model_id="m", system=[], tool_config={"tools": []}, messages=history,
                      execute_tool=None, emit=lambda e: None, sleep=lambda s: None)
    assert len(bedrock.requests) == 1
    assert history == []


def test_answer_cut_at_the_output_limit():
    cut = text_answer(["Дълъг отговор"])
    cut[-2] = {"messageStop": {"stopReason": "max_tokens"}}
    _, events, messages, _ = run(FakeBedrock([cut]))
    assert text_of(events).endswith(loop.TEXT_CUT)
    assert messages[-1]["role"] == "assistant"
    assert not any("toolUse" in block for block in messages[-1]["content"])


def test_cache_point_follows_the_end_of_the_conversation():
    bedrock = FakeBedrock([tool_call("run_query", {"sql": "SELECT 1"}), text_answer(["Готово."])])
    _, _, messages, _ = run(bedrock)

    for request in bedrock.requests:
        points = [
            (i, block) for i, message in enumerate(request["messages"])
            for block in message["content"] if "cachePoint" in block
        ]
        # exactly one, on the last message (Bedrock allows four per request in all)
        assert len(points) == 1 and points[0][0] == len(request["messages"]) - 1
    # ... and none is kept in the stored conversation.
    assert "cachePoint" not in json.dumps(messages)

    bedrock = FakeBedrock([text_answer(["Готово."])])
    run(bedrock, cache=False)
    assert "cachePoint" not in json.dumps(bedrock.requests)


def test_status_is_sent_before_the_tool_arguments_arrive():
    seen = []

    def slow_report(request):
        def stream():
            yield {"contentBlockStart": {"contentBlockIndex": 0,
                                         "start": {"toolUse": {"toolUseId": "t1", "name": "make_report"}}}}
            seen.append(list(events))  # what the page has while the report is still being written
            yield {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"toolUse": {"input": '{"title": "x"}'}}}}
            yield {"messageStop": {"stopReason": "tool_use"}}
        return stream()

    events = []
    bedrock = FakeBedrock([slow_report, text_answer(["Готово."])])
    loop.run_turn(bedrock=bedrock, model_id="m", system=[], tool_config={"tools": []},
                  messages=[{"role": "user", "content": [{"text": "Направи справка"}]}],
                  execute_tool=lambda name, arguments: ToolResult("ok"), emit=events.append, sleep=lambda s: None)

    assert seen == [[{"type": "status", "text": "Подготвям справката…"}]]
    assert [e for e in events if e["type"] == "status"] == [{"type": "status", "text": "Подготвям справката…"}]


class ConnectionClosedError(Exception):
    """Named like botocore's: what a pooled connection that the other side
    closed while it was idle raises on its next use."""


def test_dropped_connection_is_retried_once_without_waiting():
    # Dev test, 16.11.2026: ten quiet minutes, then the first question failed
    # with ConnectionClosedError. boto3's own retries are off for the model
    # (the loop does the waiting), so the loop has to try again itself.
    bedrock = FakeBedrock([ConnectionClosedError("closed"), text_answer(["Готово."])])
    usage, events, messages, waits = run(bedrock)
    assert text_of(events) == "Готово."
    assert len(bedrock.requests) == 2 and waits == []
    assert not [e for e in events if e["type"] == "status"]  # nothing to tell the user
    assert usage.model_calls == 1

    # Twice in a row is not an idle connection any more: the error goes up,
    # and the conversation is as it was before the question.
    bedrock = FakeBedrock([ConnectionClosedError("closed")])
    history = [{"role": "user", "content": [{"text": "Въпрос"}]}]
    with pytest.raises(ConnectionClosedError):
        loop.run_turn(bedrock=bedrock, model_id="m", system=[], tool_config={"tools": []}, messages=history,
                      execute_tool=None, emit=lambda e: None, sleep=lambda s: None)
    assert len(bedrock.requests) == 2
    assert history == []


def test_connection_dropped_in_the_middle_of_an_answer_resets_the_text():
    def half_then_closed(request):
        def stream():
            yield {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": "Прихо"}}}
            raise ConnectionClosedError("closed")
        return stream()

    bedrock = FakeBedrock([half_then_closed, text_answer(["Приходът е 5 €."])])
    _, events, _, _ = run(bedrock)
    assert {"type": "text_reset"} in events
    assert text_of(events) == "Приходът е 5 €."


def test_a_dropped_connection_does_not_use_up_the_throttle_retries():
    bedrock = FakeBedrock([ConnectionClosedError("closed"), Throttled(), Throttled(), Throttled(),
                           text_answer(["Готово."])])
    _, events, _, waits = run(bedrock)
    assert text_of(events) == "Готово."
    assert waits == list(loop.THROTTLE_WAITS)


def test_text_before_a_report_stays_with_a_break():
    """Not an announcement: before make_report the model may already be
    answering. A break keeps it apart from what comes after the call."""
    bedrock = FakeBedrock([
        tool_call("make_report", {"title": "x"}, "t1", say="Приходът е 5 €."),
        text_answer(["Справката е готова."]),
    ])
    _, events, messages, _ = run(bedrock)
    assert text_of(events) == "Приходът е 5 €.\n\nСправката е готова."
    assert {"text": "Приходът е 5 €."} in messages[1]["content"]


def test_announcement_later_in_the_turn_keeps_the_earlier_text():
    bedrock = FakeBedrock([
        tool_call("make_report", {"title": "x"}, "t1", say="Приходът е 5 €."),
        tool_call("run_query", {"sql": "SELECT 1"}, "t2", say="Ето какво ст"),
        text_answer(["Справката е готова."]),
    ])
    _, events, messages, _ = run(bedrock)
    assert text_of(events) == "Приходът е 5 €.\n\nСправката е готова."
    assert "Ето какво ст" not in json.dumps(messages, ensure_ascii=False)


def test_find_person_announcement_is_taken_back_too():
    bedrock = FakeBedrock([
        tool_call("find_person", {"name": "x"}, "t1", say="Търся го."),
        text_answer(["Намерих двама."]),
    ])
    _, events, _, _ = run(bedrock)
    assert text_of(events) == "Намерих двама."


def test_announcement_before_a_fixed_report_is_taken_back_too():
    # Dev test, 18.11.2026: "Ще проследя партидата." and then the page.
    for name in ("trace_batch", "work_card", "work_cards_on"):
        bedrock = FakeBedrock([
            tool_call(name, {"lot_no": "L1"}, "t1", say="Ще проследя партидата."),
            text_answer(["Страницата е готова."]),
        ])
        _, events, messages, _ = run(bedrock)
        assert text_of(events) == "Страницата е готова.", name
        assert "Ще проследя" not in json.dumps(messages, ensure_ascii=False)


def test_a_retry_keeps_the_text_of_earlier_calls():
    def half_then_throttle(request):
        def stream():
            yield {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": "Справ"}}}
            raise Throttled("throttlingException")
        return stream()

    bedrock = FakeBedrock([
        tool_call("make_report", {"title": "x"}, "t1", say="Приходът е 5 €."),
        half_then_throttle,
        text_answer(["Справката е готова."]),
    ])
    _, events, _, _ = run(bedrock)
    assert text_of(events) == "Приходът е 5 €.\n\nСправката е готова."
