import datetime as dt
import json

import pytest

import store

ALICE = "dimitar@winelake.example"
BOB = "boris@winelake.example"
NOW = dt.datetime(2026, 11, 15, 9, 30, tzinfo=dt.timezone.utc)


class ClientError(Exception):
    """Shaped like botocore's: the code is in .response["Error"]["Code"]."""

    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class FakeS3:
    """A versioned bucket: every put is a new version, a plain delete only
    adds a delete marker, list_object_versions pages through both."""

    def __init__(self, page_size=2):
        self.versions = []  # dicts: Key, VersionId, Body, IsDeleteMarker, ContentType
        self.page_size = page_size
        self._next = 0

    def _new_id(self):
        self._next += 1
        return f"v{self._next}"

    def put_object(self, *, Bucket, Key, Body, ContentType=None, **_):
        self.versions.append({"Key": Key, "VersionId": self._new_id(), "Body": Body,
                              "IsDeleteMarker": False, "ContentType": ContentType})
        return {}

    def get_object(self, *, Bucket, Key):
        mine = [v for v in self.versions if v["Key"] == Key]
        if not mine or mine[-1]["IsDeleteMarker"]:
            raise ClientError("NoSuchKey")
        body = mine[-1]["Body"]

        class Stream:
            def read(self):
                return body

        return {"Body": Stream()}

    def delete_object(self, *, Bucket, Key):
        self.versions.append({"Key": Key, "VersionId": self._new_id(), "Body": None, "IsDeleteMarker": True})
        return {}

    def list_object_versions(self, *, Bucket, Prefix, KeyMarker=None, VersionIdMarker=None):
        matching = [v for v in self.versions if v["Key"].startswith(Prefix)]
        start = 0
        if VersionIdMarker:
            start = next(i for i, v in enumerate(matching) if v["VersionId"] == VersionIdMarker) + 1
        page = matching[start:start + self.page_size]
        truncated = start + self.page_size < len(matching)
        answer = {
            "Versions": [{"Key": v["Key"], "VersionId": v["VersionId"]} for v in page if not v["IsDeleteMarker"]],
            "DeleteMarkers": [{"Key": v["Key"], "VersionId": v["VersionId"]} for v in page if v["IsDeleteMarker"]],
            "IsTruncated": truncated,
        }
        if truncated:
            answer["NextKeyMarker"] = page[-1]["Key"]
            answer["NextVersionIdMarker"] = page[-1]["VersionId"]
        return answer

    def delete_objects(self, *, Bucket, Delete):
        gone = {(o["Key"], o["VersionId"]) for o in Delete["Objects"]}
        self.versions = [v for v in self.versions if (v["Key"], v["VersionId"]) not in gone]
        return {"Deleted": [{"Key": k, "VersionId": i} for k, i in gone]}

    def keys(self, prefix=""):
        return [v["Key"] for v in self.versions if v["Key"].startswith(prefix)]


class FakeDynamo:
    """The item calls the store makes, on one table keyed by (user, item)."""

    def __init__(self):
        self.items = {}

    def put_item(self, *, TableName, Item):
        self.items[(Item["user"]["S"], Item["item"]["S"])] = Item
        return {}

    def get_item(self, *, TableName, Key, ConsistentRead=False):
        item = self.items.get((Key["user"]["S"], Key["item"]["S"]))
        return {"Item": item} if item else {}

    def delete_item(self, *, TableName, Key):
        self.items.pop((Key["user"]["S"], Key["item"]["S"]), None)
        return {}

    def update_item(self, *, TableName, Key, UpdateExpression, ExpressionAttributeValues):
        """SET name = :value, ... ADD name :value, ... as the store writes it."""
        import re
        item = self.items.setdefault((Key["user"]["S"], Key["item"]["S"]), dict(Key))
        sets, adds = re.fullmatch(r"SET (.*?) ADD (.*)", UpdateExpression).groups()
        for part in sets.split(", "):
            name, value = part.split(" = ")
            item[name] = ExpressionAttributeValues[value]
        for part in adds.split(", "):
            name, value = part.split(" ")
            item[name] = {"N": str(int(item.get(name, {"N": "0"})["N"]) + int(ExpressionAttributeValues[value]["N"]))}
        return {}

    def query(self, *, TableName, KeyConditionExpression, ExpressionAttributeValues, ExclusiveStartKey=None, **_):
        user = ExpressionAttributeValues[":u"]["S"]
        return {"Items": [item for (u, _), item in sorted(self.items.items()) if u == user]}


def make(now=NOW, logs=None):
    s3, dynamo = FakeS3(), FakeDynamo()
    clock = {"now": now}
    the_store = store.Store(s3=s3, dynamodb=dynamo, bucket="winelake-dev-reports",
                            table="winelake-dev-reports", now=lambda: clock["now"],
                            log=(lambda **fields: logs.append(fields)) if logs is not None else None)
    return the_store, s3, dynamo, clock


def a_report(**extra):
    report = {
        "title": "Продажби по месеци, 2026 г.",
        "html": "<h1>Продажби</h1><p>Общо {{money:1234.5}}</p>",
        "charts": [{"id": "m", "spec": {"mark": "bar", "data": {"values": [{"m": 1, "v": 2}]}}}],
        "data": [{"name": "Продажби", "columns": ["месец", "сума"], "rows": [["2026-01", 2]]}],
        "data_as_of": "2026-11-14",
        "created_by": ALICE,
        "created_at": "2026-11-15T09:30:00+00:00",
        "personal_data": False,
    }
    report.update(extra)
    return report


def user_says(text):
    return {"role": "user", "content": [{"text": text}]}


def assistant_says(text):
    return {"role": "assistant", "content": [{"text": text}]}


# --- the four the plan names ---------------------------------------------------

def test_user_cannot_open_other_users_report():
    the_store, s3, dynamo, _ = make()
    saved = the_store.save_report(ALICE, "conv-0001", a_report())

    with pytest.raises(store.NotFound):
        the_store.open(BOB, "report", saved["id"])
    with pytest.raises(store.NotFound):
        the_store.delete(BOB, "report", saved["id"])
    assert the_store.list(BOB) == {"conversations": [], "reports": []}
    # Alice still has it, untouched by Bob's delete.
    assert the_store.open(ALICE, "report", saved["id"])["title"] == "Продажби по месеци, 2026 г."
    # The object lives under Alice's own prefix, which is not her e-mail.
    (key,) = s3.keys()
    assert key.startswith(the_store.user_prefix(ALICE)) and ALICE not in key
    assert the_store.user_prefix(ALICE) != the_store.user_prefix(BOB)


def test_delete_removes_all_versions_and_index():
    the_store, s3, dynamo, _ = make()
    messages = [user_says("Колко продадохме?"), assistant_says("1 234,50 €")]
    the_store.save_conversation(ALICE, "conv-0001", messages)
    messages += [user_says("А през октомври?"), assistant_says("500,00 €")]
    the_store.save_conversation(ALICE, "conv-0001", messages)
    messages += [user_says("Благодаря"), assistant_says("Моля.")]
    the_store.save_conversation(ALICE, "conv-0001", messages)
    report = the_store.save_report(ALICE, "conv-0001", a_report())
    # Something deleted the object the plain way once: a delete marker on top.
    conversation_key = the_store.conversation_key(ALICE, "conv-0001")
    s3.delete_object(Bucket="winelake-dev-reports", Key=conversation_key)
    s3.put_object(Bucket="winelake-dev-reports", Key=conversation_key, Body=b"{}")
    assert len(s3.keys(conversation_key)) == 5  # three saves, a marker, one more

    the_store.delete(ALICE, "conversation", "conv-0001")
    assert s3.keys(conversation_key) == []
    assert ("dimitar@winelake.example", "c#conv-0001") not in dynamo.items
    # The report made in it is its own item and stays until deleted itself.
    assert the_store.list(ALICE)["reports"][0]["id"] == report["id"]

    the_store.delete(ALICE, "report", report["id"])
    assert s3.keys() == []
    assert dynamo.items == {}
    with pytest.raises(store.NotFound):
        the_store.open(ALICE, "report", report["id"])


def test_pii_report_saved_without_names():
    the_store, s3, _, _ = make()
    report = a_report(
        html="<p>Най-много грозде предаде [[контрагент:1234]].</p>",
        personal_data=True,
        # Whatever else rides along (a page that filled in names, say) is not kept.
        names={"1234": "Иван Петров"},
        resolved_html="<p>Най-много грозде предаде Иван Петров.</p>",
    )
    saved = the_store.save_report(ALICE, "conv-0001", report)

    body = s3.versions[0]["Body"].decode("utf-8")
    assert "Иван Петров" not in body
    assert "[[контрагент:1234]]" in body
    opened = the_store.open(ALICE, "report", saved["id"])
    assert set(opened) == set(store.REPORT_FIELDS) | {"id", "expires_on", "expiring_soon"}
    assert opened["personal_data"] is True


def test_export_logged_never_refused():
    logs = []
    the_store, *_ = make(logs=logs)
    # Known report, unknown report, someone else's id, nonsense format: all logged, none refused.
    saved = the_store.save_report(ALICE, "conv-0001", a_report())
    the_store.log_export(ALICE, saved["id"], "csv")
    the_store.log_export(BOB, saved["id"], "pdf")
    the_store.log_export(ALICE, None, "x" * 500)
    assert [entry["event"] for entry in logs] == ["export"] * 3
    assert logs[0] == {"event": "export", "user": ALICE, "report": saved["id"], "format": "csv"}
    assert len(logs[2]["format"]) <= 20


# --- the rest of what the page relies on ---------------------------------------

def test_list_is_newest_first_with_title_expiry_and_report_flag():
    the_store, _, _, clock = make()
    the_store.save_conversation(ALICE, "conv-old", [user_says("Колко   клиента\nимаме?"), assistant_says("12")])
    clock["now"] = NOW + dt.timedelta(hours=2)
    the_store.save_conversation(ALICE, "conv-new", [user_says("Направи справка за продажбите по месеци за 2026 година, с графика и таблица по клиенти"), assistant_says("Готово.")], made_report=True)

    listed = the_store.list(ALICE)
    assert [c["id"] for c in listed["conversations"]] == ["conv-new", "conv-old"]
    old = listed["conversations"][1]
    assert old["title"] == "Колко клиента имаме?"
    assert old["has_report"] is False
    assert old["last_message_at"] == "2026-11-15T09:30:00+00:00"
    assert old["expires_on"] == "2027-11-15" and old["expiring_soon"] is False
    new = listed["conversations"][0]
    assert new["has_report"] is True
    assert len(new["title"]) <= store.TITLE_CHARS + 1 and new["title"].endswith("…")


def test_every_message_pushes_expiry_forward_and_keeps_title():
    the_store, _, dynamo, clock = make()
    the_store.save_conversation(ALICE, "conv-0001", [user_says("Първи въпрос"), assistant_says("а")], made_report=True)
    clock["now"] = NOW + dt.timedelta(days=100)
    the_store.save_conversation(ALICE, "conv-0001", [user_says("Първи въпрос"), assistant_says("а"),
                                                     user_says("Втори"), assistant_says("б")])
    (item,) = the_store.list(ALICE)["conversations"]
    assert item["title"] == "Първи въпрос"
    assert item["has_report"] is True  # once a report, always marked
    assert item["expires_on"] == "2028-02-23"  # 365 days after the last message
    row = dynamo.items[(ALICE, "c#conv-0001")]
    assert int(row["expires_at"]["N"]) == int((NOW + dt.timedelta(days=465)).timestamp())


def test_expired_items_are_hidden_before_the_ttl_removes_them():
    the_store, _, _, clock = make()
    the_store.save_conversation(ALICE, "conv-0001", [user_says("Въпрос"), assistant_says("Отговор")])
    saved = the_store.save_report(ALICE, "conv-0001", a_report())

    clock["now"] = NOW + dt.timedelta(days=340)
    listed = the_store.list(ALICE)
    assert listed["reports"][0]["expiring_soon"] is True
    assert listed["conversations"][0]["expiring_soon"] is True

    # DynamoDB TTL deletes within days, not to the second: past its date an item is gone for the user.
    clock["now"] = NOW + dt.timedelta(days=366)
    assert the_store.list(ALICE) == {"conversations": [], "reports": []}
    with pytest.raises(store.NotFound):
        the_store.open(ALICE, "report", saved["id"])
    with pytest.raises(store.NotFound):
        the_store.open(ALICE, "conversation", "conv-0001")
    assert the_store.load_messages(ALICE, "conv-0001") == []


def test_open_conversation_gives_the_page_what_was_said():
    the_store, *_ = make()
    saved = the_store.save_report(ALICE, "conv-0001", a_report())
    messages = [
        user_says("Направи справка"),
        {"role": "assistant", "content": [
            {"text": "Събирам числата."},
            {"toolUse": {"toolUseId": "t1", "name": "run_query", "input": {"sql": "SELECT 1"}}},
        ]},
        {"role": "user", "content": [{"toolResult": {"toolUseId": "t1", "content": [{"text": "{}"}]}}]},
        {"role": "assistant", "content": [{"toolUse": {"toolUseId": "t2", "name": "make_report",
                                                       "input": {"title": "Продажби", "report_id": saved["id"]}}}]},
        {"role": "user", "content": [{"toolResult": {"toolUseId": "t2", "content": [{"text": "ok"}]}}]},
        assistant_says("Справката показва продажбите."),
    ]
    the_store.save_conversation(ALICE, "conv-0001", messages, made_report=True)

    opened = the_store.open(ALICE, "conversation", "conv-0001")
    assert opened["id"] == "conv-0001" and opened["title"] == "Направи справка"
    assert opened["messages"] == [
        {"role": "user", "text": "Направи справка"},
        {"role": "assistant", "text": "Събирам числата.\n\nСправката показва продажбите.",
         "reports": [{"id": saved["id"], "title": "Продажби"}]},
    ]
    # The model gets back exactly what was saved.
    assert the_store.load_messages(ALICE, "conv-0001") == messages


def test_bad_ids_are_not_found_not_errors():
    the_store, *_ = make()
    for kind, item_id in [("report", "../other/x"), ("conversation", ""), ("report", None), ("folder", "abc12345")]:
        with pytest.raises(store.NotFound):
            the_store.open(ALICE, kind, item_id)
    assert store.valid_id("0f3c9a2e-5d1b-4c8e-9a7f-1b2c3d4e5f60")
    assert not store.valid_id("short") and not store.valid_id("a/b" * 10) and not store.valid_id(None)


def test_saved_report_is_stored_whole_and_comes_back_the_same():
    the_store, s3, _, _ = make()
    saved = the_store.save_report(ALICE, "conv-0001", a_report())
    assert store.valid_id(saved["id"]) and saved["expires_on"] == "2027-11-15"
    stored = json.loads(s3.versions[0]["Body"])
    assert stored == {k: v for k, v in a_report().items()}
    assert s3.versions[0]["ContentType"] == "application/json"
    opened = the_store.open(ALICE, "report", saved["id"])
    assert opened["html"] == a_report()["html"] and opened["charts"] == a_report()["charts"]
    assert opened["id"] == saved["id"] and opened["expiring_soon"] is False


# --- personal data: the request and the confirmation ---------------------------

def test_personal_data_is_confirmed_only_after_a_request_and_only_there():
    the_store, _, dynamo, clock = make()
    conversation, other = "c" * 40, "d" * 40
    reason = "списък на лозарите за октомври 2026 г."

    assert not the_store.personal_data_confirmed(ALICE, conversation)
    with pytest.raises(store.NotFound):
        the_store.confirm_personal_data(ALICE, conversation)  # nothing was asked

    the_store.request_personal_data(ALICE, conversation, reason)
    assert not the_store.personal_data_confirmed(ALICE, conversation)  # asked is not confirmed
    assert the_store.confirm_personal_data(ALICE, conversation) == reason
    assert the_store.personal_data_confirmed(ALICE, conversation)

    # Per conversation and per user; a strange id is simply not confirmed.
    assert not the_store.personal_data_confirmed(ALICE, other)
    assert not the_store.personal_data_confirmed(BOB, conversation)
    assert not the_store.personal_data_confirmed(ALICE, "../x")
    with pytest.raises(store.NotFound):
        the_store.confirm_personal_data(BOB, conversation)

    # The row is not a conversation or a report: the lists do not show it.
    assert the_store.list(ALICE) == {"conversations": [], "reports": []}

    # It ends with the conversation's year, like everything else.
    clock["now"] = NOW + dt.timedelta(days=366)
    assert not the_store.personal_data_confirmed(ALICE, conversation)


def test_report_has_personal_data_only_for_its_owner():
    the_store, *_ = make()
    with_names = the_store.save_report(ALICE, None, a_report(personal_data=True))
    without = the_store.save_report(ALICE, None, a_report())
    assert the_store.report_has_personal_data(ALICE, with_names["id"])
    assert not the_store.report_has_personal_data(ALICE, without["id"])
    assert not the_store.report_has_personal_data(BOB, with_names["id"])
    assert not the_store.report_has_personal_data(ALICE, None)
