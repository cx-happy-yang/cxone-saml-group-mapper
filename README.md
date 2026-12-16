# cxone-saml-group-mapper

Maps Microsoft Entra ID groups to Checkmarx One for a SAML identity provider. For each Entra group it
(1) creates a CxOne group of the same name if missing and (2) adds a SAML **Advanced Attribute to Group**
mapper that puts users in that group when the SAML assertion's group claim contains the Entra group's object ID.
Dry-run by default.

Mapper type (`--mapper-type`): `classic` (default) is Checkmarx's *SAML Attribute to Groups*
(`saml-groups-idp-mapper`), the same type as mappers created by hand in the CxOne UI; `advanced` is Keycloak's
*Advanced Attribute to Group*. (`custom-group-saml-idp-mapper` — one mapper for all groups — only works if Entra
sends group *names*, not IDs, so it is not used.)

**No duplicated effort:** before changing anything the tool reads the IdP's existing mappers. A group whose
claim/value is already mapped to the same CxOne group (by a hand-made mapper of either type, any name) is reported
`up-to-date`; one already mapped to a *different* group is `skipped` as a conflict. Mappers it creates are named
`entra-<objectId>`, so reruns are idempotent.

Libraries: `msal` + `httpx` (Microsoft Graph) and `CheckmarxPythonSDK` (CxOne IAM).

## Setup
1. Entra: App registration -> API permissions -> Microsoft Graph -> **Application** `Group.Read.All` -> grant admin consent. Create a client secret.
2. In the SAML enterprise app, add a **Groups claim** (Security groups or the groups you need) so assertions carry
   `http://schemas.microsoft.com/ws/2008/06/identity/claims/groups`. With >150 groups per user Entra stops
   sending groups ("group overage") — use "Groups assigned to the application" to avoid it.
3. `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`
4. `export AZURE_TENANT_ID=... AZURE_CLIENT_ID=... AZURE_CLIENT_SECRET=...`; CxOne credentials come from
   `~/.Checkmarx/config.ini` `[CxOne]` (tenant, server, IAM URL, API key).

## Run
```
.venv/bin/python -m cxone_saml_group_mapper --alias saml --report reports/plan.csv            # dry run
.venv/bin/python -m cxone_saml_group_mapper --alias saml --report reports/result.csv --apply  # execute
```
`--groups-csv file.csv` (columns `id,displayName`) reads groups from a file instead of Microsoft Graph, e.g. an
Entra portal export, or when Graph access is not available yet.
Useful options: `--name-prefix CX-`, `--include-regex`, `--security-only`, `--no-create-groups`,
`--match-on name` (only if Entra emits display names), `--claim`, `--sync-mode`.
Exit code 1 if any item failed. Mapping gives group membership only; assign roles to the CxOne groups separately.

## Notes on CheckmarxPythonSDK
`requirements.txt` pins the SDK to commit `87a48d7` of `cx-happy-yang/checkmarx-python-sdk`
(branch `fix/keycloak-idp-status-codes-and-lenient-dto`) because the next PyPI release is not out yet.
That commit fixes two bugs this tool otherwise has to work around: Keycloak mutating calls
(`post_mappers`, `post_instances`, ...) returned `False` on success (201/204 vs 200), and
`IdentityProvidersApi.get_instances/get_instance` raised on newer Keycloak (`unexpected keyword 'types'`).
The tool still verifies results by reading back, so it also works with older SDK versions.
Installing needs `git` and access to github.com. If the PyPI 1.9.6 SDK is already installed, pip will not replace it
(same version number): use `pip install --force-reinstall --no-deps -r requirements.txt`.
