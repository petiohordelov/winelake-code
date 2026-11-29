"""Tests for groups.py -- who may see what. No AWS: a fake Identity Store
client answers from a dict, and a fake clock moves time forward."""

import pytest

from groups import Access, GroupLookup

ANALYSTS = "g-analysts"
PERSONAL = "g-personal"


class FakeIdentityStore:
    """Answers GetUserId by e-mail and IsMemberInGroups from `members`
    (e-mail -> set of group ids). Counts calls so the cache can be tested."""

    def __init__(self, members: dict[str, set[str]]):
        self.members = members
        self.calls = 0

    class exceptions:  # the shape boto3 gives a client
        class ResourceNotFoundException(Exception):
            pass

    def get_user_id(self, IdentityStoreId, AlternateIdentifier):
        self.calls += 1
        attr = AlternateIdentifier["UniqueAttribute"]
        assert attr["AttributePath"] == "emails.value"
        email = attr["AttributeValue"]
        if email not in self.members:
            raise self.exceptions.ResourceNotFoundException("no such user")
        return {"UserId": "u-" + email, "IdentityStoreId": IdentityStoreId}

    def is_member_in_groups(self, IdentityStoreId, MemberId, GroupIds):
        self.calls += 1
        email = MemberId["UserId"].removeprefix("u-")
        groups = self.members[email]
        return {
            "Results": [
                {"GroupId": g, "MemberId": MemberId, "MembershipExists": g in groups}
                for g in GroupIds
            ]
        }


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def make_lookup(store, clock=None):
    return GroupLookup(
        client_factory=lambda: store,
        identity_store_id="d-test",
        analysts_group_id=ANALYSTS,
        personal_data_group_id=PERSONAL,
        clock=clock or Clock(),
    )


def test_analyst_gets_general_only():
    store = FakeIdentityStore({"ana@winelake.example": {ANALYSTS}})
    assert make_lookup(store).user_access("ana@winelake.example") == Access(general=True, personal_data=False)


def test_personal_data_member_gets_both():
    # The personal-data group may also use the general role.
    store = FakeIdentityStore({"pd@winelake.example": {PERSONAL}})
    assert make_lookup(store).user_access("pd@winelake.example") == Access(general=True, personal_data=True)


def test_unknown_user_gets_nothing():
    store = FakeIdentityStore({})
    assert make_lookup(store).user_access("nobody@winelake.example") == Access(general=False, personal_data=False)


def test_email_is_matched_case_insensitively():
    store = FakeIdentityStore({"ana@winelake.example": {ANALYSTS}})
    assert make_lookup(store).user_access("  Ana@winelake.example ").general


def test_group_lookup_cache_expires():
    store = FakeIdentityStore({"ana@winelake.example": {ANALYSTS}})
    clock = Clock()
    lookup = make_lookup(store, clock)

    assert lookup.user_access("ana@winelake.example").personal_data is False
    calls_after_first = store.calls

    # Added to the personal-data group: within 15 minutes the cache answers.
    store.members["ana@winelake.example"] = {ANALYSTS, PERSONAL}
    clock.now += 14 * 60
    assert lookup.user_access("ana@winelake.example").personal_data is False
    assert store.calls == calls_after_first

    # After 15 minutes it asks Identity Center again.
    clock.now += 61
    assert lookup.user_access("ana@winelake.example").personal_data is True
    assert store.calls > calls_after_first


def test_removal_from_group_bites_after_cache_expires():
    store = FakeIdentityStore({"pd@winelake.example": {PERSONAL}})
    clock = Clock()
    lookup = make_lookup(store, clock)
    assert lookup.user_access("pd@winelake.example").personal_data

    store.members["pd@winelake.example"] = set()
    clock.now += 15 * 60 + 1
    assert lookup.user_access("pd@winelake.example") == Access(general=False, personal_data=False)


def test_lookup_error_is_not_cached_as_no_access():
    """A failing Identity Center call must raise, not quietly cache 'no access'."""

    class Broken(FakeIdentityStore):
        def get_user_id(self, **kwargs):
            raise RuntimeError("throttled")

    store = Broken({"ana@winelake.example": {ANALYSTS}})
    lookup = make_lookup(store)
    with pytest.raises(RuntimeError):
        lookup.user_access("ana@winelake.example")


class NamedIdentityStore(FakeIdentityStore):
    def describe_user(self, IdentityStoreId, UserId):
        return {"UserId": UserId, "DisplayName": "Иван Иванов"}


def test_display_name_comes_with_access():
    lookup = make_lookup(NamedIdentityStore({"a@winelake.example": {ANALYSTS}}))
    assert lookup.user_access("a@winelake.example").name == "Иван Иванов"


def test_no_name_if_describe_user_is_denied():
    # The fake has no describe_user, like a lookup role without the permission.
    lookup = make_lookup(FakeIdentityStore({"a@winelake.example": {ANALYSTS}}))
    access = lookup.user_access("a@winelake.example")
    assert access.general and access.name is None
