"""Plan and apply Entra group -> CxOne group + SAML IdP mapper."""
import json
import logging
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from .entra import EntraGroup

log = logging.getLogger(__name__)

DEFAULT_CLAIM = "http://schemas.microsoft.com/ws/2008/06/identity/claims/groups"
# Checkmarx "SAML Attribute to Groups": one attribute value -> one group (what CxOne admins create by hand).
CLASSIC = "saml-groups-idp-mapper"
# Keycloak "Advanced Attribute to Group".
ADVANCED = "saml-advanced-group-idp-mapper"
MAPPER_TYPES = {"classic": CLASSIC, "advanced": ADVANCED}
MAPPER_PREFIX = "entra-"


def mapper_name(g: EntraGroup) -> str:
    # Keyed on the immutable object id so reruns are idempotent even if the group is renamed.
    return f"{MAPPER_PREFIX}{g.object_id}"


def cx_group_name(g: EntraGroup) -> str:
    return g.display_name.replace("/", "-").strip()


@dataclass
class Item:
    entra: EntraGroup
    cx_name: str
    create_group: bool = False
    create_mapper: bool = False
    status: str = "planned"   # planned | up-to-date | skipped | created | failed
    detail: str = ""


def existing_bindings(mappers) -> Dict[Tuple[str, str], set]:
    """(claim, value) -> {group paths} for every group mapper already on the IdP, whatever its name."""
    out: Dict[Tuple[str, str], set] = {}
    for m in mappers:
        cfg = m.config or {}
        if m.identity_provider_mapper == CLASSIC and cfg.get("attribute.name") and cfg.get("attribute.value"):
            out.setdefault((cfg["attribute.name"], cfg["attribute.value"]), set()).add(cfg.get("attribute.groups", ""))
        elif m.identity_provider_mapper == ADVANCED:
            try:
                for kv in json.loads(cfg.get("attributes") or "[]"):
                    out.setdefault((kv["key"], kv["value"]), set()).add(cfg.get("group", ""))
            except (ValueError, KeyError, TypeError):
                log.warning("Cannot parse advanced mapper %s, ignoring it for duplicate detection", m.name)
    return out


def match_value(g: EntraGroup, match_on: str) -> str:
    return g.object_id if match_on == "id" else g.display_name


def build_plan(entra_groups: List[EntraGroup], cx_group_names: set, mappers, create_groups: bool = True,
               claim: str = DEFAULT_CLAIM, match_on: str = "id") -> List[Item]:
    mapper_names = {m.name for m in mappers}
    bindings = existing_bindings(mappers)
    items, seen = [], {}
    for g in sorted(entra_groups, key=lambda x: (x.display_name.lower(), x.object_id)):
        it = Item(g, cx_group_name(g))
        items.append(it)
        if it.cx_name in seen:  # Entra allows duplicate display names, CxOne does not
            it.status, it.detail = "skipped", f"duplicate display name (also {seen[it.cx_name]})"
            continue
        seen[it.cx_name] = g.object_id
        exists = it.cx_name in cx_group_names
        if not exists and not create_groups:
            it.status, it.detail = "skipped", "CxOne group missing and --no-create-groups set"
            continue
        bound = bindings.get((claim, match_value(g, match_on)))
        if mapper_name(g) in mapper_names:
            it.create_mapper = False
        elif bound and f"/{it.cx_name}" in bound:
            it.create_mapper, it.detail = False, "already covered by an existing mapper"
        elif bound:
            it.status = "skipped"
            it.detail = f"value already mapped to {sorted(bound)} by an existing mapper (conflict)"
            continue
        else:
            it.create_mapper = True
        it.create_group = not exists
        if not it.create_group and not it.create_mapper:
            it.status = "up-to-date"
    return items


def mapper_config(g: EntraGroup, cx_name: str, claim: str, match_on: str, sync_mode: str,
                  kind: str = "classic") -> Dict[str, str]:
    value = match_value(g, match_on)
    if kind == "advanced":
        return {
            "syncMode": sync_mode,
            "attributes": json.dumps([{"key": claim, "value": value}]),
            "are.attribute.values.regex": "false",
            "group": f"/{cx_name}",
        }
    return {
        "syncMode": sync_mode,
        "attribute.name": claim,
        "attribute.value": value,
        "attribute.groups": f"/{cx_name}",
        "attribute.groups.creation": "false",
        "override.user.groups": "false",
    }


def fetch_all_groups(groups_api, realm: str, page: int = 100) -> set:
    names, first = set(), 0
    while True:
        batch = groups_api.get_groups_by_realm(realm, brief_representation=True, first=first, max=page)
        names.update(b.name for b in batch)
        if len(batch) < page:
            return names
        first += page


def apply_plan(items: List[Item], groups_api, idp_api, realm: str, alias: str, claim: str,
               match_on: str, sync_mode: str, kind: str = "classic") -> None:
    from CheckmarxPythonSDK.CxOne.KeycloakAPI.dto.GroupRepresentation import GroupRepresentation
    from CheckmarxPythonSDK.CxOne.KeycloakAPI.dto.IdentityProviderMapperRepresentation import (
        IdentityProviderMapperRepresentation,
    )
    for it in items:
        if it.status != "planned":
            continue
        try:
            if it.create_group:
                groups_api.post_groups(realm, GroupRepresentation(name=it.cx_name))
            if it.create_mapper:
                # The SDK's post_mappers() returns False on success (it expects 200, Keycloak sends 201),
                # so the return value is ignored; HTTP errors raise and results are verified afterwards.
                idp_api.post_mappers(realm, alias, IdentityProviderMapperRepresentation(
                    name=mapper_name(it.entra),
                    identity_provider_alias=alias,
                    identity_provider_mapper=MAPPER_TYPES[kind],
                    config=mapper_config(it.entra, it.cx_name, claim, match_on, sync_mode, kind),
                ))
            it.status = "created"
        except Exception as exc:  # keep going; report every failure at the end
            it.status, it.detail = "failed", str(exc)[:300]
            log.error("%s: %s", it.cx_name, it.detail)


def verify(items: List[Item], groups_api, idp_api, realm: str, alias: str) -> List[Item]:
    groups = fetch_all_groups(groups_api, realm)
    mappers = {m.name for m in idp_api.get_mappers(realm, alias)}
    bad = []
    for it in items:
        if it.status == "created" and (it.cx_name not in groups or mapper_name(it.entra) not in mappers):
            it.status, it.detail = "failed", "not found after creation"
            bad.append(it)
    return bad
