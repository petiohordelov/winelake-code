"""Every Athena query runs as the user, never as the agent.

The agent assumes reports-general-<env> or reports-pii-<env>
(terraform/services/reports/roles.tf) with the user's e-mail as source
identity, so CloudTrail shows who asked for each query, and the source
identity stays on the session and on anything it does. IAM is the guard for
personal data (the general role is denied curated_pii and curated/pii/);
the check here only saves a round trip and gives a clear refusal.
"""

import re

from groups import Access

GENERAL = "general"
PERSONAL_DATA = "personal_data"

# STS allows these characters in SourceIdentity and RoleSessionName, at most
# 64 characters. An e-mail that does not fit is refused rather than mangled:
# the source identity must be the user's e-mail exactly.
_EMAIL = re.compile(r"^[\w+=,.@-]+@[\w.-]+$")
_MAX_LEN = 64
SESSION_SECONDS = 900  # the shortest STS allows; one request at a time


class NotAllowed(Exception):
    """The user may not use this role."""


def assume_user_role(
    access: Access,
    level: str,
    email: str,
    *,
    sts,
    role_arns: dict[str, str],
    session_factory=None,
    region: str | None = None,
):
    """Returns a boto3 Session acting as the user's role for `level`
    (GENERAL or PERSONAL_DATA). Raises NotAllowed if the user's groups do
    not give that level, before anything is asked of AWS."""
    if level not in (GENERAL, PERSONAL_DATA):
        raise ValueError(f"unknown access level {level!r}")
    if level == PERSONAL_DATA and not access.personal_data:
        raise NotAllowed("Нямате достъп до лични данни.")
    if level == GENERAL and not access.general:
        raise NotAllowed("Нямате достъп до данните.")

    email = email.strip().lower()
    if len(email) > _MAX_LEN or not _EMAIL.match(email):
        raise NotAllowed("Електронната поща на потребителя не може да се използва за достъп.")

    creds = sts.assume_role(
        RoleArn=role_arns[level],
        RoleSessionName=email,
        SourceIdentity=email,
        DurationSeconds=SESSION_SECONDS,
    )["Credentials"]

    if session_factory is None:
        import boto3

        session_factory = boto3.Session
    kwargs = {
        "aws_access_key_id": creds["AccessKeyId"],
        "aws_secret_access_key": creds["SecretAccessKey"],
        "aws_session_token": creds["SessionToken"],
    }
    if region:
        kwargs["region_name"] = region
    return session_factory(**kwargs)
