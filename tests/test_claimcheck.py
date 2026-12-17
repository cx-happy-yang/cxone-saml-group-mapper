from cxone_saml_group_mapper.claimcheck import describe_group_claim as d

G = lambda n, synced=None: {"displayName": n, "onPremisesSyncEnabled": synced}
GUID = "55312674-4562-41e0-897d-5322d32fa697"


def app(gmc="SecurityGroup", flags=None, claim=True):
    saml = [{"name": "groups", "additionalProperties": flags or []}] if claim else []
    return {"groupMembershipClaims": gmc, "optionalClaims": {"saml2Token": saml}}


def test_default_is_object_id():
    v = d(app(), [G("a"), G("b")], [GUID])
    assert (v.emits, v.suggested_match_on) == ("id", "id")
    assert not any("WARNING" in n for n in v.notes)


def test_cloud_displayname_is_name():
    v = d(app("ApplicationGroup", ["cloud_displayname"]), [G("a")], [])
    assert (v.emits, v.suggested_match_on) == ("name", "name")
    assert any("ASSIGNED" in n for n in v.notes)


def test_sam_account_name_not_supported_yet():
    v = d(app(flags=["sam_account_name"]), [G("a", True)], [])
    assert (v.emits, v.suggested_match_on) == ("sam", None)


def test_no_group_claim():
    v = d(app("None", claim=False), [G("a")], [])
    assert (v.emits, v.suggested_match_on) == ("none", None)


def test_existing_mapper_values_cross_check():
    assert any("WARNING" in n for n in d(app(), [], [GUID, "Devs"]).notes)
    assert any("WARNING" in n for n in d(app(flags=["cloud_displayname"]), [], [GUID]).notes)


import pytest
from cxone_saml_group_mapper import claimcheck


class FakeEntra:
    def __init__(self, app, groups=(), fail=False):
        self.app, self.groups, self.fail = app, list(groups), fail

    def _get(self, url, params=None):
        if self.fail:
            raise RuntimeError("403")
        return self.app if "applications" in url else {"value": self.groups}


def test_auto_match_on_picks_id_or_name():
    assert claimcheck.auto_match_on(FakeEntra(app()), "x", [], "c") == "id"
    assert claimcheck.auto_match_on(FakeEntra(app(flags=["cloud_displayname"])), "x", [], "c") == "name"


def test_auto_match_on_refuses_to_guess():
    for bad in (FakeEntra(app(flags=["sam_account_name"])), FakeEntra(app("None", claim=False)),
                FakeEntra(app(), fail=True)):
        with pytest.raises(RuntimeError):
            claimcheck.auto_match_on(bad, "x", [], "c")
