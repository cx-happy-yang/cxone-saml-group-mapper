"""Resolve CxOne role names and assign them to groups.

Two CxOne role models exist; ``make_backend("auto")`` picks the one the tenant supports:

* ``keycloak``          - roles are client roles of the ``ast-app`` client, mapped to groups through the Keycloak
                          role-mapping API (what a tenant without Access Management "Phase 2" uses).
* ``access-management`` - roles come from ``/access-management/roles`` and are assigned with ``/base-roles``.

Assignment is add-only (existing roles are never removed) and every assignment is read back and verified.
"""
import difflib
import logging
from contextlib import contextmanager
from typing import Dict, Iterable, List, Tuple

log = logging.getLogger(__name__)
CLIENT_ID = "ast-app"


class RoleError(Exception):
    pass


def normalize(names: Iterable[str]) -> List[str]:
    """Strip, drop blanks and comments, de-duplicate keeping order."""
    out: List[str] = []
    for n in names:
        n = (n or "").strip()
        if n and not n.startswith("#") and n not in out:
            out.append(n)
    return out


def read_roles_file(path: str) -> List[str]:
    with open(path, encoding="utf-8-sig") as fh:
        return normalize(fh.read().splitlines())


def _resolve(wanted: List[str], available: Iterable[str]) -> Tuple[List[str], List[Tuple[str, List[str]]]]:
    avail = set(available)
    found, missing = [], []
    for name in wanted:
        if name in avail:
            found.append(name)
        elif name.startswith(f"{CLIENT_ID}.") and name[len(CLIENT_ID) + 1:] in avail:
            found.append(name[len(CLIENT_ID) + 1:])  # tolerate the "ast-app.<role>" form used by IdP role mappers
        else:
            missing.append((name, difflib.get_close_matches(name, avail, n=3, cutoff=0.5)))
    return found, missing


class KeycloakRoles:
    kind = "keycloak"

    def __init__(self, realm: str, clients_api=None, roles_api=None, mappings_api=None):
        from CheckmarxPythonSDK.CxOne.KeycloakAPI import ClientsApi, RolesApi, ClientRoleMappingsApi
        self.realm = realm
        self._clients = clients_api or ClientsApi()
        self._roles = roles_api or RolesApi()
        self._mappings = mappings_api or ClientRoleMappingsApi()
        clients = self._clients.get_clients(realm, client_id=CLIENT_ID)
        clients = [c for c in clients if c.client_id == CLIENT_ID]
        if not clients:
            raise RoleError(f"client '{CLIENT_ID}' not found in realm {realm}")
        self.client_uuid = clients[0].id
        self._by_name: Dict[str, object] = {}
        first, page = 0, 500
        while True:
            batch = self._roles.get_client_roles(realm, self.client_uuid, first=first, max=page)
            self._by_name.update({r.name: r for r in batch})
            if len(batch) < page:
                break
            first += page
        log.info("Role backend: keycloak (client %s, %d roles available)", CLIENT_ID, len(self._by_name))

    def resolve(self, wanted):
        return _resolve(wanted, self._by_name)

    def current(self, group_id: str) -> set:
        return {r.name for r in self._mappings.get_group_role_mappings_client(self.realm, group_id, self.client_uuid)}

    def assign(self, group_id: str, names: List[str]) -> None:
        # Return value ignored on purpose: HTTP errors raise, and the result is verified by reading back.
        self._mappings.post_group_role_mappings_client(
            self.realm, group_id, self.client_uuid, [self._by_name[n] for n in names])
        missing = set(names) - self.current(group_id)
        if missing:
            raise RoleError(f"roles not present after assignment: {sorted(missing)}")


class AccessManagementRoles:
    kind = "access-management"

    def __init__(self, api=None):
        from CheckmarxPythonSDK.CxOne.accessManagementAPI import AccessManagementAPI
        self._api = api or AccessManagementAPI()
        self._names = {r.name for r in self._api.retrieve_roles()}
        log.info("Role backend: access-management (%d roles available)", len(self._names))

    def resolve(self, wanted):
        return _resolve(wanted, self._names)

    def current(self, group_id: str) -> set:
        return set(self._api.retrieve_entity_base_roles(group_id).base_roles or [])

    def assign(self, group_id: str, names: List[str]) -> None:
        from CheckmarxPythonSDK.CxOne.dto.BaseRolesRequest import BaseRolesRequest
        self._api.assign_base_roles_by_role_name(BaseRolesRequest(baseRoles=list(names)), group_id)
        missing = set(names) - self.current(group_id)
        if missing:
            raise RoleError(f"roles not present after assignment: {sorted(missing)}")


@contextmanager
def _quiet_sdk():
    lg = logging.getLogger("CheckmarxPythonSDK.api_client")
    old = lg.level
    lg.setLevel(logging.CRITICAL)  # the probe below is allowed to get a 400 without alarming the log
    try:
        yield
    finally:
        lg.setLevel(old)


def make_backend(kind: str, realm: str):
    if kind in ("auto", "access-management"):
        try:
            with _quiet_sdk():
                return AccessManagementRoles()
        except ValueError as exc:
            if kind == "access-management" or "Phase 2" not in str(exc):
                raise
            log.info("Access Management Phase 2 is not available on this tenant; using Keycloak role mappings")
    return KeycloakRoles(realm)
