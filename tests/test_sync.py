import json
from cxone_saml_group_mapper import sync
from cxone_saml_group_mapper.entra import EntraGroup

G = lambda i, n: EntraGroup(i, n)


def test_plan_idempotent_and_duplicates():
    groups = [G("1", "Devs"), G("2", "Ops"), G("3", "Devs"), G("4", "a/b")]
    items = sync.build_plan(groups, {"Ops"}, {"entra-2"})
    by = {i.entra.object_id: i for i in items}
    assert by["1"].create_group and by["1"].create_mapper
    assert by["2"].status == "up-to-date"
    assert by["3"].status == "skipped" and "duplicate" in by["3"].detail
    assert by["4"].cx_name == "a-b"


def test_no_create_groups():
    items = sync.build_plan([G("1", "Devs")], set(), set(), create_groups=False)
    assert items[0].status == "skipped"


def test_mapper_config():
    c = sync.mapper_config(G("abc", "Devs"), "Devs", sync.DEFAULT_CLAIM, "id", "FORCE")
    assert json.loads(c["attributes"]) == [{"key": sync.DEFAULT_CLAIM, "value": "abc"}]
    assert c["group"] == "/Devs" and c["syncMode"] == "FORCE"
    assert json.loads(sync.mapper_config(G("abc", "Devs"), "Devs", "c", "name", "FORCE")["attributes"])[0]["value"] == "Devs"


def test_fetch_all_groups_paginates():
    class Api:
        def get_groups_by_realm(self, realm, brief_representation, first, max):
            class N: pass
            return [type("N", (), {"name": f"g{i}"}) for i in range(first, min(first + max, 250))]
    assert len(sync.fetch_all_groups(Api(), "r")) == 250
