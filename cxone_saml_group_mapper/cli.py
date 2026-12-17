import argparse
import csv
import logging
import os
import sys
from collections import Counter
from datetime import datetime

from . import __version__, claimcheck, roles as roles_mod, sync
from .entra import EntraClient, filter_groups, read_groups_csv

log = logging.getLogger("cxone_saml_group_mapper")


def parse_args(argv=None):
    p = argparse.ArgumentParser(
        prog="cxone-saml-group-mapper",
        description="Create CxOne groups (with roles) and SAML group mappers from Microsoft Entra ID groups. "
                    "Dry-run unless --apply is given.")
    p.add_argument("--alias", required=True, help="Alias of the SAML identity provider in CxOne")
    p.add_argument("--claim", default=sync.DEFAULT_CLAIM, help="SAML attribute name carrying group membership "
                   "(default: %(default)s)")
    p.add_argument("--match-on", choices=["auto", "id", "name"], default="auto",
                   help="What the SAML groups claim carries. auto (default) reads the Entra app's group-claim "
                        "settings and picks id (object IDs) or name (display names); stops if it cannot decide. "
                        "With --groups-csv and no Entra credentials auto falls back to id.")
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
    p.add_argument("--roles", nargs="+", metavar="ROLE",
                   help="CxOne role names to assign to every group the tool sets up (quote names with spaces)")
    p.add_argument("--roles-file", help="Text file with one role name per line ('#' starts a comment)")
    p.add_argument("--roles-backend", choices=["auto", "keycloak", "access-management"], default="auto",
                   help="Which CxOne role model to use (default: detect)")
    p.add_argument("--reconcile-roles", action="store_true",
                   help="Also add missing roles to groups that are already fully set up (add-only)")
    p.add_argument("--check-claim", action="store_true",
                   help="Do not map anything: read the Entra app's group-claim settings and say whether the SAML "
                        "assertion carries group object IDs or names (and which --match-on to use)")
    p.add_argument("--app-id", help="Entra application (client) ID of the SAML app for --check-claim "
                                    "(default: AZURE_CLIENT_ID)")
    p.add_argument("--report", help="Write the plan/result CSV here (default: reports/run-<timestamp>.csv, next to the log)")
    p.add_argument("--log-file", help="Write the detailed log here (default: logs/run-<timestamp>.log)")
    p.add_argument("--apply", action="store_true", help="Actually create groups, roles and mappers")
    p.add_argument("-v", "--verbose", action="store_true", help="Show debug messages on the console too")
    return p.parse_args(argv)


class _NoHttpLib(logging.Filter):
    def filter(self, record):
        return not record.name.startswith(("httpx", "httpcore"))


def setup_logging(log_file: str, verbose: bool) -> None:
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(logging.DEBUG)
    console = logging.StreamHandler()
    console.setLevel(logging.DEBUG if verbose else logging.INFO)
    console.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    console.addFilter(_NoHttpLib())  # one line per HTTP request is far too chatty for 500 groups
    root.addHandler(console)
    os.makedirs(os.path.dirname(os.path.abspath(log_file)), exist_ok=True)
    fh = logging.FileHandler(log_file, encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
    root.addHandler(fh)
    # Request lines (method + URL) are kept in the file as an audit trail; headers and bodies are never logged.
    logging.getLogger("httpx").setLevel(logging.INFO)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("msal").setLevel(logging.WARNING)  # its debug output echoes token responses (masked)


def main(argv=None) -> int:
    args = parse_args(argv)
    stamp = f"{datetime.now():%Y%m%d-%H%M%S}"
    log_file = args.log_file or f"logs/run-{stamp}.log"
    report_file = None if args.check_claim else (args.report or f"reports/run-{stamp}.csv")
    setup_logging(log_file, args.verbose)
    log.info("cxone-saml-group-mapper %s; mode=%s; log file: %s", __version__,
             "APPLY" if args.apply else "DRY RUN", log_file)
    log.debug("arguments: %s", {k: v for k, v in vars(args).items()})  # no secrets are ever passed as arguments

    missing = [] if (args.groups_csv and not args.check_claim) else [
        k for k in ("AZURE_TENANT_ID", "AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET") if not os.environ.get(k)]
    if missing:
        log.error("Missing environment variables: %s", ", ".join(missing))
        return 2

    wanted_roles = roles_mod.normalize((args.roles or []) + (roles_mod.read_roles_file(args.roles_file)
                                                            if args.roles_file else []))
    if args.reconcile_roles and not wanted_roles:
        log.error("--reconcile-roles needs --roles or --roles-file")
        return 2

    from CheckmarxPythonSDK.CxOne import GroupsApi, IdentityProvidersApi
    from CheckmarxPythonSDK.CxOne.config import construct_configuration
    realm = construct_configuration().tenant_name
    groups_api, idp_api = GroupsApi(), IdentityProvidersApi()
    log.info("CxOne realm: %s; identity provider alias: %s", realm, args.alias)

    # Raw call: the SDK's IdentityProviderRepresentation.from_dict used to reject fields newer Keycloak returns.
    resp = idp_api.api_client.call_api("GET", f"{idp_api.base_url}/{realm}/identity-provider/instances/{args.alias}")
    if resp.json().get("providerId") != "saml":
        log.error("Identity provider '%s' is not a SAML provider", args.alias)
        return 2

    if args.check_claim:
        entra = EntraClient(os.environ["AZURE_TENANT_ID"], os.environ["AZURE_CLIENT_ID"], os.environ["AZURE_CLIENT_SECRET"])
        verdict = claimcheck.run_check(entra, args.app_id or os.environ["AZURE_CLIENT_ID"],
                                       idp_api.get_mappers(realm, args.alias), args.claim)
        print("SAML group claim check:")
        for n in verdict.notes:
            print(f"  - {n}")
            log.info("claim check: %s", n)
        print(f"Group claim carries: {verdict.emits.upper()}" +
              (f"  ->  run with --match-on {verdict.suggested_match_on}" if verdict.suggested_match_on else ""))
        log.info("claim check verdict: emits=%s suggested --match-on=%s", verdict.emits, verdict.suggested_match_on)
        print(f"Log: {log_file}")
        return 0 if verdict.suggested_match_on else 1

    match_on = args.match_on
    if match_on == "auto":
        have_entra = all(os.environ.get(k) for k in ("AZURE_TENANT_ID", "AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET"))
        if not have_entra:
            match_on = "id"
            log.warning("--match-on auto: no Entra credentials, cannot read the claim settings; assuming group "
                        "object IDs (id). Verify with --check-claim.")
        else:
            entra_c = EntraClient(os.environ["AZURE_TENANT_ID"], os.environ["AZURE_CLIENT_ID"], os.environ["AZURE_CLIENT_SECRET"])
            try:
                match_on = claimcheck.auto_match_on(entra_c, args.app_id or os.environ["AZURE_CLIENT_ID"],
                                                    idp_api.get_mappers(realm, args.alias), args.claim)
            except RuntimeError as exc:
                log.error("Cannot determine what the SAML groups claim carries: %s", exc)
                log.error("Nothing was changed. Pass --match-on id|name explicitly to override.")
                return 2
        print(f"Group claim matching: {match_on} (auto-detected)" if have_entra else f"Group claim matching: {match_on} (assumed)")

    # Roles are validated first, so a typo stops the run before anything is read or changed.
    backend = None
    if wanted_roles:
        backend = roles_mod.make_backend(args.roles_backend, realm)
        found, missing_roles = backend.resolve(wanted_roles)
        for name, close in missing_roles:
            log.error("Role '%s' does not exist in CxOne%s", name, f" (did you mean: {', '.join(close)}?)" if close else "")
        if missing_roles:
            log.error("%d of %d requested roles do not exist; nothing was changed", len(missing_roles), len(wanted_roles))
            return 2
        wanted_roles = found
        log.info("Roles verified, all %d exist in CxOne: %s", len(wanted_roles), wanted_roles)

    if args.groups_csv:
        groups = filter_groups(read_groups_csv(args.groups_csv), args.name_prefix, args.include_regex)
        log.info("Read %d groups from %s", len(groups), args.groups_csv)
    else:
        entra = EntraClient(os.environ["AZURE_TENANT_ID"], os.environ["AZURE_CLIENT_ID"], os.environ["AZURE_CLIENT_SECRET"])
        groups = entra.list_groups(args.name_prefix, args.security_only, args.include_regex)
        log.info("Read %d groups from Microsoft Entra ID", len(groups))
    print(f"Entra groups selected: {len(groups)}")

    cx_groups = sync.fetch_all_groups(groups_api, realm)
    mappers = idp_api.get_mappers(realm, args.alias)
    log.info("CxOne currently has %d top-level groups and %d mappers on '%s'", len(cx_groups), len(mappers), args.alias)
    items = sync.build_plan(groups, cx_groups, mappers, args.create_groups, args.claim, match_on)
    if backend:
        sync.plan_roles(items, backend, wanted_roles, args.reconcile_roles)

    if args.apply:
        sync.apply_plan(items, groups_api, idp_api, realm, args.alias, args.claim, match_on, args.sync_mode,
                        args.mapper_type, backend)
        sync.verify(items, groups_api, idp_api, realm, args.alias)
    else:
        print("DRY RUN (no changes). Re-run with --apply to execute.")

    counts = Counter(i.status for i in items)
    for status, n in sorted(counts.items()):
        print(f"  {status}: {n}")
    if wanted_roles:
        n_roles = sum(len(i.roles_added if args.apply else i.roles_to_add) for i in items)
        print(f"  role assignments {'made' if args.apply else 'planned'}: {n_roles}")
    log.info("summary: %s", dict(counts))
    for i in items:
        if i.status == "failed":
            log.error("FAILED [%s]: %s", i.cx_name, i.detail)
    if report_file:
        os.makedirs(os.path.dirname(os.path.abspath(report_file)), exist_ok=True)
        with open(report_file, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["entra_object_id", "entra_display_name", "cxone_group", "create_group", "create_mapper",
                        "roles_to_add", "roles_added", "status", "detail"])
            for i in items:
                w.writerow([i.entra.object_id, i.entra.display_name, i.cx_name, i.create_group, i.create_mapper,
                            "|".join(i.roles_to_add), "|".join(i.roles_added), i.status, i.detail])
        print(f"Report: {report_file}")
    print(f"Log: {log_file}")
    return 1 if counts.get("failed") else 0


if __name__ == "__main__":
    sys.exit(main())
