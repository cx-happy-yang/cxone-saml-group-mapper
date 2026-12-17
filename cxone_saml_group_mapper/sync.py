"""Plan and apply Entra group -> CxOne group + SAML IdP mapper."""
import json
import logging
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .entra import EntraGroup

log = logging.getLogger(__name__)

DEFAULT_CLAIM = "http://schemas.microsoft.com/ws/2008/06/identity/claims/groups"
# Checkmarx "SAML Attribute to Groups": one attribute value -> one group (what CxOne admins create by hand).
CLASSIC = "saml-groups-idp-mapper"
# Keycloak "Advanced Attribute to Group".
ADVANCED = "saml-advanced-group-idp-mapper"
MAPPER_TYPES = {"classic": CLASSIC, "advanced": ADVANCED}
MAPPER_SUFFIX = "-group-mapper"


def mapper_name(cx_name: str) -> str:
    # Named after the CxOne group so admins can read it. Reruns stay idempotent because an existing mapper for
    # the same claim value is detected by its config (any name), not by this name.
    return f"{cx_name}{MAPPER_SUFFIX}"


def cx_group_name(g: EntraGroup) -> str:
    return g.display_name.replace("/", "-").strip()


@dataclass
class Item:
    entra: EntraGroup
    cx_name: str
    create_group: bool = False
    create_mapper: bool = False
    status: str = "planned"   # planned | up-to-date | skipped | created | updated | failed
    detail: str = ""
    group_id: Optional[str] = None
    roles_to_add: List[str] = field(default_factory=list)
    roles_added: List[str] = field(default_factory=list)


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


def build_plan(entra_groups: List[EntraGroup], cx_group_names: Dict[str, str], mappers, create_groups: bool = True,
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
        it.group_id = cx_group_names.get(it.cx_name)
        if not exists and not create_groups:
            it.status, it.detail = "skipped", "CxOne group missing and --no-create-groups set"
            continue
        bound = bindings.get((claim, match_value(g, match_on)))
        if bound and f"/{it.cx_name}" in bound:
            it.create_mapper, it.detail = False, "already covered by an existing mapper"
        elif bound:
            it.status = "skipped"
            it.detail = f"value already mapped to {sorted(bound)} by an existing mapper (conflict)"
            continue
        elif mapper_name(it.cx_name) in mapper_names:
            it.status = "skipped"
            it.detail = f"a mapper named '{mapper_name(it.cx_name)}' already exists with a different value (conflict)"
            continue
        else:
            it.create_mapper = True
        it.create_group = not exists
        if not it.create_group and not it.create_mapper:
            it.status = "up-to-date"
    for it in items:
        log.info("plan [%s] entra=%s -> %s%s", it.cx_name, it.entra.object_id, it.status,
                 f" ({it.detail})" if it.detail else "")
        log.debug("plan [%s] create_group=%s create_mapper=%s existing_group_id=%s",
                  it.cx_name, it.create_group, it.create_mapper, it.group_id)
    return items


def plan_roles(items: List[Item], backend, wanted: List[str], reconcile: bool = False) -> None:
    """Work out which roles each group still needs (add-only).

    In scope: every group the tool sets up in this run (group or mapper missing). With ``reconcile`` also groups
    that are already fully set up. Groups that are skipped (conflict, duplicate) never get roles.
    """
    for it in items:
        if it.status not in ("planned", "up-to-date"):
            continue
        if not (it.create_group or it.create_mapper or reconcile):
            continue
        have = backend.current(it.group_id) if it.group_id else set()
        it.roles_to_add = [r for r in wanted if r not in have]
        log.info("plan [%s] roles wanted=%s already present=%s to add=%s", it.cx_name, wanted,
                 sorted(set(wanted) & have), it.roles_to_add)
        if it.roles_to_add and it.status == "up-to-date":
            it.status, it.detail = "planned", "roles missing (--reconcile-roles)"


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


def fetch_all_groups(groups_api, realm: str, page: int = 100) -> Dict[str, str]:
    """Top-level CxOne groups as {name: id}."""
    out, first = {}, 0
    while True:
        batch = groups_api.get_groups_by_realm(realm, brief_representation=True, first=first, max=page)
        out.update({b.name: b.id for b in batch})
        if len(batch) < page:
            return out
        first += page


def _find_group_id(groups_api, realm: str, name: str) -> str:
    for g in groups_api.get_groups_by_realm(realm, brief_representation=True, search=name, exact="true", max=100):
        if g.name == name:
            return g.id
    gid = fetch_all_groups(groups_api, realm).get(name)
    if not gid:
        raise RuntimeError(f"group '{name}' not found right after creating it")
    return gid


def create_group(groups_api, realm: str, name: str) -> str:
    """Create a top-level group and return its id.

    Keycloak answers 201 with a Location header ending in the new id, which saves one lookup request per group.
    (POST /groups ignores role fields: roles need their own call.) Falls back to a lookup if the header is missing.
    """
    resp = groups_api.api_client.call_api("POST", f"{groups_api.base_url}/{realm}/groups", json={"name": name})
    gid = (resp.headers.get("location") or "").rstrip("/").rsplit("/", 1)[-1]
    return gid or _find_group_id(groups_api, realm, name)


def apply_plan(items: List[Item], groups_api, idp_api, realm: str, alias: str, claim: str,
               match_on: str, sync_mode: str, kind: str = "classic", roles_backend=None) -> None:
    """Per group: create group -> assign roles (verified) -> create mapper last.

    The mapper goes last on purpose: if anything before it fails, no mapper exists, so the next run sees the group as
    not yet set up and finishes the job (including the roles).
    """
    from CheckmarxPythonSDK.CxOne.KeycloakAPI.dto.IdentityProviderMapperRepresentation import (
        IdentityProviderMapperRepresentation,
    )
    todo = [i for i in items if i.status == "planned"]
    for n, it in enumerate(todo, 1):
        tag = f"[{it.cx_name}] ({n}/{len(todo)})"
        try:
            if it.create_group:
                it.group_id = create_group(groups_api, realm, it.cx_name)
                log.info("%s created group id=%s", tag, it.group_id)
            if it.roles_to_add:
                roles_backend.assign(it.group_id, it.roles_to_add)
                it.roles_added = list(it.roles_to_add)
                log.info("%s assigned and verified roles %s", tag, it.roles_added)
            if it.create_mapper:
                # The SDK's post_mappers() used to return False on success (200 vs 201); the return value is
                # ignored and the result is verified afterwards.
                idp_api.post_mappers(realm, alias, IdentityProviderMapperRepresentation(
                    name=mapper_name(it.cx_name),
                    identity_provider_alias=alias,
                    identity_provider_mapper=MAPPER_TYPES[kind],
                    config=mapper_config(it.entra, it.cx_name, claim, match_on, sync_mode, kind),
                ))
                log.info("%s created %s mapper %s", tag, MAPPER_TYPES[kind], mapper_name(it.cx_name))
            it.status = "created" if (it.create_group or it.create_mapper) else "updated"
        except Exception as exc:  # keep going; report every failure at the end
            it.status, it.detail = "failed", str(exc)[:300]
            log.error("%s FAILED: %s%s", tag, it.detail,
                      " (mapper not created; a rerun will retry this group)" if it.create_mapper else "")
            log.debug("%s traceback", tag, exc_info=True)


def verify(items: List[Item], groups_api, idp_api, realm: str, alias: str) -> List[Item]:
    groups = fetch_all_groups(groups_api, realm)
    mappers = {m.name for m in idp_api.get_mappers(realm, alias)}
    log.info("verify: %d groups and %d mappers present in CxOne", len(groups), len(mappers))
    bad = []
    for it in items:
        if it.status == "created" and (it.cx_name not in groups or mapper_name(it.cx_name) not in mappers):
            it.status, it.detail = "failed", "not found after creation"
            log.error("[%s] verification failed: group or mapper missing after creation", it.cx_name)
            bad.append(it)
    return bad
