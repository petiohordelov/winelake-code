"""Tests for the watchdog handler -- no AWS access needed.

FakeS3Client and FakeSNSClient stand in for boto3's real clients: each
implements only the one method the handler actually calls, and returns
canned answers (or just records what it was called with) instead of
talking to AWS.
"""

from handler import export_has_arrived, notify_missing_export, notify_unscanned_export, scan_status


class FakeS3Client:
    """Minimal stand-in for boto3's S3 client.

    `objects` maps "bucket/key" -> size in bytes. list_objects_v2 returns
    the matching keys the way the real S3 API does (each with a Size), or
    no Contents at all when nothing under the prefix exists -- there is no
    separate "not found" error for a list call, unlike head_object's 404.
    """

    def __init__(self, objects: dict[str, int], tags: dict[str, dict[str, str]] | None = None):
        self.objects = objects
        self.tags = tags or {}   # "bucket/key" -> {tag: value}

    def get_object_tagging(self, Bucket: str, Key: str):
        tags = self.tags.get(f"{Bucket}/{Key}", {})
        return {"TagSet": [{"Key": k, "Value": v} for k, v in tags.items()]}

    def list_objects_v2(self, Bucket: str, Prefix: str):
        matches = [
            {"Key": key, "Size": size}
            for full_key, size in self.objects.items()
            for bucket, _, key in [full_key.partition("/")]
            if bucket == Bucket and key.startswith(Prefix)
        ]
        return {"Contents": matches} if matches else {}


class FakeSNSClient:
    """Minimal stand-in for boto3's SNS client -- records what was published
    instead of sending anything, so a test can inspect it afterwards."""

    def __init__(self):
        self.published = []

    def publish(self, **kwargs):
        self.published.append(kwargs)


def test_returns_true_when_export_exists_and_is_non_empty():
    s3 = FakeS3Client({"my-bucket/incoming/dt=2026-09-28/export.zip": 12345})

    assert export_has_arrived(s3, "my-bucket", "2026-09-28") is True


def test_returns_false_when_export_is_missing():
    s3 = FakeS3Client({})

    assert export_has_arrived(s3, "my-bucket", "2026-09-28") is False


def test_returns_false_when_export_is_zero_bytes():
    s3 = FakeS3Client({"my-bucket/incoming/dt=2026-09-28/export.zip": 0})

    assert export_has_arrived(s3, "my-bucket", "2026-09-28") is False


def test_publishes_bulgarian_message_with_display_date():
    sns = FakeSNSClient()

    notify_missing_export(sns, "arn:aws:sns:eu-central-1:123456:delivery", "2026-07-15")

    assert len(sns.published) == 1
    call = sns.published[0]
    assert call["TopicArn"] == "arn:aws:sns:eu-central-1:123456:delivery"
    assert "15.07.2026" in call["Message"]
    assert "не е получен" in call["Message"]


KEY = "my-bucket/incoming/dt=2026-09-28/export.zip"


def test_scan_status_is_the_guardduty_tag():
    s3 = FakeS3Client({KEY: 1}, {KEY: {"other": "x", "GuardDutyMalwareScanStatus": "NO_THREATS_FOUND"}})

    assert scan_status(s3, "my-bucket", "2026-09-28") == "NO_THREATS_FOUND"


def test_scan_status_is_none_without_the_tag():
    s3 = FakeS3Client({KEY: 1}, {KEY: {"other": "x"}})

    assert scan_status(s3, "my-bucket", "2026-09-28") is None


def test_unscanned_mail_goes_to_the_given_topic_and_names_only_the_date():
    sns = FakeSNSClient()

    notify_unscanned_export(sns, "arn:aws:sns:eu-central-1:123456:pipeline", "2026-07-15")

    assert len(sns.published) == 1
    call = sns.published[0]
    assert call["TopicArn"] == "arn:aws:sns:eu-central-1:123456:pipeline"
    assert "2026-07-15" in call["Subject"]
    assert "docs/rerun-a-night.md" in call["Message"]
