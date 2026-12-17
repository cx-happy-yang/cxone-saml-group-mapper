"""Find out what the SAML *groups claim* of the Entra app will carry (object IDs, names, sAMAccountName ...).

Reads only configuration through Microsoft Graph (the app registration's ``groupMembershipClaims`` and
``optionalClaims.saml2Token``) plus the groups' sync attributes. It is a strong hint, not proof: a captured real
SAML assertion is the final word.
"""
import logging
import re
from dataclasses import dataclass, field
from typing import List, Optional

log = logging.getLogger(__name__)
GUID = re.compile(r"^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$")
GRAPH = "https://graph.microsoft.com/v1.0"

# optionalClaims.saml2Token[groups].additionalProperties flags -> meaning
SAM_FLAGS = {"sam_account_name", "dns_domain_and_sam_account_name", "netbios_domain_and_sam_account_name"}


@dataclass
class Verdict:
    emits: str                         # "id" | "name" | "sam" | "none" | "unknown"
    suggested_match_on: Optional[str]  # value for --match-on, or None if the tool cannot match
    notes: List[str] = field(default_factory=list)


def describe_group_claim(app: dict, groups: List[dict], existing_values: List[str]) -> Verdict:
    notes: List[str] = []
    gmc = app.get("groupMembershipClaims") or "None"
    saml = [c for c in ((app.get("optionalClaims") or {}).get("saml2Token") or []) if c.get("name") == "groups"]
    flags = set(f for c in saml for f in (c.get("additionalProperties") or []))
    synced = sum(1 for g in groups if g.get("onPremisesSyncEnabled"))
    cloud = len(groups) - synced
    notes.append(f"groupMembershipClaims = {gmc}")
    notes.append(f"SAML groups claim extra properties = {sorted(flags) or 'none (default)'}")
    notes.append(f"groups in tenant: {len(groups)} ({cloud} cloud-only, {synced} synced from on-premises AD)")

    if gmc == "None" and not saml:
        return Verdict("none", None, notes + ["The app sends NO group claim; users will not be mapped to any group."])
    if gmc == "ApplicationGroup":
        notes.append("Only groups ASSIGNED to the enterprise app are emitted; assign every group you map.")
    if gmc == "DirectoryRole":
        notes.append("Only directory roles are emitted, not groups.")

    if flags & SAM_FLAGS:
        notes.append("sAMAccountName options only apply to groups synced from on-premises AD; cloud-only groups "
                     "are not covered by them (Microsoft docs).")
        v = Verdict("sam", None, notes)
        v.notes.append("The tool currently matches on object ID or display name only (--match-on id|name); "
                       "it cannot build sAMAccountName mappers yet.")
    elif "cloud_displayname" in flags:
        v = Verdict("name", "name", notes)
        v.notes.append("Cloud-only groups are emitted by DISPLAY NAME -> use --match-on name.")
        if synced:
            v.notes.append(f"{synced} synced groups are in the tenant; their emitted value may differ from the display name.")
    else:
        v = Verdict("id", "id", notes)
        v.notes.append("Default: groups are emitted by OBJECT ID -> use --match-on id (the tool's default).")

    if existing_values:
        n_guid = sum(1 for x in existing_values if GUID.match(x))
        v.notes.append(f"Existing CxOne mappers on this IdP match {n_guid} GUID value(s) and "
                       f"{len(existing_values) - n_guid} other value(s).")
        if v.suggested_match_on == "id" and n_guid < len(existing_values):
            v.notes.append("WARNING: some existing mappers use non-GUID values, which does not fit an object-ID claim.")
        if v.suggested_match_on == "name" and n_guid:
            v.notes.append("WARNING: existing mappers use GUID values, which does not fit a display-name claim.")
    v.notes.append("This is read from the app configuration; confirm with one real SAML assertion before a big rollout.")
    return v


def run_check(entra, app_id: str, mappers, claim: str) -> Verdict:
    """entra: EntraClient. mappers: IdP mappers already read from CxOne."""
    try:
        app = entra._get(f"{GRAPH}/applications(appId='{app_id}')",
                         {"$select": "displayName,groupMembershipClaims,optionalClaims,identifierUris"})
    except Exception as exc:
        raise RuntimeError(f"cannot read application {app_id} from Microsoft Graph ({exc}); "
                           f"the Entra app may need the Application.Read.All permission") from exc
    groups, url, params = [], f"{GRAPH}/groups", {"$select": "displayName,onPremisesSyncEnabled", "$top": "999"}
    while url:
        page = entra._get(url, params)
        groups += page.get("value", [])
        url, params = page.get("@odata.nextLink"), None
    values = []
    for m in mappers:
        c = m.config or {}
        if m.identity_provider_mapper == "saml-groups-idp-mapper" and c.get("attribute.name") == claim:
            values.append(c.get("attribute.value", ""))
    log.info("Checking app '%s' (%s)", app.get("displayName"), app_id)
    return describe_group_claim(app, groups, values)


def auto_match_on(entra, app_id: str, mappers, claim: str) -> str:
    """Pick --match-on from the app configuration, or raise RuntimeError if it cannot be decided safely.

    Failing is deliberate: guessing wrong would create mappers that look fine but never match a login.
    """
    verdict = run_check(entra, app_id, mappers, claim)
    for n in verdict.notes:
        log.info("claim check: %s", n)
        if n.startswith("WARNING"):
            log.warning("claim check: %s", n)
    if not verdict.suggested_match_on:
        raise RuntimeError("the SAML groups claim carries '%s', which this tool cannot map; see the log. "
                           "Fix the claim or choose --match-on explicitly" % verdict.emits)
    log.info("Group claim carries %s -> using --match-on %s (auto-detected)", verdict.emits.upper(),
             verdict.suggested_match_on)
    return verdict.suggested_match_on
