"""Where conversations and saved reports live (docs/project plan, Task 5).

Two places, one per job:

  * the bucket `winelake-<env>-reports` holds the content: one JSON object
    per conversation (the messages as the model sees them) and one per report
    (the finished page). Keys are `users/<user key>/conversations/<id>.json`
    and `users/<user key>/reports/<id>.json`, where the user key is a hash of
    the e-mail: S3 access logs record keys, and they need not record who.
  * the DynamoDB table `winelake-<env>-reports` is the index: one row per
    conversation (`c#<id>`) and per report (`r#<id>`), under the user's
    e-mail. `list` reads only the index. A third kind of row, `p#<id>`,
    says that the agent asked for personal data in conversation <id>, with
    what reason, and whether the user confirmed it (Task 7). A fourth,
    `u#<year-month>`, adds up the tokens the user's questions cost the model
    in that month (usage.py, #127).

A user reaches only their own: every lookup starts from the e-mail in their
token, the row key and the object key are built from it, and an id that is
not theirs is simply not found.

Everything is kept one year (a decision of the team): a conversation 365 days after
its last message, a report 365 days after it was made. DynamoDB TTL removes
the row (`expires_at`); the bucket's lifecycle removes the object 365 days
after it was last written, with old versions and delete markers a day later.
TTL works within days, not to the second, so an item past its date is
treated as gone here already.

Deleting is for good: every version of the object and every delete marker,
then the row. A plain DeleteObject on a versioned bucket would only hide it.
"""

import datetime as dt
import hashlib
import json
import re
import uuid

RETENTION_DAYS = 365
EXPIRING_SOON_DAYS = 30
TITLE_CHARS = 80

# What a saved report is. Anything else that comes along is dropped, so a
# report can never carry names filled in for one viewer (Task 7: the page
# resolves the [[контрагент:…]] markers when it shows them, never the store).
REPORT_FIELDS = ("title", "html", "charts", "data", "data_as_of", "created_by", "created_at", "personal_data")

KINDS = {"conversation": "c#", "report": "r#"}
PERSONAL = "p#"  # the personal-data request of a conversation; not something the page lists or opens
USAGE = "u#"  # the user's model tokens in one calendar month
LIMIT = "limit"  # a monthly limit set by hand for this one user (usage.py)
USAGE_COUNTERS = ("model_calls", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
REASON_CHARS = 500
_ID = re.compile(r"^[A-Za-z0-9_-]{8,100}$")


class NotFound(Exception):
    """No such item for this user: never existed, someone else's, expired or deleted."""


def valid_id(value) -> bool:
    return isinstance(value, str) and bool(_ID.match(value))


def _code(error: Exception) -> str | None:
    response = getattr(error, "response", None)
    return (response.get("Error") or {}).get("Code") if isinstance(response, dict) else None


def make_title(text: str) -> str:
    """The first question, on one line, cut at a word."""
    title = " ".join(text.split())
    if len(title) <= TITLE_CHARS:
        return title
    cut = title[:TITLE_CHARS].rsplit(" ", 1)[0] or title[:TITLE_CHARS]
    return cut.rstrip(" ,.;:") + "…"


class Store:
    """`s3` and `dynamodb` are boto3 clients (low-level, so the tests can pass
    fakes and nothing here needs boto3 itself)."""

    def __init__(self, *, s3, dynamodb, bucket: str, table: str, retention_days: int = RETENTION_DAYS,
                 now=None, log=None):
        self.s3 = s3
        self.db = dynamodb
        self.bucket = bucket
        self.table = table
        self.retention = dt.timedelta(days=retention_days)
        self.now = now or (lambda: dt.datetime.now(dt.timezone.utc))
        self.log = log or (lambda **fields: None)

    # --- keys ----------------------------------------------------------------

    @staticmethod
    def user_prefix(email: str) -> str:
        return f"users/{hashlib.sha256(email.encode('utf-8')).hexdigest()[:32]}/"

    def conversation_key(self, email: str, conversation_id: str) -> str:
        return f"{self.user_prefix(email)}conversations/{conversation_id}.json"

    def report_key(self, email: str, report_id: str) -> str:
        return f"{self.user_prefix(email)}reports/{report_id}.json"

    def _object_key(self, email: str, kind: str, item_id: str) -> str:
        return self.conversation_key(email, item_id) if kind == "conversation" else self.report_key(email, item_id)

    @staticmethod
    def _row_key(email: str, kind: str, item_id: str) -> dict:
        return {"user": {"S": email}, "item": {"S": KINDS[kind] + item_id}}

    # --- small helpers -------------------------------------------------------

    def _put_json(self, key: str, value) -> None:
        self.s3.put_object(Bucket=self.bucket, Key=key, ContentType="application/json",
                           Body=json.dumps(value, ensure_ascii=False).encode("utf-8"))

    def _get_json(self, key: str):
        try:
            body = self.s3.get_object(Bucket=self.bucket, Key=key)["Body"].read()
        except Exception as error:
            if _code(error) in ("NoSuchKey", "404"):
                raise NotFound(key) from error
            raise
        return json.loads(body)

    def _row(self, email: str, kind: str, item_id: str) -> dict:
        """The live index row, or NotFound."""
        if kind not in KINDS or not valid_id(item_id):
            raise NotFound(item_id)
        row = self.db.get_item(TableName=self.table, Key=self._row_key(email, kind, item_id),
                               ConsistentRead=True).get("Item")
        if not row or self._expired(row):
            raise NotFound(item_id)
        return row

    def _expired(self, row: dict) -> bool:
        return int(row["expires_at"]["N"]) <= self.now().timestamp()

    def _expiry(self, row: dict) -> dict:
        expires = dt.datetime.fromtimestamp(int(row["expires_at"]["N"]), dt.timezone.utc)
        return {
            "expires_on": expires.date().isoformat(),
            "expiring_soon": expires - self.now() <= dt.timedelta(days=EXPIRING_SOON_DAYS),
        }

    # --- conversations -------------------------------------------------------

    def load_messages(self, email: str, conversation_id: str) -> list[dict]:
        """The conversation as the model last saw it; empty if it is new (or gone)."""
        try:
            self._row(email, "conversation", conversation_id)
            return self._get_json(self.conversation_key(email, conversation_id))["messages"]
        except NotFound:
            return []

    def save_conversation(self, email: str, conversation_id: str, messages: list[dict],
                          made_report: bool = False) -> None:
        """After every answer: the whole conversation, and its row with the
        expiry pushed a year past now. The content first: a row never points
        at nothing."""
        if not valid_id(conversation_id):
            raise ValueError("conversation id")
        now = self.now()
        self._put_json(self.conversation_key(email, conversation_id), {"messages": messages})

        old = self.db.get_item(TableName=self.table, Key=self._row_key(email, "conversation", conversation_id),
                               ConsistentRead=True).get("Item")
        if old and self._expired(old):
            old = None
        first = next((m for m in messages if m["role"] == "user" and "text" in m["content"][0]), None)
        title = old["title"]["S"] if old else make_title(first["content"][0]["text"] if first else "")
        item = {
            **self._row_key(email, "conversation", conversation_id),
            "kind": {"S": "conversation"},
            "title": {"S": title},
            "created_at": old["created_at"] if old else {"S": now.isoformat(timespec="seconds")},
            "updated_at": {"S": now.isoformat(timespec="seconds")},
            "has_report": {"BOOL": made_report or bool(old and old["has_report"]["BOOL"])},
            "expires_at": {"N": str(int((now + self.retention).timestamp()))},
        }
        self.db.put_item(TableName=self.table, Item=item)

    # --- reports -------------------------------------------------------------

    def save_report(self, email: str, conversation_id: str | None, report: dict) -> dict:
        """Saves a finished report as it is. Returns its id and expiry."""
        report_id = uuid.uuid4().hex
        now = self.now()
        self._put_json(self.report_key(email, report_id), {k: report.get(k) for k in REPORT_FIELDS})
        item = {
            **self._row_key(email, "report", report_id),
            "kind": {"S": "report"},
            "title": {"S": report["title"]},
            "created_at": {"S": now.isoformat(timespec="seconds")},
            "personal_data": {"BOOL": bool(report.get("personal_data"))},
            "expires_at": {"N": str(int((now + self.retention).timestamp()))},
        }
        if report.get("data_as_of"):
            item["data_as_of"] = {"S": report["data_as_of"]}
        if conversation_id:
            item["conversation_id"] = {"S": conversation_id}
        self.db.put_item(TableName=self.table, Item=item)
        return {"id": report_id, **self._expiry(item)}

    # --- personal data ---------------------------------------------------------

    def _personal_key(self, email: str, conversation_id: str) -> dict:
        if not valid_id(conversation_id):
            raise NotFound(conversation_id)
        return {"user": {"S": email}, "item": {"S": PERSONAL + conversation_id}}

    def _personal_row(self, email: str, conversation_id: str) -> dict:
        row = self.db.get_item(TableName=self.table, Key=self._personal_key(email, conversation_id),
                               ConsistentRead=True).get("Item")
        if not row or self._expired(row):
            raise NotFound(conversation_id)
        return row

    def request_personal_data(self, email: str, conversation_id: str, reason: str) -> None:
        """The agent asked for names in this conversation. Kept so that a
        confirmation can only answer a question that was really asked, and is
        recorded with the reason the user was shown."""
        now = self.now()
        self.db.put_item(TableName=self.table, Item={
            **self._personal_key(email, conversation_id),
            "kind": {"S": "personal_data"},
            "reason": {"S": reason[:REASON_CHARS]},
            "requested_at": {"S": now.isoformat(timespec="seconds")},
            "expires_at": {"N": str(int((now + self.retention).timestamp()))},
        })

    def confirm_personal_data(self, email: str, conversation_id: str) -> str:
        """The user said yes. Returns the reason that was asked; NotFound if
        nothing was asked in this conversation."""
        row = self._personal_row(email, conversation_id)
        if "confirmed_at" not in row:
            row = {**row, "confirmed_at": {"S": self.now().isoformat(timespec="seconds")}}
            self.db.put_item(TableName=self.table, Item=row)
        return row["reason"]["S"]

    def personal_data_confirmed(self, email: str, conversation_id: str) -> bool:
        try:
            return "confirmed_at" in self._personal_row(email, conversation_id)
        except NotFound:
            return False

    def report_has_personal_data(self, email: str, report_id) -> bool:
        """Was this report of the user's made in a confirmed conversation?"""
        try:
            return self._row(email, "report", report_id)["personal_data"]["BOOL"]
        except NotFound:
            return False

    # --- usage -----------------------------------------------------------------

    def add_usage(self, email: str, month: str, counts: dict) -> None:
        """Adds one answer's token counts to the user's month. An atomic ADD:
        two answers finishing at once in two containers both count."""
        names = [name for name in USAGE_COUNTERS if int(counts.get(name, 0) or 0)]
        if not names:
            return
        values = {f":{name}": {"N": str(int(counts[name]))} for name in names}
        values[":kind"] = {"S": "usage"}
        values[":expires"] = {"N": str(int((self.now() + self.retention).timestamp()))}
        self.db.update_item(
            TableName=self.table,
            Key={"user": {"S": email}, "item": {"S": USAGE + month}},
            UpdateExpression="SET kind = :kind, expires_at = :expires ADD "
                             + ", ".join(f"{name} :{name}" for name in names),
            ExpressionAttributeValues=values,
        )

    def user_limit(self, email: str) -> float | None:
        """The monthly limit an administrator set by hand for this user, in
        US dollars; None when there is none and the common limit applies. A
        row that cannot be read as a number counts as none."""
        row = self.db.get_item(TableName=self.table, Key={"user": {"S": email}, "item": {"S": LIMIT}},
                               ConsistentRead=True).get("Item") or {}
        try:
            value = float(row["monthly_limit_usd"]["N"])
        except (KeyError, TypeError, ValueError):
            return None
        return value if value >= 0 else None

    def usage(self, email: str, month: str) -> dict:
        """The user's counters for a month; zeros if there are none yet."""
        row = self.db.get_item(TableName=self.table, Key={"user": {"S": email}, "item": {"S": USAGE + month}},
                               ConsistentRead=True).get("Item") or {}
        return {name: int((row.get(name) or {}).get("N", 0)) for name in USAGE_COUNTERS}

    # --- the page's actions --------------------------------------------------

    def list(self, email: str) -> dict:
        """The user's conversations and reports, newest first, from the index only."""
        rows, start = [], None
        while True:
            kwargs = {"ExclusiveStartKey": start} if start else {}
            page = self.db.query(TableName=self.table, KeyConditionExpression="#u = :u",
                                 ExpressionAttributeNames={"#u": "user"},
                                 ExpressionAttributeValues={":u": {"S": email}}, **kwargs)
            rows += page.get("Items", [])
            start = page.get("LastEvaluatedKey")
            if not start:
                break

        conversations, reports = [], []
        for row in rows:
            kind = (row.get("kind") or {}).get("S")  # a row written by hand may have none
            if kind not in KINDS or self._expired(row):  # a personal-data row is not something to list
                continue
            entry = {"id": row["item"]["S"][2:], "title": row["title"]["S"], **self._expiry(row)}
            if kind == "conversation":
                entry.update(last_message_at=row["updated_at"]["S"], has_report=row["has_report"]["BOOL"])
                conversations.append(entry)
            elif kind == "report":
                entry.update(created_at=row["created_at"]["S"],
                             data_as_of=(row.get("data_as_of") or {}).get("S"),
                             conversation_id=(row.get("conversation_id") or {}).get("S"),
                             personal_data=row["personal_data"]["BOOL"])
                reports.append(entry)
        conversations.sort(key=lambda c: c["last_message_at"], reverse=True)
        reports.sort(key=lambda r: r["created_at"], reverse=True)
        return {"conversations": conversations, "reports": reports}

    def open(self, email: str, kind: str, item_id: str) -> dict:
        row = self._row(email, kind, item_id)
        content = self._get_json(self._object_key(email, kind, item_id))
        if kind == "report":
            return {**{k: content.get(k) for k in REPORT_FIELDS}, "id": item_id, **self._expiry(row)}
        return {
            "id": item_id,
            "title": row["title"]["S"],
            "last_message_at": row["updated_at"]["S"],
            "has_report": row["has_report"]["BOOL"],
            **self._expiry(row),
            "messages": page_messages(content["messages"]),
        }

    def delete(self, email: str, kind: str, item_id: str) -> None:
        """Every version and delete marker of the object, then the row. If the
        row is already gone (expired), the object is still removed."""
        if kind not in KINDS or not valid_id(item_id):
            raise NotFound(item_id)
        key = self._object_key(email, kind, item_id)
        row = self.db.get_item(TableName=self.table, Key=self._row_key(email, kind, item_id),
                               ConsistentRead=True).get("Item")
        removed = self._delete_all_versions(key)
        if kind == "conversation":
            # Its personal-data confirmation goes with it, also when the
            # conversation itself was never saved (asked, then closed).
            self.db.delete_item(TableName=self.table, Key=self._personal_key(email, item_id))
        if not row and not removed:
            raise NotFound(item_id)
        self.db.delete_item(TableName=self.table, Key=self._row_key(email, kind, item_id))
        self.log(event="deleted", user=email, kind=kind, id=item_id, versions=removed)

    def _delete_all_versions(self, key: str) -> int:
        found, markers = [], {}
        while True:
            page = self.s3.list_object_versions(Bucket=self.bucket, Prefix=key, **markers)
            for entry in page.get("Versions", []) + page.get("DeleteMarkers", []):
                if entry["Key"] == key:  # the prefix would also match a longer key
                    found.append({"Key": key, "VersionId": entry["VersionId"]})
            if not page.get("IsTruncated"):
                break
            markers = {"KeyMarker": page["NextKeyMarker"], "VersionIdMarker": page["NextVersionIdMarker"]}
        for start in range(0, len(found), 1000):
            answer = self.s3.delete_objects(Bucket=self.bucket,
                                            Delete={"Objects": found[start:start + 1000], "Quiet": True})
            if answer.get("Errors"):
                raise RuntimeError(f"S3 did not delete {len(answer['Errors'])} versions of {key}")
        return len(found)

    def log_export(self, email: str, report_id, export_format) -> None:
        """One line per print or download (CSV, Excel). Never refuses: the page has
        the report already, this only records that it left."""
        self.log(event="export", user=email, report=report_id if valid_id(report_id) else None,
                 format=str(export_format)[:20])


# The tools whose call leaves a saved report behind (tools.py).
REPORT_TOOLS = ("make_report", "trace_batch", "work_card", "work_cards_on")


def page_messages(messages: list[dict]) -> list[dict]:
    """What the page shows of a conversation: the questions, the answers and
    the reports made, without the queries and their results."""
    shown: list[dict] = []
    for message in messages:
        if message["role"] == "user":
            texts = [block["text"] for block in message["content"] if "text" in block]
            if texts:
                shown.append({"role": "user", "text": "\n\n".join(texts)})
            continue
        if not shown or shown[-1]["role"] != "assistant":
            shown.append({"role": "assistant", "text": ""})
        current = shown[-1]
        for block in message["content"]:
            if block.get("text"):
                current["text"] = f"{current['text']}\n\n{block['text']}" if current["text"] else block["text"]
            tool = block.get("toolUse")
            if tool and tool["name"] in REPORT_TOOLS and valid_id(tool["input"].get("report_id")):
                current.setdefault("reports", []).append(
                    {"id": tool["input"]["report_id"], "title": tool["input"].get("title", "")})
    return shown
