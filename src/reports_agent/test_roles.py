"""Tests for roles.py -- every query runs as the user's role, with the
user's e-mail as source identity. No AWS: a fake STS records the call and
the session factory records what it was built from."""

import pytest

from groups import Access
from roles import GENERAL, PERSONAL_DATA, NotAllowed, assume_user_role

ROLE_ARNS = {
    GENERAL: "arn:aws:iam::111111111111:role/datalake/reports-general-dev",
    PERSONAL_DATA: "arn:aws:iam::111111111111:role/datalake/reports-pii-dev",
}


class FakeSts:
    def __init__(self):
        self.calls = []

    def assume_role(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "Credentials": {
                "AccessKeyId": "AKIATEST",
                "SecretAccessKey": "secret",
                "SessionToken": "token",
            }
        }


def fake_session(**kwargs):
    return kwargs


def assume(access, level, email, sts):
    return assume_user_role(
        access, level, email, sts=sts, role_arns=ROLE_ARNS, session_factory=fake_session
    )


def test_pii_refused_without_membership():
    sts = FakeSts()
    with pytest.raises(NotAllowed):
        assume(Access(general=True, personal_data=False), PERSONAL_DATA, "ana@winelake.example", sts)
    assert sts.calls == []  # refused before AWS is asked


def test_general_refused_without_any_group():
    sts = FakeSts()
    with pytest.raises(NotAllowed):
        assume(Access(general=False, personal_data=False), GENERAL, "ana@winelake.example", sts)
    assert sts.calls == []


def test_source_identity_is_user_email():
    sts = FakeSts()
    session = assume(Access(general=True, personal_data=False), GENERAL, "Ana@winelake.example", sts)

    (call,) = sts.calls
    assert call["RoleArn"] == ROLE_ARNS[GENERAL]
    assert call["SourceIdentity"] == "ana@winelake.example"
    assert "ana@winelake.example" in call["RoleSessionName"]
    assert call["DurationSeconds"] == 900
    assert session["aws_access_key_id"] == "AKIATEST"
    assert session["aws_session_token"] == "token"


def test_pii_member_gets_pii_role():
    sts = FakeSts()
    assume(Access(general=True, personal_data=True), PERSONAL_DATA, "pd@winelake.example", sts)
    assert sts.calls[0]["RoleArn"] == ROLE_ARNS[PERSONAL_DATA]


@pytest.mark.parametrize("email", ["", "no-at-sign", "a b@winelake.example", "x" * 60 + "@winelake.example"])
def test_email_that_cannot_be_a_source_identity_is_refused(email):
    with pytest.raises(NotAllowed):
        assume(Access(general=True, personal_data=True), GENERAL, email, FakeSts())


def test_unknown_level_is_refused():
    with pytest.raises(ValueError):
        assume(Access(general=True, personal_data=True), "admin", "ana@winelake.example", FakeSts())
