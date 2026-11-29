from groups import CognitoGroupLookup


class FakeCognito:
    def __init__(self, users, groups):
        self.users, self.groups, self.calls = users, groups, 0

    def list_users(self, UserPoolId, Filter, Limit):
        self.calls += 1
        email = Filter.split('"')[1]
        return {"Users": [u for u in self.users if u["email"] == email]}

    def admin_list_groups_for_user(self, UserPoolId, Username, Limit):
        return {"Groups": [{"GroupName": g} for g in self.groups.get(Username, [])]}


def user(name, email):
    return {"Username": name, "email": email,
            "Attributes": [{"Name": "email", "Value": email}, {"Name": "name", "Value": name}]}


def lookup(users, groups):
    return CognitoGroupLookup(FakeCognito(users, groups), "pool", "analysts", "personal-data")


def test_an_analyst_sees_general_only():
    a = lookup([user("ana", "ana@x.bg")], {"ana": ["analysts"]}).user_access("Ana@x.bg")
    assert a.general and not a.personal_data and a.name == "ana"


def test_personal_data_includes_general():
    a = lookup([user("pd", "pd@x.bg")], {"pd": ["personal-data"]}).user_access("pd@x.bg")
    assert a.general and a.personal_data


def test_no_group_no_access_and_no_name():
    a = lookup([user("x", "x@x.bg")], {}).user_access("x@x.bg")
    assert not a.general and a.name is None


def test_unknown_user_has_no_access():
    assert not lookup([], {}).user_access("nobody@x.bg").general


def test_answers_are_cached():
    fake = FakeCognito([user("ana", "ana@x.bg")], {"ana": ["analysts"]})
    g = CognitoGroupLookup(fake, "pool", "analysts", "personal-data", clock=lambda: 0)
    g.user_access("ana@x.bg"); g.user_access("ana@x.bg")
    assert fake.calls == 1
