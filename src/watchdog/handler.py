"""Watchdog Lambda: checks whether today's ERP export arrived in landing,
and whether GuardDuty scanned it.

See docs/architecture.md Sec 5.3 and docs/onboarding.md task 6. The scan
check is #120: ingest starts on the scan result, not on the upload, so an
export whose scan never reports starts no run and sends no mail. The
watchdog is the one that notices.
"""

from __future__ import annotations

import os
from datetime import datetime
from zoneinfo import ZoneInfo

import boto3

SOFIA_TZ = ZoneInfo("Europe/Sofia")


def export_has_arrived(s3_client, bucket: str, date: str) -> bool:
    """Return True if today's export.zip exists in landing and is non-empty.

    Uses ListObjectsV2 rather than HeadObject on purpose: HeadObject needs
    IAM permission s3:GetObject (S3 has no separate "head" permission --
    head and get share one), which is more than this check needs. A list
    call needs only s3:ListBucket and never touches the object's content,
    so the watchdog's role cannot read any ERP data at all.

    `s3_client` is passed in rather than created here, so tests can supply
    a fake client instead of talking to real AWS (dependency injection).

    `date` is the export's partition date, formatted YYYY-MM-DD, matching
    the `incoming/dt=YYYY-MM-DD/export.zip` key the ERP owners' nightly job
    uploads to (docs/architecture.md Sec 4).
    """
    key = f"incoming/dt={date}/export.zip"
    response = s3_client.list_objects_v2(Bucket=bucket, Prefix=key)
    for obj in response.get("Contents", []):
        if obj["Key"] == key:
            return obj["Size"] > 0
    return False


SCAN_TAG = "GuardDutyMalwareScanStatus"


def scan_status(s3_client, bucket: str, date: str) -> str | None:
    """The export's GuardDuty scan result tag, or None when it has none yet.

    GetObjectTagging reads the tags only, never the content, and needs no
    KMS key: the role still cannot read any ERP data. The value is one of
    GuardDuty's fixed words (NO_THREATS_FOUND, THREATS_FOUND, ...).
    """
    key = f"incoming/dt={date}/export.zip"
    tags = s3_client.get_object_tagging(Bucket=bucket, Key=key).get("TagSet", [])
    for tag in tags:
        if tag["Key"] == SCAN_TAG:
            return tag["Value"]
    return None


def notify_unscanned_export(sns_client, topic_arn: str, date: str) -> None:
    """Tell us (the pipeline topic, not the ERP owners) that tonight's export
    arrived but has no scan result, so ingest never started.

    Any result at all (clean or not) already started a run, and a bad one
    failed in validate with its own mail, so only "no result" lands here.
    """
    sns_client.publish(
        TopicArn=topic_arn,
        Subject=f"Winelake data lake: export {date} arrived but was not scanned",
        Message=(
            f"incoming/dt={date}/export.zip is in landing, but it has no {SCAN_TAG} tag "
            "at 06:00: GuardDuty has not reported a scan result, so ingest has not "
            "started for this night. Check the malware protection plan on landing; "
            "how to load the night is in docs/rerun-a-night.md."
        ),
    )


def notify_missing_export(sns_client, topic_arn: str, date: str) -> None:
    """Publish the "export didn't arrive" alert to the delivery topic.

    Same dependency-injection pattern as export_has_arrived: the SNS
    client is passed in, so tests can supply a fake one instead of sending
    a real notification.

    Message text is the one docs/architecture.md Sec 5.3 already specifies,
    in Bulgarian -- the ERP owners read this, not us. `date` comes in as
    YYYY-MM-DD (our internal format); the message shows it as DD.MM.YYYY,
    the way the architecture doc's own example does.
    """
    display_date = datetime.strptime(date, "%Y-%m-%d").strftime("%d.%m.%Y")
    message = (
        f"Нощният експорт за {display_date} не е получен — "
        "моля проверете задачата за качване."
    )
    sns_client.publish(
        TopicArn=topic_arn,
        Subject="Winelake data lake: липсващ нощен export",
        Message=message,
    )


def today_in_sofia() -> str:
    """Today's date in Europe/Sofia, formatted YYYY-MM-DD.

    Lambda's own clock is UTC. We want "today" the way someone in Sofia
    means it -- this matters right around midnight local time, when UTC's
    date and Sofia's date briefly disagree. Not unit-tested on its own: it
    is a one-line call into the standard library with no branching logic
    of ours to get wrong: the interesting behaviour lives in
    `export_has_arrived` and `notify_missing_export`, which the tests do
    cover.
    """
    return datetime.now(SOFIA_TZ).strftime("%Y-%m-%d")


def lambda_handler(event, context):
    bucket = os.environ["LANDING_BUCKET"]
    topic_arn = os.environ["DELIVERY_TOPIC_ARN"]
    pipeline_topic_arn = os.environ["PIPELINE_TOPIC_ARN"]
    date = today_in_sofia()

    s3 = boto3.client("s3")
    arrived = export_has_arrived(s3, bucket, date)
    status = None

    if not arrived:
        sns = boto3.client("sns")
        notify_missing_export(sns, topic_arn, date)
        print(f"export.zip for {date} is missing -- published to {topic_arn}")
    else:
        status = scan_status(s3, bucket, date)
        if status is None:
            notify_unscanned_export(boto3.client("sns"), pipeline_topic_arn, date)
            print(f"export.zip for {date} arrived but has no scan result -- published to {pipeline_topic_arn}")
        else:
            print(f"export.zip for {date} arrived, scan result {status} -- nothing to do")

    return {"date": date, "arrived": arrived, "scan": status}
