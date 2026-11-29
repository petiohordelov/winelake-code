"""The tool loop: plain Bedrock Converse (streamed), our own loop, no agent
framework (docs/project plan, decisions).

One user message is one `run_turn`: call the model, stream its text to the
page, run the tools it asks for, give it the results, and again until it
answers without asking for a tool. Three ways it can end early, each with a
Bulgarian sentence for the user and a conversation left in a valid state:

  * too many steps (max_turns): the model is not converging;
  * the model is throttled and stays throttled (Opus 4.6 allows five
    requests a minute): the page shows „Изчаквам…“ while we wait and retry;
    a connection dropped under a call is tried again once, at once;
  * the answer hit the output limit.
"""

import json
import time
from dataclasses import dataclass

MAX_TURNS = 12
MAX_TOKENS = 16000
# Seconds to wait before each retry of a throttled call. At 5 requests a
# minute a slot frees within 12 s; three retries cover a busy minute.
THROTTLE_WAITS = (12, 20, 30)

_THROTTLED = {
    "ThrottlingException",
    "TooManyRequestsException",
    "ServiceUnavailableException",
    "ModelNotReadyException",
    "throttlingException",
    "serviceUnavailableException",
}

# botocore's names for a connection that was closed under a request or in the
# middle of a streamed answer.
_DROPPED = {"ConnectionClosedError", "ResponseStreamingError"}

TEXT_WAITING = "Изчаквам…"
TEXT_WORKING = "Работя…"
TEXT_BUSY = "Асистентът е претоварен в момента и не успя да отговори. Моля, опитайте отново след минута."
TEXT_TOO_MANY_STEPS = (
    "Спрях, защото въпросът изисква повече стъпки, отколкото мога да направя наведнъж. "
    "Моля, задайте го по-тясно: за един период, един клиент или един артикул."
)
TEXT_CUT = "\n\nОтговорът беше прекъснат, защото стана твърде дълъг. Моля, поискайте го на части."
TEXT_TOOL_FAILED = "Вътрешна грешка в инструмента. Не го извиквайте отново със същите данни; кажете на потребителя, че не се е получило."
TEXT_STEPS_OVER = "Достигнат е броят на стъпките за един въпрос. Не извиквайте повече инструменти; отговорете с това, което вече имате."

STATUS = {
    "run_query": "Чета данните…",
    "find_person": "Търся в контрагентите…",
    "make_report": "Подготвям справката…",
    "request_personal_data": "Искам потвърждение за лични данни…",
    "trace_batch": "Проследявам партидата…",
    "work_card": "Подготвям работната карта…",
    "work_cards_on": "Подготвям работните карти…",
}

# Tools that only read. Whatever the model wrote before calling one of them in
# the same response is an announcement ("Ето какво ст…", then „Чета данните…“):
# the prompt forbids it, the model still does it now and then (Task 7, the
# 18.11 prod check). It is taken back off the page when the call starts and
# left out of the saved conversation. The same goes for the fixed reports:
# the model has nothing to say about a page that is not made yet. Text before
# make_report or request_personal_data stays: it can be the answer itself.
READING_TOOLS = {"run_query", "find_person", "trace_batch", "work_card", "work_cards_on"}


class ModelBusy(Exception):
    """Throttled on every try. The message is for the user, in Bulgarian."""


@dataclass
class ToolResult:
    text: str
    error: bool = False


@dataclass
class Usage:
    model_calls: int = 0
    input_tokens: int = 0  # not read from or written to the cache
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def add(self, usage: dict) -> None:
        self.model_calls += 1
        self.input_tokens += usage.get("inputTokens", 0)
        self.output_tokens += usage.get("outputTokens", 0)
        self.cache_read_tokens += usage.get("cacheReadInputTokens", 0)
        self.cache_write_tokens += usage.get("cacheWriteInputTokens", 0)

    def as_dict(self) -> dict:
        return dict(self.__dict__)


def error_code(exc: Exception) -> str | None:
    """The AWS error code of a botocore ClientError or EventStreamError,
    without importing botocore (the tests run without it)."""
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        return (response.get("Error") or {}).get("Code")
    return None


def _cached(messages: list[dict], enabled: bool) -> list[dict]:
    """A copy of the conversation with one cache point at its end, so the
    next call of this loop re-reads everything up to here (the tool results
    are the bulk of it) at the cached price. The stored conversation keeps
    no cache points: Bedrock allows four per request and they would pile up."""
    if not enabled or not messages:
        return messages
    last = dict(messages[-1])
    last["content"] = list(last["content"]) + [{"cachePoint": {"type": "default"}}]
    return messages[:-1] + [last]


def _stream_once(bedrock, request: dict, emit) -> tuple[list[dict], str, dict, bool]:
    """One model call. Returns (content blocks, stop reason, usage, whether
    any text reached the page)."""
    blocks: dict[int, dict] = {}
    stop_reason = "end_turn"
    usage: dict = {}
    sent_text = False
    announced = False  # text of this response taken back before a reading tool

    try:
        response = bedrock.converse_stream(**request)
        for event in response["stream"]:
            if "contentBlockStart" in event:
                start = event["contentBlockStart"]
                tool = (start.get("start") or {}).get("toolUse")
                if tool:
                    if tool["name"] in READING_TOOLS and sent_text and not announced:
                        announced = True
                        emit({"type": "text_reset", "keep_earlier": True})
                    blocks[start["contentBlockIndex"]] = {
                        "toolUseId": tool["toolUseId"], "name": tool["name"], "json": ""
                    }
                    # Now, not when the call is complete: the model writes a
                    # whole report into the arguments of make_report, and that
                    # takes a minute in which the page would show nothing.
                    emit({"type": "status", "text": STATUS.get(tool["name"], TEXT_WORKING)})
            elif "contentBlockDelta" in event:
                delta = event["contentBlockDelta"]
                index = delta["contentBlockIndex"]
                piece = delta["delta"]
                if "text" in piece:
                    block = blocks.setdefault(index, {"text": ""})
                    block["text"] += piece["text"]
                    if piece["text"]:
                        emit({"type": "text", "text": piece["text"]})
                        sent_text = True
                elif "toolUse" in piece:
                    blocks[index]["json"] += piece["toolUse"].get("input", "")
            elif "messageStop" in event:
                stop_reason = event["messageStop"].get("stopReason", stop_reason)
            elif "metadata" in event:
                usage = event["metadata"].get("usage", {})
    except Exception as exc:
        exc.sent_text = sent_text  # the caller tells the page to drop it
        raise

    content = []
    for index in sorted(blocks):
        block = blocks[index]
        if "text" in block:
            if block["text"].strip() and not announced:  # Bedrock refuses an empty text block in the history
                content.append({"text": block["text"]})
            continue
        try:
            arguments = json.loads(block["json"]) if block["json"].strip() else {}
            if not isinstance(arguments, dict):
                raise ValueError
        except ValueError:
            if stop_reason == "max_tokens":
                continue  # cut off in the middle of the call: there is nothing to run
            arguments = {"_invalid": True}
        content.append({"toolUse": {
            "toolUseId": block["toolUseId"], "name": block["name"], "input": arguments
        }})
    return content, stop_reason, usage, sent_text


def _dropped(exc: Exception) -> bool:
    """The connection went away under the call. By class name for botocore's
    own errors, which the tests do not import."""
    return isinstance(exc, ConnectionError) or type(exc).__name__ in _DROPPED


def _call_model(bedrock, request: dict, emit, sleep) -> tuple[list[dict], str, dict]:
    waits = iter((*THROTTLE_WAITS, None))
    reconnected = False
    while True:
        try:
            content, stop_reason, usage, _ = _stream_once(bedrock, request, emit)
            return content, stop_reason, usage
        except Exception as exc:
            if _dropped(exc) and not reconnected:
                # A connection kept from the last question, closed by the
                # other side while it sat idle (seen after ten quiet minutes).
                # boto3 opens a new one on the next call: try once more, at
                # once, without a word to the user. A second drop is raised.
                reconnected = True
                if getattr(exc, "sent_text", False):
                    emit({"type": "text_reset", "keep_earlier": True})
                continue
            if error_code(exc) not in _THROTTLED:
                raise
            wait = next(waits)
            if getattr(exc, "sent_text", False):
                emit({"type": "text_reset", "keep_earlier": True})  # half an answer arrived; it will be written again
            if wait is None:
                raise ModelBusy(TEXT_BUSY) from exc
            emit({"type": "status", "text": TEXT_WAITING})
            sleep(wait)


def run_turn(
    *,
    bedrock,
    model_id: str,
    system: list[dict],
    tool_config: dict,
    messages: list[dict],
    execute_tool,
    emit,
    max_turns: int = MAX_TURNS,
    max_tokens: int = MAX_TOKENS,
    cache: bool = True,
    sleep=time.sleep,
) -> Usage:
    """Runs the model on `messages` (which already ends with the user's new
    message) until it has answered. Appends the assistant's messages and the
    tool results to `messages`. `execute_tool(name, arguments)` returns a
    ToolResult; `emit(event)` sends one event to the page.

    If it fails, `messages` is put back as it was before the call, without
    the user's message, so the conversation can go on."""
    usage = Usage()
    start = len(messages) - 1

    # The model often says a sentence, calls a tool and then goes on. Each of
    # those is a separate text block, and the page joins what it receives, so
    # without a break between them it reads "…данните.Ето резултата". The saved
    # conversation gets the same break in store.page_messages.
    # The page has one reset, which clears the whole answer. A reset that is
    # only about the current model call ("keep_earlier": a retry, or an
    # announcement taken back) goes out as that reset followed by the text of
    # the earlier calls of this turn, so nothing that should stay disappears.
    shown = {"text": False, "new_call": False, "kept": "", "current": ""}
    send = emit

    def emit(event: dict) -> None:  # noqa: F811 - wraps the caller's emit for everything below
        if event["type"] == "text_reset":
            shown["current"] = ""
            if event.get("keep_earlier"):
                send({"type": "text_reset"})
                if shown["kept"]:
                    send({"type": "text", "text": shown["kept"]})
                shown["text"] = bool(shown["kept"])
                shown["new_call"] = True  # what comes next opens this call again
                return
            shown["kept"] = ""
            shown["text"] = False
        elif event["type"] == "text":
            if shown["text"] and shown["new_call"] and not event["text"].startswith("\n\n"):
                send({"type": "text", "text": "\n\n"})
                shown["current"] += "\n\n"
            shown["text"] = True
            shown["new_call"] = False
            shown["current"] += event["text"]
        send(event)

    try:
        turn = 0
        while True:
            turn += 1
            shown["new_call"] = True
            shown["kept"] += shown["current"]
            shown["current"] = ""
            request = {
                "modelId": model_id,
                "system": system,
                "messages": _cached(messages, cache),
                "toolConfig": tool_config,
                "inferenceConfig": {"maxTokens": max_tokens},
            }
            content, stop_reason, call_usage = _call_model(bedrock, request, emit, sleep)
            usage.add(call_usage)

            calls = [block["toolUse"] for block in content if "toolUse" in block]

            if stop_reason != "tool_use" or not calls:
                # No dangling tool calls in the history: the next request
                # would be refused without their results.
                content = [block for block in content if "toolUse" not in block]
                if stop_reason == "max_tokens":
                    emit({"type": "text", "text": TEXT_CUT})
                    content.append({"text": TEXT_CUT.strip()})
                messages.append({"role": "assistant", "content": content or [{"text": "…"}]})
                return usage

            if turn > max_turns:
                # It was told to stop and asked for a tool again.
                emit({"type": "text_reset"})
                emit({"type": "text", "text": TEXT_TOO_MANY_STEPS})
                messages.append({"role": "assistant", "content": [{"text": TEXT_TOO_MANY_STEPS}]})
                return usage

            messages.append({"role": "assistant", "content": content})
            results = []
            for call in calls:
                if turn == max_turns:
                    result = ToolResult(TEXT_STEPS_OVER, error=True)
                elif call["input"].get("_invalid"):
                    result = ToolResult("Аргументите на инструмента не са валиден JSON. Опитайте отново.", error=True)
                else:
                    try:
                        result = execute_tool(call["name"], call["input"])
                    except Exception:  # a bug in a tool must not end the conversation
                        result = ToolResult(TEXT_TOOL_FAILED, error=True)
                results.append({"toolResult": {
                    "toolUseId": call["toolUseId"],
                    "content": [{"text": result.text}],
                    "status": "error" if result.error else "success",
                }})
            messages.append({"role": "user", "content": results})
    except Exception:
        del messages[start:]
        raise
