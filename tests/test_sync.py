import json
from types import SimpleNamespace

from cxone_saml_group_mapper import sync
from cxone_saml_group_mapper.entra import EntraGroup, filter_groups, read_groups_csv

G = lambda i, n: EntraGroup(i, n)
C = sync.DEFAULT_CLAIM


def M(name, kind, **cfg):
    return SimpleNamespace(name=name, identity_provider_mapper=kind, config=cfg)


# the hand-made mapper that exists in the 'happy' tenant
HAND_MADE = M("group", sync.CLASSIC, **{"attribute.name": C, "attribute.value": "55312674-aaaa",
                                         "attribute.groups": "/dev"})


def test_plan_idempotent_and_duplicates():
    groups = [G("1", "Devs"), G("2", "Ops"), G("3", "Devs"), G("4", "a/b")]
    items = sync.build_plan(groups, {"Ops": "id-ops"}, [M("Ops-group-mapper", sync.CLASSIC, **{"attribute.name": C, "attribute.value": "2", "attribute.groups": "/Ops"})])
    by = {i.entra.object_id: i for i in items}
    assert by["1"].create_group and by["1"].create_mapper
    assert by["2"].status == "up-to-date"
    assert by["3"].status == "skipped" and "duplicate" in by["3"].detail
    assert by["4"].cx_name == "a-b"


def test_no_create_groups():
    items = sync.build_plan([G("1", "Devs")], {}, [], create_groups=False)
    assert items[0].status == "skipped"


def test_existing_hand_made_mapper_is_not_duplicated():
    it = sync.build_plan([G("55312674-aaaa", "dev")], {"dev": "gid-dev"}, [HAND_MADE])[0]
    assert it.status == "up-to-date" and not it.create_mapper and "existing mapper" in it.detail


def test_existing_mapper_but_group_missing_creates_group_only():
    it = sync.build_plan([G("55312674-aaaa", "dev")], {}, [HAND_MADE])[0]
    assert it.create_group and not it.create_mapper and it.status == "planned"


def test_conflicting_existing_mapper_is_skipped():
    it = sync.build_plan([G("55312674-aaaa", "other")], {"other": "gid-o"}, [HAND_MADE])[0]
    assert it.status == "skipped" and "conflict" in it.detail and "/dev" in it.detail


def test_advanced_mapper_is_recognised_too():
    adv = M("x", sync.ADVANCED, attributes=json.dumps([{"key": C, "value": "abc"}]), group="/Devs")
    assert sync.build_plan([G("abc", "Devs")], {"Devs": "gid"}, [adv])[0].status == "up-to-date"


def test_other_claim_is_not_a_duplicate():
    other = M("o", sync.CLASSIC, **{"attribute.name": "some-other-claim", "attribute.value": "abc",
                                    "attribute.groups": "/Z"})
    assert sync.build_plan([G("abc", "Devs")], {}, [other])[0].create_mapper


def test_unparseable_advanced_mapper_does_not_crash():
    bad = M("x", sync.ADVANCED, attributes="not json", group="/Devs")
    assert sync.build_plan([G("abc", "Devs")], {}, [bad])[0].create_mapper


def test_mapper_config_classic_matches_hand_made_shape():
    c = sync.mapper_config(G("abc", "Devs"), "Devs", C, "id", "FORCE")
    assert c == {"syncMode": "FORCE", "attribute.name": C, "attribute.value": "abc",
                 "attribute.groups": "/Devs", "attribute.groups.creation": "false", "override.user.groups": "false"}
    assert set(HAND_MADE.config) <= set(c)


def test_mapper_config_advanced_and_match_on_name():
    c = sync.mapper_config(G("abc", "Devs"), "Devs", C, "id", "FORCE", "advanced")
    assert json.loads(c["attributes"]) == [{"key": C, "value": "abc"}] and c["group"] == "/Devs"
    assert sync.mapper_config(G("abc", "Devs"), "Devs", "c", "name", "FORCE")["attribute.value"] == "Devs"


def test_fetch_all_groups_paginates():
    class Api:
        def get_groups_by_realm(self, realm, brief_representation, first, max):
            return [type("N", (), {"name": f"g{i}", "id": f"id{i}"}) for i in range(first, min(first + max, 250))]
    assert len(sync.fetch_all_groups(Api(), "r")) == 250


def test_csv_source_and_filters(tmp_path):
    f = tmp_path / "g.csv"
    f.write_text("﻿Id,DisplayName\nid1,CX-One\nid2,Other\n,\n".replace(",\n", ",x\n", 0), encoding="utf-8")
    groups = read_groups_csv(str(f))
    assert [g.object_id for g in groups] == ["id1", "id2"]
    assert [g.display_name for g in filter_groups(groups, name_prefix="CX-")] == ["CX-One"]
    assert [g.display_name for g in filter_groups(groups, include_regex="ther$")] == ["Other"]


def test_mapper_is_named_after_the_group():
    assert sync.mapper_name("Devs") == "Devs-group-mapper"


def test_same_mapper_name_with_other_value_is_a_conflict():
    clash = M("Devs-group-mapper", sync.CLASSIC, **{"attribute.name": C, "attribute.value": "other", "attribute.groups": "/x"})
    it = sync.build_plan([G("1", "Devs")], {}, [clash])[0]
    assert it.status == "skipped" and "Devs-group-mapper" in it.detail
