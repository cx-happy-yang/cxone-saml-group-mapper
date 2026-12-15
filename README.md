# cxone-saml-group-mapper

Maps Microsoft Entra ID groups to Checkmarx One for a SAML identity provider. For each Entra group it
(1) creates a CxOne group of the same name if missing and (2) adds a SAML **Advanced Attribute to Group**
mapper (`saml-advanced-group-idp-mapper`) that puts users in that group when the SAML assertion's group claim
contains the Entra group's object ID. Reruns are idempotent (mapper name = `entra-<objectId>`).
Dry-run by default.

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
Useful options: `--name-prefix CX-`, `--include-regex`, `--security-only`, `--no-create-groups`,
`--match-on name` (only if Entra emits display names), `--claim`, `--sync-mode`.
Exit code 1 if any item failed. Mapping gives group membership only; assign roles to the CxOne groups separately.

## Notes on CheckmarxPythonSDK (as of review)
- `IdentityProvidersApi.post_instances/post_mappers` return `False` on success (expect 200, Keycloak sends 201); `put_instance`/`delete_instance` likewise (204). This tool ignores those return values and verifies by reading back.
- `IdentityProviderRepresentation.from_dict` fails on newer Keycloak (`unexpected keyword 'types'`), so `get_instances/get_instance` raise; this tool uses a raw call. Most Keycloak DTOs use the same strict `cls(**data)` pattern.
