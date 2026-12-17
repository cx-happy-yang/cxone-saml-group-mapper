from types import SimpleNamespace

import pytest

from cxone_saml_group_mapper import roles, sync
from cxone_saml_group_mapper.entra import EntraGroup

G = lambda i, n: EntraGroup(i, n)


class FakeBackend:
    """In-memory role backend; can be told to fail for a group."""
    kind = "fake"

    def __init__(self, available=("view-projects", "view-scans", "ast-scanner"), fail_for=()):
        self.available, self.have, self.fail_for, self.assigned = set(available), {}, set(fail_for), []

    def resolve(self, wanted):
        return roles._resolve(wanted, self.available)

    def current(self, gid):
        return set(self.have.get(gid, ()))

    def assign(self, gid, names):
        if gid in self.fail_for:
            raise roles.RoleError("boom")
        self.have.setdefault(gid, set()).update(names)
        self.assigned.append((gid, list(names)))


class FakeGroups:
    base_url = "http://x"

    def __init__(self, existing=None, send_location=True):
        self.groups, self.send_location, self.lookups = dict(existing or {}), send_location, 0
        self.api_client = SimpleNamespace(call_api=self._call_api)

    def _call_api(self, method, url, json=None):
        assert method == "POST" and url.endswith("/r/groups")
        self.groups[json["name"]] = f"gid-{json['name']}"
        loc = f"http://x/r/groups/gid-{json['name']}" if self.send_location else ""
        return SimpleNamespace(status_code=201, headers={"location": loc} if loc else {})

    def get_groups_by_realm(self, realm, brief_representation=True, first=0, max=100, search=None, exact=None):
        self.lookups += 1
        return [SimpleNamespace(name=n, id=i) for n, i in self.groups.items() if search is None or n == search]


class FakeIdp:
    def __init__(self):
        self.created = []

    def post_mappers(self, realm, alias, rep):
        self.created.append(rep.name)
        return False  # like the unfixed SDK: success reported as False


def test_normalize_and_file(tmp_path):
    assert roles.normalize([" a ", "", "# c", "a", "b"]) == ["a", "b"]
    f = tmp_path / "r.txt"
    f.write_text("﻿view-projects\n# comment\n\nCUSTOM - Developer\n", encoding="utf-8")
    assert roles.read_roles_file(str(f)) == ["view-projects", "CUSTOM - Developer"]


def test_resolve_suggests_and_accepts_client_prefix():
    found, missing = roles._resolve(["view-projcts", "ast-app.view-scans", "view-projects"],
                                    ["view-projects", "view-scans"])
    assert found == ["view-scans", "view-projects"]
    assert len(missing) == 1 and missing[0][0] == "view-projcts" and missing[0][1][0] == "view-projects"


def test_plan_roles_scope_and_add_only():
    b = FakeBackend()
    b.have["gid-done"] = {"view-projects"}
    items = sync.build_plan(
        [G("1", "new"), G("2", "done"), G("3", "half")], {"done": "gid-done", "half": "gid-half"},
        [SimpleNamespace(name="done-group-mapper", identity_provider_mapper=sync.CLASSIC,
                         config={"attribute.name": sync.DEFAULT_CLAIM, "attribute.value": "2", "attribute.groups": "/done"})])
    sync.plan_roles(items, b, ["view-projects", "view-scans"])
    by = {i.cx_name: i for i in items}
    assert by["new"].roles_to_add == ["view-projects", "view-scans"]
    assert by["half"].roles_to_add == ["view-projects", "view-scans"]     # group exists, mapper missing -> in scope
    assert by["done"].roles_to_add == [] and by["done"].status == "up-to-date"   # fully set up -> untouched
    sync.plan_roles(items, b, ["view-projects", "view-scans"], reconcile=True)
    assert by["done"].roles_to_add == ["view-scans"] and by["done"].status == "planned"


def test_skipped_items_never_get_roles():
    b = FakeBackend()
    items = sync.build_plan([G("1", "Devs"), G("2", "Devs")], {}, [])
    sync.plan_roles(items, b, ["view-projects"])
    assert [i.roles_to_add for i in items if i.status == "skipped"] == [[]]


def test_apply_order_group_roles_mapper_and_verify():
    b, groups, idp = FakeBackend(), FakeGroups(), FakeIdp()
    items = sync.build_plan([G("1", "A")], {}, [])
    sync.plan_roles(items, b, ["view-projects"])
    sync.apply_plan(items, groups, idp, "r", "saml", sync.DEFAULT_CLAIM, "id", "FORCE", "classic", b)
    it = items[0]
    assert it.status == "created" and it.group_id == "gid-A" and it.roles_added == ["view-projects"]
    assert b.assigned == [("gid-A", ["view-projects"])] and idp.created == ["A-group-mapper"]


def test_role_failure_creates_no_mapper_and_rerun_finishes():
    b, groups, idp = FakeBackend(fail_for={"gid-A"}), FakeGroups(), FakeIdp()
    items = sync.build_plan([G("1", "A"), G("2", "B")], {}, [])
    sync.plan_roles(items, b, ["view-projects"])
    sync.apply_plan(items, groups, idp, "r", "saml", sync.DEFAULT_CLAIM, "id", "FORCE", "classic", b)
    st = {i.cx_name: i.status for i in items}
    assert st == {"A": "failed", "B": "created"}          # one failure does not stop the others
    assert idp.created == ["B-group-mapper"]                     # no mapper for the failed group
    # rerun: the group exists without a mapper, so it is set up again, roles included
    b.fail_for.clear()
    vals = {"A-group-mapper": ("1", "/A"), "B-group-mapper": ("2", "/B")}
    mappers = [SimpleNamespace(name=n, identity_provider_mapper=sync.CLASSIC,
                               config={"attribute.name": sync.DEFAULT_CLAIM, "attribute.value": vals[n][0],
                                       "attribute.groups": vals[n][1]}) for n in idp.created]
    items2 = sync.build_plan([G("1", "A"), G("2", "B")], sync.fetch_all_groups(groups, "r"), mappers)
    sync.plan_roles(items2, b, ["view-projects"])
    sync.apply_plan(items2, groups, idp, "r", "saml", sync.DEFAULT_CLAIM, "id", "FORCE", "classic", b)
    assert {i.cx_name: i.status for i in items2} == {"A": "created", "B": "up-to-date"}
    assert idp.created == ["B-group-mapper", "A-group-mapper"] and b.have["gid-A"] == {"view-projects"}


def test_keycloak_backend_assign_verifies_by_reading_back():
    rep = lambda n: SimpleNamespace(name=n, id=f"id-{n}")
    state = {}
    mappings = SimpleNamespace(
        get_group_role_mappings_client=lambda realm, gid, cid: [rep(n) for n in state.get(gid, [])],
        post_group_role_mappings_client=lambda realm, gid, cid, reps: state.setdefault(gid, []).extend(
            r.name for r in reps) or False)
    b = roles.KeycloakRoles(
        "r",
        clients_api=SimpleNamespace(get_clients=lambda realm, client_id: [SimpleNamespace(client_id="ast-app", id="u")]),
        roles_api=SimpleNamespace(get_client_roles=lambda realm, cid, first, max: [rep("a"), rep("b")][first:first + max]),
        mappings_api=mappings)
    assert b.resolve(["a", "zz"])[0] == ["a"]
    b.assign("g1", ["a", "b"])
    assert b.current("g1") == {"a", "b"}
    mappings.post_group_role_mappings_client = lambda *a: False   # silently does nothing
    with pytest.raises(roles.RoleError):
        b.assign("g2", ["a"])


def test_access_management_backend():
    st = {}
    api = SimpleNamespace(
        retrieve_roles=lambda: [SimpleNamespace(name="a"), SimpleNamespace(name="b")],
        retrieve_entity_base_roles=lambda gid: SimpleNamespace(base_roles=st.get(gid)),
        assign_base_roles_by_role_name=lambda req, gid: st.setdefault(gid, []).extend(req.baseRoles) or False)
    b = roles.AccessManagementRoles(api)
    assert b.current("g") == set()
    b.assign("g", ["a"])
    assert b.current("g") == {"a"} and b.resolve(["b"])[0] == ["b"]


def test_make_backend_falls_back_when_phase2_unavailable(monkeypatch):
    def boom(*a, **k):
        raise ValueError("HttpStatusCode: 400", 'ErrorMessage: {"message":"Access Management Phase 2 is not available"}')
    monkeypatch.setattr(roles, "AccessManagementRoles", boom)
    monkeypatch.setattr(roles, "KeycloakRoles", lambda realm: "keycloak-backend")
    assert roles.make_backend("auto", "r") == "keycloak-backend"
    with pytest.raises(ValueError):
        roles.make_backend("access-management", "r")
    monkeypatch.setattr(roles, "AccessManagementRoles", lambda: (_ for _ in ()).throw(ValueError("HttpStatusCode: 500")))
    with pytest.raises(ValueError):
        roles.make_backend("auto", "r")   # other errors must not be swallowed


def test_reconcile_only_topup_is_reported_as_updated():
    b, groups, idp = FakeBackend(), FakeGroups({"A": "gid-A"}), FakeIdp()
    mappers = [SimpleNamespace(name="A-group-mapper", identity_provider_mapper=sync.CLASSIC,
                         config={"attribute.name": sync.DEFAULT_CLAIM, "attribute.value": "1", "attribute.groups": "/A"})]
    items = sync.build_plan([G("1", "A")], {"A": "gid-A"}, mappers)
    sync.plan_roles(items, b, ["view-projects"], reconcile=True)
    sync.apply_plan(items, groups, idp, "r", "saml", sync.DEFAULT_CLAIM, "id", "FORCE", "classic", b)
    assert items[0].status == "updated" and idp.created == [] and b.have["gid-A"] == {"view-projects"}


@pytest.mark.parametrize("send_location,lookups", [(True, 0), (False, 1)])
def test_group_id_comes_from_location_header_with_lookup_fallback(send_location, lookups):
    b, groups, idp = FakeBackend(), FakeGroups(send_location=send_location), FakeIdp()
    items = sync.build_plan([G("1", "A")], {}, [])
    sync.apply_plan(items, groups, idp, "r", "saml", sync.DEFAULT_CLAIM, "id", "FORCE", "classic", b)
    assert items[0].group_id == "gid-A" and groups.lookups == lookups
