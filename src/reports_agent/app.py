"""The container AgentCore Runtime runs: GET /ping and POST /invocations on
port 8080 (the runtime's HTTP contract). Standard library only, plus boto3.

A request reaches this code only through the runtime, which has already
checked the caller's Cognito token (terraform/services/reports/agent.tf,
custom_jwt_authorizer) and passes it on in the Authorization header. So the
token is read here, not verified again: its `email` claim (put there by
src/reports_token) says who is asking.

POST /invocations {"action": "chat", "message": "..."} answers as a stream
of server-sent events, one JSON object each:

    {"type": "status", "text": "Чета данните…"}        what is happening
    {"type": "text", "text": "..."}                    the answer, piece by piece
    {"type": "text_reset"}                             drop the text of this answer so far
    {"type": "report", "report": {...}}                a finished report
    {"type": "personal_data_request", "reason": "..."} asks the user to confirm
    {"type": "error", "text": "..."}                   in Bulgarian, for the user
    {"type": "done", "usage": {...}}                   always last

The conversation is the page's: it sends `conversation_id` (a new id for a
new conversation; the runtime session id if it sends none). It is read from
the store (store.py) at the start of every answer and written back at the
end, so a conversation goes on in any container, days later. A failed answer
is not saved: the user asks again from where it was.

The other actions answer with one JSON object:

    {"action": "list"}                                    my conversations and reports, and how much
                                                          of the month's limit is used
    {"action": "open",   "kind": "conversation"|"report", "id": "..."}
    {"action": "delete", "kind": "conversation"|"report", "id": "..."}
    {"action": "export", "id": "...", "format": "csv"|"xlsx"|"pdf"}   logged, never refused
    {"action": "confirm_personal_data", "conversation_id": "..."}     the user's yes to the agent's request
    {"action": "names", "codes": [...], "conversation_id": "..." | "report_id": "..."}

Personal data (plan, Task 7): the model works with codes only. `names` is
how a name reaches the screen: the page reads the codes out of the
[[контрагент:код]] markers and asks here; the answer is read with the
user's personal-data role and goes to the browser, never into the
conversation, a saved report or a log. It is answered only for a member of
the personal-data group (asked of Identity Center on every request) who
confirmed the agent's request in that conversation, or for a report of
theirs that was made in such a conversation.

A refusal is answered with HTTP 200 and {"error": "<Bulgarian text>", "code":
<the status it would have been>}: AgentCore replaces the body of any other
status with its own English message (424), and the page must show ours.
"""

import base64
import datetime as dt
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import loop
import prompt
import store
import tools
import usage as usage_rules
from athena import physical_db
from athena import run_query
from groups import CognitoGroupLookup, GroupLookup, lookup_client_factory
from roles import GENERAL, PERSONAL_DATA, NotAllowed, assume_user_role

SESSION_HEADER = "X-Amzn-Bedrock-AgentCore-Runtime-Session-Id"
MAX_BODY = 200_000
MAX_MESSAGE_CHARS = 8_000
MAX_HISTORY = 60  # messages the model is sent; older turns stay in the store, not in the request
MAX_LOCKS = 200
DATA_AS_OF_SECONDS = 600

TEXT_NO_ACCESS = "Нямате достъп до „Winelake Справки“. Обърнете се към администратора."
TEXT_FAILED = "Нещо се обърка и не успях да отговоря. Моля, опитайте отново."
TEXT_NOT_YET = "Това действие още не е налично."
TEXT_EMPTY = "Напишете въпрос."
TEXT_TOO_LONG = "Въпросът е твърде дълъг. Моля, съкратете го."
TEXT_BAD_CONVERSATION = "Разговорът не може да бъде отворен. Моля, започнете нов."
TEXT_NOT_SAVED = "Отговорът не беше запазен в историята на разговора."
TEXT_NOT_FOUND = "Няма такъв запис. Може да е изтрит или срокът му да е изтекъл."
TEXT_LOAD_FAILED = "Не успях да прочета запазените разговори и справки. Моля, опитайте отново."
TEXT_NO_PERSONAL_DATA = "Нямате право да виждате лични данни."
TEXT_NOT_CONFIRMED = "Достъпът до лични данни не е потвърден за този разговор."
TEXT_NOTHING_TO_CONFIRM = "Няма искане за лични данни, което да потвърдите."
TEXT_CONFIRM_FAILED = "Потвърждението не беше записано. Моля, опитайте отново."
TEXT_BAD_CODES = "Имената не могат да бъдат показани: списъкът с кодове не е валиден."
TEXT_NAMES_FAILED = "Имената не можаха да бъдат заредени. Показани са кодовете."


def log(**fields) -> None:
    """One JSON line to stdout (CloudWatch). Who, how much, how long; never
    the question, the SQL or a value from the data."""
    print(json.dumps(fields, ensure_ascii=False, default=str), flush=True)


def email_from_token(authorization: str | None) -> str | None:
    """The `email` claim of the bearer token. Not verified here: the runtime
    verified it before the request got this far (see the module docstring)."""
    if not authorization or not authorization.lower().startswith("bearer "):
        return None
    parts = authorization.split(None, 1)[1].split(".")
    if len(parts) != 3:
        return None
    try:
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload))
    except ValueError:
        return None
    email = claims.get("email") if isinstance(claims, dict) else None
    return email.strip().lower() if isinstance(email, str) and "@" in email else None


def history_start(messages: list[dict], limit: int = MAX_HISTORY) -> int:
    """Where the part the model is sent begins: the last `limit` messages,
    cut only in front of a message the user typed, so a tool call never
    loses its result."""
    if len(messages) <= limit:
        return 0
    for index in range(len(messages) - limit, len(messages)):
        message = messages[index]
        if message["role"] == "user" and all("text" in block for block in message["content"]):
            return index
    return 0


def trim_history(messages: list[dict], limit: int = MAX_HISTORY) -> None:
    """Drops the oldest turns once the conversation is long."""
    del messages[:history_start(messages, limit)]


def keep_report_ids(messages: list[dict], saved: dict[str, str], titles: dict[str, str] | None = None) -> None:
    """A report is saved on its own, so the conversation keeps only its title
    and id in place of the page the model wrote: deleting the report then
    really deletes it, and the conversation stays small. A fixed report's
    call (trace_batch, work_card, work_cards_on) keeps what it was called
    with and gains the id and title of the page it made."""
    titles = titles or {}
    for message in messages:
        if message["role"] != "assistant":
            continue
        for block in message["content"]:
            tool = block.get("toolUse")
            if tool and tool["name"] in tools.FIXED_REPORT_TOOLS:
                if "report_id" not in tool["input"]:
                    report_id = saved.get(tools.call_fingerprint(tool["name"], tool["input"]))
                    if report_id:
                        tool["input"] = {**tool["input"], "report_id": report_id, "title": titles.get(report_id, "")}
                continue
            if not tool or tool["name"] != "make_report" or "html" not in tool["input"]:
                continue
            arguments = tool["input"]
            slim = {"title": arguments.get("title", "")}
            html = arguments["html"]
            report_id = saved.get(tools.report_fingerprint(html)) if isinstance(html, str) else None
            if report_id:
                slim["report_id"] = report_id
            tool["input"] = slim


class Agent:
    """Everything a request needs, built once per process. AWS clients are
    passed in, so the tests run it with fakes."""

    def __init__(self, *, config: dict, bedrock, sts, group_lookup, store, session_factory=None,
                 run_query=run_query, clock=time.monotonic, sleep=time.sleep, now=None):
        self.config = config
        self.bedrock = bedrock
        self.sts = sts
        self.groups = group_lookup
        self.store = store
        self.session_factory = session_factory
        self.run_query = run_query
        self.clock = clock
        self.sleep = sleep
        self.now = now or (lambda: dt.datetime.now(dt.timezone.utc))
        self._locks: dict[tuple[str, str], threading.Lock] = {}
        self._lock = threading.Lock()
        self._data_as_of: tuple[float, str | None] | None = None

    def _conversation_lock(self, email: str, conversation_id: str) -> threading.Lock:
        """One answer at a time per conversation in this container (two tabs
        on the same conversation would otherwise overwrite each other)."""
        with self._lock:
            if len(self._locks) >= MAX_LOCKS:
                for key in [k for k, lock in self._locks.items() if not lock.locked()]:
                    del self._locks[key]
            return self._locks.setdefault((email, conversation_id), threading.Lock())

    def _session_for(self, access, email: str):
        def session_for(level: str):
            return assume_user_role(
                access, level, email, sts=self.sts,
                role_arns={GENERAL: self.config["general_role_arn"], PERSONAL_DATA: self.config["pii_role_arn"]},
                session_factory=self.session_factory, region=self.config["region"],
            )
        return session_for

    def data_as_of(self, session_for) -> str | None:
        """The last loaded night: the merged_night mark the pipeline writes on
        every curated table (src/merge). Read with the user's role, kept ten
        minutes. Unknown is an answer too: the model is told so."""
        now = self.clock()
        if self._data_as_of and now - self._data_as_of[0] < DATA_AS_OF_SECONDS:
            return self._data_as_of[1]
        try:
            table = session_for(GENERAL).client("glue").get_table(
                DatabaseName=physical_db("curated"), Name=self.config["freshness_table"]
            )["Table"]
            night = (table.get("Parameters") or {}).get("merged_night")
        except Exception as error:
            log(event="data_as_of_failed", error=type(error).__name__)
            night = None
        self._data_as_of = (now, night)
        return night

    def month_usage(self, email: str) -> dict:
        """What the user has used of the model this month against the limit
        (usage.py): spent_usd, limit_usd, percent, over."""
        counts = self.store.usage(email, usage_rules.month_key(self.now()))
        own = self.store.user_limit(email)  # set by hand for this user; else everybody's
        limit = own if own is not None else float(self.config.get("user_monthly_limit_usd") or 0)
        return usage_rules.state(counts, self.config.get("model_prices") or {}, limit)

    def chat(self, *, email: str, conversation_id: str, message: str, emit) -> None:
        started = self.clock()
        usage = loop.Usage()
        stats = {"queries": 0, "bytes_scanned": 0}
        outcome = "ok"
        try:
            if not store.valid_id(conversation_id):
                outcome = "bad_conversation"
                emit({"type": "error", "text": TEXT_BAD_CONVERSATION})
                return
            access = self.groups.user_access(email)
            if not access.general:
                outcome = "no_access"
                emit({"type": "error", "text": TEXT_NO_ACCESS})
                return

            # The month's limit, before anything is asked of the model. If the
            # count cannot be read the question goes through: the account's
            # own budget is still there, and a broken counter must not stop work.
            try:
                spent = self.month_usage(email)
            except Exception as error:
                log(event="usage_not_read", user=email, error=type(error).__name__, code=loop.error_code(error))
                spent = {"over": False}
            if spent["over"]:
                outcome = "over_limit"
                log(event="over_limit", user=email, spent_usd=spent["spent_usd"], limit_usd=spent["limit_usd"])
                emit({"type": "error", "text": usage_rules.TEXT_OVER_LIMIT})
                return

            session_for = self._session_for(access, email)
            # Only a member of the group is asked whether they confirmed: for
            # anyone else the answer would change nothing.
            confirmed = access.personal_data and self.store.personal_data_confirmed(email, conversation_id)
            session = tools.Session(email=email, access=access, emit=emit, conversation_id=conversation_id,
                                    personal_data_confirmed=confirmed,
                                    data_as_of=self.data_as_of(session_for))
            stats = session.stats
            toolbox = tools.Tools(
                session, session_for=session_for, run_query=self.run_query, log=log,
                workgroups={GENERAL: self.config["general_workgroup"], PERSONAL_DATA: self.config["pii_workgroup"]},
                save_report=lambda report: self.store.save_report(email, conversation_id, report),
                record_request=lambda reason: self.store.request_personal_data(email, conversation_id, reason),
            )
            cache = self.config["prompt_cache"]
            with self._conversation_lock(email, conversation_id):
                messages = self.store.load_messages(email, conversation_id)
                messages.append({"role": "user", "content": [{"text": message}]})
                # The model is sent the tail of a long conversation; the store keeps all of it.
                start = history_start(messages)
                sent = messages[start:]
                usage = loop.run_turn(
                    bedrock=self.bedrock,
                    model_id=self.config["model_id"],
                    system=prompt.system_blocks(data_as_of=session.data_as_of,
                                                personal_data=access.personal_data, confirmed=confirmed,
                                                cache=cache),
                    tool_config=tools.tool_config(cache),
                    messages=sent,
                    execute_tool=toolbox.execute,
                    emit=emit,
                    cache=cache,
                    sleep=self.sleep,
                )
                messages = messages[:start] + sent
                keep_report_ids(messages, session.saved_reports, session.report_titles)
                try:
                    self.store.save_conversation(email, conversation_id, messages,
                                                 made_report=bool(session.saved_reports))
                except Exception as error:  # the answer is on the page already
                    outcome = "not_saved"
                    log(event="conversation_not_saved", user=email, error=type(error).__name__,
                        code=loop.error_code(error))
                    emit({"type": "error", "text": TEXT_NOT_SAVED})
        except loop.ModelBusy as busy:
            outcome = "throttled"
            emit({"type": "error", "text": str(busy)})
        except NotAllowed as refused:
            outcome = "not_allowed"
            emit({"type": "error", "text": str(refused)})
        except Exception as error:
            outcome = "failed"
            log(event="chat_failed", user=email, error=type(error).__name__,
                code=loop.error_code(error), detail=str(error)[:500])
            emit({"type": "error", "text": TEXT_FAILED})
        finally:
            if usage.model_calls:
                try:
                    self.store.add_usage(email, usage_rules.month_key(self.now()), usage.as_dict())
                except Exception as error:  # the answer is on the page; only the count is missing
                    log(event="usage_not_counted", user=email, error=type(error).__name__,
                        code=loop.error_code(error))
            log(event="chat", user=email, outcome=outcome, model=self.config["model_id"],
                seconds=round(self.clock() - started, 1), **usage.as_dict(), **stats)
            emit({"type": "done", "usage": usage.as_dict()})

    def action(self, email: str, body: dict) -> tuple[int, dict]:
        """The page's plain actions: (HTTP status, JSON body)."""
        name = body.get("action")
        if name == "export":
            # The page has the report and prints or downloads it by itself;
            # this only leaves a line in the log. Never refused, never an error.
            try:
                self.store.log_export(email, body.get("id"), body.get("format"))
            except Exception:
                pass
            return 200, {"ok": True}
        if name == "confirm_personal_data":
            return self.confirm_personal_data(email, body)
        if name == "names":
            return self.names(email, body)
        if name not in ("list", "open", "delete"):
            return 400, {"error": TEXT_NOT_YET}

        try:
            if name != "delete" and not self.groups.user_access(email).general:
                # Taken out of the group: nothing to read. Deleting what one
                # left behind stays possible.
                return 403, {"error": TEXT_NO_ACCESS}
            if name == "list":
                listed = self.store.list(email)
                try:
                    spent = self.month_usage(email)
                    # The page shows a share of the limit, never money.
                    listed["usage"] = {"percent": spent["percent"], "over": spent["over"]}
                except Exception as error:
                    log(event="usage_not_read", user=email, error=type(error).__name__, code=loop.error_code(error))
                return 200, listed
            kind, item_id = body.get("kind"), body.get("id")
            if name == "open":
                return 200, self.store.open(email, kind, item_id)
            self.store.delete(email, kind, item_id)
            return 200, {"deleted": True}
        except store.NotFound:
            return 404, {"error": TEXT_NOT_FOUND}
        except Exception as error:
            log(event=f"{name}_failed", user=email, error=type(error).__name__, code=loop.error_code(error))
            return 500, {"error": TEXT_LOAD_FAILED}

    def confirm_personal_data(self, email: str, body: dict) -> tuple[int, dict]:
        """The user's yes to the agent's request in this conversation. The
        reason on record is the one the agent asked with and the user was
        shown, not anything the page sends along."""
        conversation_id = body.get("conversation_id")
        try:
            if not self.groups.user_access(email).personal_data:
                return 403, {"error": TEXT_NO_PERSONAL_DATA}
            reason = self.store.confirm_personal_data(email, conversation_id)
        except store.NotFound:
            return 409, {"error": TEXT_NOTHING_TO_CONFIRM}
        except Exception as error:
            log(event="confirm_personal_data_failed", user=email, error=type(error).__name__,
                code=loop.error_code(error))
            return 500, {"error": TEXT_CONFIRM_FAILED}
        log(event="personal_data_confirmed", user=email, conversation=conversation_id, reason=reason)
        return 200, {"confirmed": True}

    def names(self, email: str, body: dict) -> tuple[int, dict]:
        """Names for the codes the page shows. Logged: who, for which
        conversation or report, how many. Never the names."""
        conversation_id, report_id = body.get("conversation_id"), body.get("report_id")
        try:
            access = self.groups.user_access(email)
            if not access.personal_data:
                return 403, {"error": TEXT_NO_PERSONAL_DATA}
            if report_id is not None:
                conversation_id = None
                allowed = self.store.report_has_personal_data(email, report_id)
            else:
                allowed = self.store.personal_data_confirmed(email, conversation_id)
            if not allowed:
                return 403, {"error": TEXT_NOT_CONFIRMED}
            try:
                codes = tools.name_codes(body.get("codes"))
            except ValueError:
                return 400, {"error": TEXT_BAD_CODES}
            found = tools.person_names(
                codes, aws=self._session_for(access, email)(PERSONAL_DATA),
                run_query=self.run_query, workgroup=self.config["pii_workgroup"],
            )
        except Exception as error:
            log(event="names_failed", user=email, error=type(error).__name__, code=loop.error_code(error))
            return 500, {"error": TEXT_NAMES_FAILED}
        where = {"report": report_id} if report_id is not None else {"conversation": conversation_id}
        log(event="names", user=email, asked=len(codes), found=len(found), **where)
        return 200, {"names": found}


def config_from_env(env=os.environ) -> dict:
    return {
        # The runtime is given REGION by Terraform; AWS_REGION is for running it by hand.
        "region": env.get("REGION") or env["AWS_REGION"],
        "model_id": env["MODEL_ID"],
        "general_role_arn": env["GENERAL_ROLE_ARN"],
        "pii_role_arn": env["PII_ROLE_ARN"],
        "general_workgroup": env["GENERAL_WORKGROUP"],
        "pii_workgroup": env["PII_WORKGROUP"],
        # Who may see what: Identity Center groups, or the user pool's own
        # groups when COGNITO_USER_POOL_ID is set (no Identity Center).
        "cognito_user_pool_id": env.get("COGNITO_USER_POOL_ID", ""),
        "group_lookup_role_arn": env.get("GROUP_LOOKUP_ROLE_ARN", ""),
        "identity_store_id": env.get("IDENTITY_STORE_ID", ""),
        "analysts_group_id": env["ANALYSTS_GROUP_ID"],
        "personal_data_group_id": env["PERSONAL_DATA_GROUP_ID"],
        "freshness_table": env.get("FRESHNESS_TABLE", "deliveries"),   # a winelake table every night merges
        "prompt_cache": env.get("PROMPT_CACHE", "1") == "1",
        "store_bucket": env["STORE_BUCKET"],
        "store_table": env["STORE_TABLE"],
        "retention_days": int(env.get("RETENTION_DAYS", store.RETENTION_DAYS)),
        # The cap per user and month, in US dollars (0: none), and the model's
        # prices per million tokens it is worked out with (usage.py).
        "user_monthly_limit_usd": float(env.get("USER_MONTHLY_LIMIT_USD", "0")),
        "model_prices": json.loads(env.get("MODEL_PRICES", "{}")),
    }


def build_agent(config: dict) -> Agent:
    import boto3
    from botocore.config import Config

    region = config["region"]
    # No retries inside boto3 for the model: loop.py waits and tells the
    # page, and a silent retry would use up the five requests a minute.
    bedrock = boto3.client("bedrock-runtime", region_name=region, config=Config(
        retries={"total_max_attempts": 1, "mode": "standard"}, read_timeout=600, connect_timeout=10,
    ))
    # The regional endpoint: the global one is in us-east-1, outside the SCP.
    sts = boto3.client("sts", region_name=region, endpoint_url=f"https://sts.{region}.amazonaws.com")
    if config["cognito_user_pool_id"]:
        lookup = CognitoGroupLookup(
            boto3.client("cognito-idp", region_name=region), config["cognito_user_pool_id"],
            config["analysts_group_id"], config["personal_data_group_id"],
        )
    else:
        lookup = GroupLookup(
            lookup_client_factory(sts, config["group_lookup_role_arn"], region),
            config["identity_store_id"], config["analysts_group_id"], config["personal_data_group_id"],
        )
    the_store = store.Store(
        s3=boto3.client("s3", region_name=region),
        dynamodb=boto3.client("dynamodb", region_name=region),
        bucket=config["store_bucket"], table=config["store_table"],
        retention_days=config["retention_days"], log=log,
    )
    return Agent(config=config, bedrock=bedrock, sts=sts, group_lookup=lookup, store=the_store)


def make_handler(agent: Agent):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "reports-agent"

        def log_message(self, *args) -> None:  # no access log: /ping every few seconds
            pass

        def _json(self, status: int, body: dict) -> None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _refuse(self, code: int, text: str) -> None:
            """A refusal the page can read (see the module docstring)."""
            self._json(200, {"error": text, "code": code})

        def do_GET(self) -> None:
            if self.path.split("?")[0] == "/ping":
                self._json(200, {"status": "Healthy", "time_of_last_update": int(time.time())})
            else:
                self._json(404, {"error": "not found"})

        def do_POST(self) -> None:
            if self.path.split("?")[0] != "/invocations":
                return self._json(404, {"error": "not found"})
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length < 0 or length > MAX_BODY:
                self.close_connection = True
                return self._refuse(413, TEXT_TOO_LONG)
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                return self._refuse(400, TEXT_FAILED)

            email = email_from_token(self.headers.get("Authorization"))
            if not email:
                return self._refuse(401, TEXT_NO_ACCESS)

            action = body.get("action", "chat")
            if action != "chat":
                status, answer = agent.action(email, body)
                return self._json(200, answer if status == 200 else {**answer, "code": status})
            message = body.get("message")
            if not isinstance(message, str) or not message.strip():
                return self._refuse(400, TEXT_EMPTY)
            if len(message) > MAX_MESSAGE_CHARS:
                return self._refuse(413, TEXT_TOO_LONG)

            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()

            gone = False

            def emit(event: dict) -> None:
                nonlocal gone
                if gone:
                    return
                data = b"data: " + json.dumps(event, ensure_ascii=False).encode("utf-8") + b"\n\n"
                try:
                    self.wfile.write(f"{len(data):X}\r\n".encode("ascii") + data + b"\r\n")
                    self.wfile.flush()
                except OSError:
                    gone = True  # the user closed the page; finish the turn quietly

            agent.chat(
                email=email,
                conversation_id=body.get("conversation_id") or self.headers.get(SESSION_HEADER) or "",
                message=message.strip(),
                emit=emit,
            )
            try:
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            except OSError:
                pass

    return Handler


def main() -> None:
    agent = build_agent(config_from_env())
    prompt.fixed_text()  # fail at start, not on the first question, if a file is missing
    server = ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", "8080"))), make_handler(agent))
    server.daemon_threads = True
    log(event="started", model=agent.config["model_id"], prompt_chars=len(prompt.fixed_text()))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
