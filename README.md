# cxone-saml-group-mapper

Maps **Microsoft Entra ID groups** to **Checkmarx One groups** for a SAML identity provider, in bulk.

For every Entra group it:

1. creates a CxOne group with the same name (if it does not exist yet),
2. optionally **assigns the CxOne roles you name** to that group (checked first, verified afterwards), and
3. adds a SAML group mapper to your identity provider, so a user whose SAML assertion contains that Entra group's
   **object ID** is placed in that CxOne group at login.

It is safe to run again and again: it never creates duplicates, and it does nothing unless you pass `--apply`.

> Roles are **added, never removed**. Without `--roles` the tool only manages group membership.

---

## Supported and unsupported Entra setups

| Entra SAML groups claim | Supported |
|---|---|
| Group **object ID** (Entra's default) | Yes (`--match-on id`) |
| Group **display name** ("Cloud-only group display names") | Yes (`--match-on name`) |
| **sAMAccountName** (also `DNSDomain\sAMAccountName` / `NetBIOSDomain\sAMAccountName`), used by enterprise tenants with groups synced from on-premises Active Directory | **No** |
| The app sends **no group claim** at all | **No** |

For the two unsupported cases the tool does not guess: with `--match-on auto` (the default) it stops with exit code 2
and an explanation in the console and the log, **before changing anything in CxOne**. Fix the claim in Entra
(SAML app → Single sign-on → Attributes & Claims → Groups claim) and run again. You can see the verdict at any time
with `--check-claim`. Forcing `--match-on id|name` skips the check and is only sensible if you know what the
assertion really carries.

## 1. What you need

| Item | Notes |
|---|---|
| Python 3.10+ (tested on 3.14) and `git` | `git` is needed because the SDK is installed from GitHub (see [Installation](#installation)) |
| An existing SAML identity provider in CxOne | Created already; you need its **alias** (CxOne → Settings → Identity Providers) |
| A CxOne API key or OAuth client of an admin | Must be allowed to manage identity providers and groups |
| An Entra app registration | Used to read groups through Microsoft Graph (setup below) |

### Entra setup (once, about 5 minutes)

1. **Entra admin center → App registrations** → pick an existing app or **New registration** (single tenant).
   Note the **Directory (tenant) ID** and **Application (client) ID** on the *Overview* page.
2. **API permissions → Add a permission → Microsoft Graph → Application permissions → `Group.Read.All`**, then
   **Grant admin consent** (the status column must show a green tick).
3. **Certificates & secrets → New client secret.** Copy the secret **Value** immediately (not the *Secret ID*).
4. On the **SAML enterprise application** used for CxOne sign-in, make sure a **Groups claim** is configured
   (*Single sign-on → Attributes & Claims → Add a group claim*), emitting **group ID**. The claim name must be
   `http://schemas.microsoft.com/ws/2008/06/identity/claims/groups` (the default) or you must pass `--claim`.

> **Group overage:** Entra stops sending groups in the token when a user belongs to more than 150 of them. If that
> applies to your users, set the Groups claim to **"Groups assigned to the application"** and assign the relevant
> groups to the enterprise app.

---

## 2. Installation

```bash
git clone https://github.com/cx-happy-yang/cxone-saml-group-mapper.git
cd cxone-saml-group-mapper
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

`requirements.txt` installs `CheckmarxPythonSDK` from a pinned GitHub commit (it contains fixes that the latest
PyPI release does not have yet). If the PyPI version `1.9.6` of the SDK is already installed in that environment,
pip will not replace it (same version number), so run
`.venv/bin/pip install --force-reinstall --no-deps -r requirements.txt`.

## 3. Configuration

**Entra** — create a file `entra.env` next to the code (any `*.env` file is git-ignored) :

```
AZURE_TENANT_ID=<Directory (tenant) ID>
AZURE_CLIENT_ID=<Application (client) ID>
AZURE_CLIENT_SECRET=<client secret Value>
```

Load it into your shell before running: `set -a; . ./entra.env; set +a`
(or `export` the three variables yourself).

**CxOne** — read by `CheckmarxPythonSDK`, either from `~/.Checkmarx/config.ini`:

```ini
[CxOne]
server = https://<region>.ast.checkmarx.net
access_control_url = https://<region>.iam.checkmarx.net
tenant_name = <your CxOne tenant>
refresh_token = <CxOne API key>
```

or from environment variables `CXONE_SERVER`, `CXONE_ACCESS_CONTROL_URL`, `CXONE_TENANT_NAME`,
`CXONE_REFRESH_TOKEN`. (The SDK also supports an OAuth client — `grant_type = client_credentials` with `client_id` and
`client_secret` — but this tool has only been tested with an API key.)

---

## 4. How to run

Always start with a **dry run** (the default). It changes nothing:

```bash
.venv/bin/python -m cxone_saml_group_mapper --alias <idp-alias> --report reports/plan.csv
```

Example output:

```
Entra groups selected: 4
DRY RUN (no changes). Re-run with --apply to execute.
  planned: 3
  up-to-date: 1
Report: reports/plan.csv
```

Open `reports/plan.csv`, check it, then run the same command with `--apply`:

```bash
.venv/bin/python -m cxone_saml_group_mapper --alias <idp-alias> --report reports/result.csv --apply
```

After applying, the tool reads CxOne again and confirms that everything it created is really there.

### Choosing which groups

| Option | What it does |
|---|---|
| *(none)* | All groups in the Entra tenant |
| `--name-prefix CX-` | Only groups whose display name starts with `CX-` (filtered by Microsoft Graph) |
| `--include-regex '^(CX\|AppSec)-'` | Only groups whose display name matches a Python regular expression |
| `--security-only` | Skip Microsoft 365 / mail-enabled groups |
| `--groups-csv groups.csv` | Use an explicit list instead of calling Graph (see below) |
| `--no-create-groups` | Map only to CxOne groups that already exist; never create groups |

Filters can be combined. For a large rollout, the safest approach is often an explicit list: export the groups
you want to `groups.csv` (columns `id,displayName`, a header row is required, blank lines are ignored) and run
`--groups-csv groups.csv`. Because `--groups-csv` does not call Graph, it also works before the Entra app is set up.

### Checking what the SAML groups claim carries (ID or name?)

Entra can emit group **object IDs** (the default), **display names** ("Cloud-only group display names") or, for groups
synced from on-premises AD, **sAMAccountName**. The mappers must use the same kind of value as the assertion, or no
user will land in any group. **The tool detects this automatically** (`--match-on auto`, the default): every run reads
the app's group-claim settings first and uses object IDs or display names accordingly, so no extra command is needed.
To look at the result on its own, without mapping anything:

```bash
.venv/bin/python -m cxone_saml_group_mapper --alias <idp-alias> --check-claim
```

It reads (read-only) the SAML app's group-claim settings from Microsoft Graph, counts cloud-only vs synced groups,
compares with the values of the mappers already on the identity provider, and prints which `--match-on` to use:

```
  - groupMembershipClaims = SecurityGroup
  - SAML groups claim extra properties = none (default)
  - groups in tenant: 4 (4 cloud-only, 0 synced from on-premises AD)
  - Default: groups are emitted by OBJECT ID -> use --match-on id (the tool's default).
Group claim carries: ID  ->  run with --match-on id
```

The app checked is `AZURE_CLIENT_ID`; pass `--app-id` if the SAML application is a different registration.
If Graph refuses to read the application, add the `Application.Read.All` application permission. This reflects the
app's *configuration*; for a large rollout also confirm with one real SAML assertion (browser SAML-tracer extension).
Exit code 1 means the claim kind is one the tool cannot map yet (sAMAccountName) or no group claim is sent.

### Assigning roles to the groups

Give the role names as they appear in CxOne:

```bash
.venv/bin/python -m cxone_saml_group_mapper --alias <idp-alias> --roles ast-scanner "CUSTOM - Developer"
.venv/bin/python -m cxone_saml_group_mapper --alias <idp-alias> --roles-file roles.txt --apply
```

`roles.txt`: one role per line; blank lines and lines starting with `#` are ignored. Both options can be combined.

- **Roles are checked first, even in a dry run.** If any name does not exist the tool stops before changing anything
  and suggests close matches (`Role 'view-projcts' does not exist in CxOne (did you mean: view-projects, ...?)`,
  exit code 2).
- **Which groups get the roles:** every group the tool sets up in that run, i.e. a group it creates, or an existing
  CxOne group that does not have its mapper yet. Groups that are already fully set up are left alone unless you add
  `--reconcile-roles`, which tops up missing roles on them too. Skipped groups (conflicts, duplicates) never get roles.
- **Add-only:** roles a group already has are never removed. The dry run lists the roles each group would receive
  (`roles_to_add` column in the report).
- **Why separate calls:** CxOne/Keycloak ignores roles sent while creating a group (tested), so creating the group,
  assigning its roles and creating the mapper are three separate requests per group.
- **Order and safety:** for each group the tool creates the group, assigns the roles, reads them back to verify, and
  only then creates the mapper. If a role assignment fails, that group gets no mapper and is reported `failed`;
  simply run the same command again and it finishes the job. A failure on one group does not stop the others.
- **Role model:** `--roles-backend auto` (default) uses Access Management roles when the tenant has them and falls
  back to the `ast-app` client roles (older tenants). Force one with `--roles-backend keycloak|access-management`.
  The `ast-app.` prefix (as used in IdP role mappers) is accepted in role names.

### Other options

| Option | Default | Notes |
|---|---|---|
| `--alias` | *(required)* | Alias of the SAML identity provider in CxOne |
| `--mapper-type` | `classic` | `classic` = Checkmarx *SAML Attribute to Groups* (the same type as mappers created by hand in the UI). `advanced` = Keycloak *Advanced Attribute to Group* |
| `--claim` | `http://schemas.microsoft.com/ws/2008/06/identity/claims/groups` | SAML attribute that carries the groups |
| `--match-on` | `auto` | `auto` reads the Entra app's group-claim settings and picks `id` (object IDs) or `name` (display names); it stops without changing anything if the claim kind cannot be mapped or cannot be read. Force `id`/`name` to skip detection |
| `--sync-mode` | `FORCE` | `FORCE` re-evaluates membership at every login, so removing a user from a group in Entra takes effect |
| `--report FILE` | – | Write the plan/result as CSV (includes `roles_to_add` / `roles_added`) |
| `--log-file FILE` | `logs/run-<timestamp>.log` | Detailed log, see below |
| `-v` | – | Verbose logging |

### What the tool reports

Each group ends up in one of these states (counted in the summary and listed in the report CSV):

| Status | Meaning |
|---|---|
| `planned` | Dry run: would be created |
| `created` | Group and/or mapper (and roles) created and verified |
| `updated` | Only roles were added to an already set-up group (`--reconcile-roles`) |
| `up-to-date` | Nothing to do; the group and mapper already exist |
| `skipped` | Deliberately not changed; see the `detail` column |
| `failed` | An error occurred; see `detail`. The run continues with the other groups |

Reasons you may see for `skipped`:

- **already mapped to a different group (conflict)** — an existing mapper already maps this Entra group's ID to a
  *different* CxOne group. Fix it in CxOne or remove the old mapper.
- **duplicate display name** — Entra allows two groups with the same name, CxOne does not. Only the first is mapped.
- **CxOne group missing and `--no-create-groups` set**.

Exit code: `0` success, `1` at least one group failed, `2` configuration problem.

---

### Logging

Every run writes a detailed log file (`logs/run-<timestamp>.log`, or `--log-file`), whether it is a dry run or not,
and the file is never overwritten by a later run. It records the settings used, which Entra groups were read, the
decision for every group and why, the roles each group needs, every group, role and mapper created (with CxOne
ids), the verification result, every failure (with stack trace at debug level) and the HTTP request lines (method and
URL only; no tokens, secrets or request bodies are logged, and the Microsoft auth library's debug output is switched off). The console shows the same at a shorter level; add `-v`
for debug output there too. Keep the log of an `--apply` run as the record of what was changed.

## 5. How duplicates are avoided

Before changing anything, the tool reads every mapper already on the identity provider.

- A group whose claim and value are **already mapped to the same CxOne group** by an existing mapper of either
  supported type — including mappers created by hand, under any name — is reported `up-to-date`. No second
  mapper is created.
- Mappers the tool creates are named `entra-<Entra object ID>`, so running it again recognises them.
- Existing CxOne groups are reused, never recreated.
- Group names containing `/` are written with `-` (CxOne uses `/` as the path separator).

## 6. Removing what the tool created

There is no cleanup command yet. Mappers created by the tool are named `entra-<object ID>` and map to CxOne groups
of the same name as the Entra group; delete them in CxOne (Settings → Identity Providers → your provider →
Mappers) and delete the groups under Access Management → Groups. Check the `result.csv` report for the exact list.

## 7. Troubleshooting

| Symptom | Likely cause |
|---|---|
| `Missing environment variables: AZURE_...` | `entra.env` not loaded into the shell (`set -a; . ./entra.env; set +a`) |
| `AADSTS7000215 Invalid client secret` | You copied the *Secret ID* instead of the secret **Value**, or the secret expired |
| `AADSTS700016` / app not found | Wrong tenant ID or client ID |
| Graph `403 Authorization_RequestDenied` | `Group.Read.All` is missing, is a *Delegated* permission, or admin consent was not granted |
| `Identity provider '<alias>' is not a SAML provider`, or HTTP 404 | Wrong `--alias` |
| Mappers exist but users do not land in the group | The SAML app does not send the Groups claim, the claim name differs (`--claim`), the claim sends names not IDs (`--match-on name`), or group overage (see section 1) |
| `Entra groups selected: 0` | Filters too strict, or the app has no groups visible to it |

## 8. Notes on `CheckmarxPythonSDK`

The pinned SDK commit fixes two defects in the released SDK that this tool would otherwise have to work around:
Keycloak create/update/delete wrappers (`post_mappers`, `post_instances`, …) returned `False` on success, and
`IdentityProvidersApi.get_instances/get_instance` raised on current CxOne (`unexpected keyword 'types'`).
The tool verifies its work by reading back, so it does not depend on those return values.
Replace the pin in `requirements.txt` with `CheckmarxPythonSDK>=<new version>` once that release is out.

## 9. Development

```bash
.venv/bin/python -m pytest -q
```

The unit tests need no network access.
