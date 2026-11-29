"""Pre token generation Lambda for the reports sign-in (Cognito, V2_0 event).

Puts the user's e-mail into the access token. The reports agent receives only
the access token, and by default it carries `username`, not the e-mail. The
agent needs the e-mail to look the user up in Identity Center and to set it as
the source identity on every Athena query (docs/project plan, Task 3).

The e-mail comes from the SAML assertion of the Identity Center app and is
written again on every sign-in. The app client grants no
`aws.cognito.signin.user.admin` scope, so a user cannot change it themselves.
"""

from __future__ import annotations


class NoEmail(Exception):
    """The user has no e-mail attribute: refuse the sign-in."""


def lambda_handler(event: dict, context) -> dict:
    email = (event["request"].get("userAttributes") or {}).get("email", "").strip()
    if not email:
        # Raising makes Cognito refuse the sign-in. Better than a token the
        # agent cannot map to a person.
        raise NoEmail("user has no e-mail attribute")

    event["response"]["claimsAndScopeOverrideDetails"] = {
        "accessTokenGeneration": {"claimsToAddOrOverride": {"email": email}}
    }
    return event
