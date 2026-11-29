"""Who may see what: is the user in the analysts or the personal-data group?

Asked of Identity Center in the management account (through the
winelake-reports-group-lookup role, the organization's foundations repository/foundations/reports.tf),
not read from a claim in the sign-in token: a claim stays valid as long as
the session, so removing someone from the personal-data group would take
hours to bite. Answers are cached for 15 minutes per e-mail; that is the
longest a removal takes to reach the agent.
"""

import time
from dataclasses import dataclass
from typing import Callable

CACHE_SECONDS = 15 * 60


@dataclass(frozen=True)
class Access:
    general: bool  # may query marts and curated (reports-general role)
    personal_data: bool  # may also query curated_pii (reports-pii role)
    name: str | None = None  # Identity Center display name, for "изготвил" on a report


NO_ACCESS = Access(general=False, personal_data=False)


class GroupLookup:
    """`client_factory()` returns an Identity Store client. It is called on
    every cache miss, so it can assume the lookup role afresh each time and
    never hold credentials that have expired."""

    def __init__(
        self,
        client_factory: Callable[[], object],
        identity_store_id: str,
        analysts_group_id: str,
        personal_data_group_id: str,
        clock: Callable[[], float] = time.monotonic,
        cache_seconds: float = CACHE_SECONDS,
    ):
        self._client_factory = client_factory
        self._store_id = identity_store_id
        self._analysts = analysts_group_id
        self._personal = personal_data_group_id
        self._clock = clock
        self._ttl = cache_seconds
        self._cache: dict[str, tuple[float, Access]] = {}

    def user_access(self, email: str) -> Access:
        email = email.strip().lower()
        now = self._clock()
        hit = self._cache.get(email)
        if hit and now - hit[0] < self._ttl:
            return hit[1]

        access = self._ask(email)  # errors propagate and are not cached
        self._cache[email] = (now, access)
        return access

    def _ask(self, email: str) -> Access:
        client = self._client_factory()
        try:
            user = client.get_user_id(
                IdentityStoreId=self._store_id,
                AlternateIdentifier={
                    "UniqueAttribute": {"AttributePath": "emails.value", "AttributeValue": email}
                },
            )
        except client.exceptions.ResourceNotFoundException:
            return NO_ACCESS

        answer = client.is_member_in_groups(
            IdentityStoreId=self._store_id,
            MemberId={"UserId": user["UserId"]},
            GroupIds=[self._analysts, self._personal],
        )
        member_of = {r["GroupId"] for r in answer["Results"] if r["MembershipExists"]}
        personal = self._personal in member_of
        general = personal or self._analysts in member_of
        return Access(general=general, personal_data=personal,
                      name=self._display_name(client, user["UserId"]) if general else None)

    def _display_name(self, client, user_id: str) -> str | None:
        """The name shown as the report's author. Only a nicety: if the lookup
        role may not read it (DescribeUser), the report shows the e-mail."""
        try:
            user = client.describe_user(IdentityStoreId=self._store_id, UserId=user_id)
        except Exception:  # noqa: BLE001 - never block an answer on a display name
            return None
        name = (user.get("DisplayName") or "").strip()
        return name or None


class CognitoGroupLookup:
    """The same answer from the Cognito user pool's own groups, for a stack
    without Identity Center (winelake in a member account: the jury signs in
    with Cognito users). Same 15-minute cache, so a removal bites as fast."""

    def __init__(
        self,
        client,
        user_pool_id: str,
        analysts_group: str,
        personal_data_group: str,
        clock: Callable[[], float] = time.monotonic,
        cache_seconds: float = CACHE_SECONDS,
    ):
        self._client = client
        self._pool = user_pool_id
        self._analysts = analysts_group
        self._personal = personal_data_group
        self._clock = clock
        self._ttl = cache_seconds
        self._cache: dict[str, tuple[float, Access]] = {}

    def user_access(self, email: str) -> Access:
        email = email.strip().lower()
        now = self._clock()
        hit = self._cache.get(email)
        if hit and now - hit[0] < self._ttl:
            return hit[1]
        access = self._ask(email)
        self._cache[email] = (now, access)
        return access

    def _ask(self, email: str) -> Access:
        users = self._client.list_users(
            UserPoolId=self._pool, Filter=f'email = "{email.replace(chr(34), "")}"', Limit=2
        ).get("Users", [])
        if len(users) != 1:
            return NO_ACCESS
        user = users[0]
        groups = self._client.admin_list_groups_for_user(
            UserPoolId=self._pool, Username=user["Username"], Limit=10
        ).get("Groups", [])
        names = {g["GroupName"] for g in groups}
        personal = self._personal in names
        general = personal or self._analysts in names
        attrs = {a["Name"]: a["Value"] for a in user.get("Attributes", [])}
        return Access(general=general, personal_data=personal,
                      name=(attrs.get("name") or "").strip() or None if general else None)


def lookup_client_factory(sts, role_arn: str, region: str, session_factory=None):
    """Client factory for GroupLookup: assumes the management account's lookup
    role (read-only, two calls) and returns an Identity Store client."""

    def factory():
        creds = sts.assume_role(
            RoleArn=role_arn, RoleSessionName="reports-group-lookup", DurationSeconds=900
        )["Credentials"]
        if session_factory is None:
            import boto3

            make = boto3.Session
        else:
            make = session_factory
        session = make(
            aws_access_key_id=creds["AccessKeyId"],
            aws_secret_access_key=creds["SecretAccessKey"],
            aws_session_token=creds["SessionToken"],
            region_name=region,
        )
        return session.client("identitystore")

    return factory
