import argparse
import csv
import logging
import os
import sys
from collections import Counter

from .entra import EntraClient, filter_groups, read_groups_csv
from . import sync


def parse_args(argv=None):
    p = argparse.ArgumentParser(
        prog="cxone-saml-group-mapper",
        description="Create CxOne groups and SAML group mappers from Microsoft Entra ID groups. "
                    "Dry-run unless --apply is given.")
    p.add_argument("--alias", required=True, help="Alias of the SAML identity provider in CxOne")
    p.add_argument("--claim", default=sync.DEFAULT_CLAIM, help="SAML attribute name carrying group membership "
                   "(default: %(default)s)")
    p.add_argument("--match-on", choices=["id", "name"], default="id",
                   help="Entra sends group object IDs by default (id). Use 'name' only if the app "
                        "is configured to emit group display names.")
    p.add_argument("--sync-mode", choices=["FORCE", "INHERIT", "IMPORT", "LEGACY"], default="FORCE",
                   help="Mapper sync mode (FORCE re-evaluates membership on every login)")
    p.add_argument("--mapper-type", choices=["classic", "advanced"], default="classic",
                   help="classic = Checkmarx 'SAML Attribute to Groups' (saml-groups-idp-mapper, default, same as "
                        "hand-made mappers); advanced = Keycloak 'Advanced Attribute to Group'")
    p.add_argument("--groups-csv", help="Read groups from a CSV (columns id,displayName) instead of Microsoft Graph")
    p.add_argument("--name-prefix", help="Only Entra groups whose display name starts with this")
    p.add_argument("--include-regex", help="Only Entra groups whose display name matches this regex")
    p.add_argument("--security-only", action="store_true", help="Skip Microsoft 365/mail groups")
    p.add_argument("--no-create-groups", dest="create_groups", action="store_false",
                   help="Only map to CxOne groups that already exist")
    p.add_argument("--report", help="Write the plan/result to this CSV file")
    p.add_argument("--apply", action="store_true", help="Actually create groups and mappers")
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(levelname)s %(message)s")
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)  # one INFO line per request is too chatty for 500 groups
    missing = [] if args.groups_csv else [
        k for k in ("AZURE_TENANT_ID", "AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET") if not os.environ.get(k)]
    if missing:
        print(f"Missing environment variables: {', '.join(missing)}", file=sys.stderr)
        return 2

    from CheckmarxPythonSDK.CxOne import GroupsApi, IdentityProvidersApi
    from CheckmarxPythonSDK.CxOne.config import construct_configuration
    realm = construct_configuration().tenant_name
    groups_api, idp_api = GroupsApi(), IdentityProvidersApi()

    # Raw call: the SDK's IdentityProviderRepresentation.from_dict rejects fields newer Keycloak returns.
    resp = idp_api.api_client.call_api("GET", f"{idp_api.base_url}/{realm}/identity-provider/instances/{args.alias}")
    if resp.json().get("providerId") != "saml":
        print(f"Identity provider '{args.alias}' is not a SAML provider", file=sys.stderr)
        return 2

    if args.groups_csv:
        groups = filter_groups(read_groups_csv(args.groups_csv), args.name_prefix, args.include_regex)
    else:
        entra = EntraClient(os.environ["AZURE_TENANT_ID"], os.environ["AZURE_CLIENT_ID"], os.environ["AZURE_CLIENT_SECRET"])
        groups = entra.list_groups(args.name_prefix, args.security_only, args.include_regex)
    print(f"Entra groups selected: {len(groups)}")

    items = sync.build_plan(
        groups,
        sync.fetch_all_groups(groups_api, realm),
        idp_api.get_mappers(realm, args.alias),
        args.create_groups, args.claim, args.match_on,
    )
    if args.apply:
        sync.apply_plan(items, groups_api, idp_api, realm, args.alias, args.claim, args.match_on, args.sync_mode, args.mapper_type)
        sync.verify(items, groups_api, idp_api, realm, args.alias)
    else:
        print("DRY RUN (no changes). Re-run with --apply to execute.")

    for status, n in sorted(Counter(i.status for i in items).items()):
        print(f"  {status}: {n}")
    if args.report:
        with open(args.report, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["entra_object_id", "entra_display_name", "cxone_group", "create_group",
                        "create_mapper", "status", "detail"])
            for i in items:
                w.writerow([i.entra.object_id, i.entra.display_name, i.cx_name, i.create_group,
                            i.create_mapper, i.status, i.detail])
        print(f"Report: {args.report}")
    return 1 if any(i.status == "failed" for i in items) else 0


if __name__ == "__main__":
    sys.exit(main())
