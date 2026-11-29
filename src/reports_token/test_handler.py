"""Tests for the reports pre-token Lambda -- plain dicts, no AWS."""

import pytest

from handler import NoEmail, lambda_handler


def event(user_attributes: dict) -> dict:
    """The parts of Cognito's V2_0 pre token generation event the handler reads."""
    return {
        "version": "2",
        "triggerSource": "TokenGeneration_HostedAuth",
        "userName": "IdentityCenter_someone",
        "request": {"userAttributes": user_attributes, "scopes": ["openid", "email"]},
        "response": {"claimsAndScopeOverrideDetails": None},
    }


def test_email_goes_into_the_access_token():
    out = lambda_handler(event({"email": "ivan@example.com", "sub": "abc"}), None)

    details = out["response"]["claimsAndScopeOverrideDetails"]
    assert details["accessTokenGeneration"]["claimsToAddOrOverride"] == {
        "email": "ivan@example.com"
    }


def test_id_token_is_left_alone():
    out = lambda_handler(event({"email": "ivan@example.com"}), None)

    assert "idTokenGeneration" not in out["response"]["claimsAndScopeOverrideDetails"]


def test_no_email_refuses_the_sign_in():
    # Without an e-mail the agent cannot tell whose role to use, so no token.
    with pytest.raises(NoEmail):
        lambda_handler(event({"sub": "abc"}), None)


def test_blank_email_refuses_the_sign_in():
    with pytest.raises(NoEmail):
        lambda_handler(event({"email": "  "}), None)
