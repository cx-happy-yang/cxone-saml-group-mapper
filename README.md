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

**One command does everything.** It checks what the SAML app sends (group IDs or names), checks that your roles exist,
reads the Entra groups, reads what already exists in CxOne, and then creates only what is missing: the group, its
roles and its mapper.

```bash
.venv/bin/python -m cxone_saml_group_mapper --alias <idp-alias> --roles ast-scanner "CUSTOM - Developer"
```

Run it **without `--apply` first**. That is a dry run: it prints and saves the plan and changes nothing. If the plan
looks right, run the *same command* with `--apply` added:

```bash
.venv/bin/python -m cxone_saml_group_mapper --alias <idp-alias> --roles ast-scanner "CUSTOM - Developer" --apply
```

That is all. `--roles` is optional (leave it out to only create groups and mappers). Each run writes a log
(`logs/run-<timestamp>.log`) and a CSV report (`reports/run-<timestamp>.csv`); use `--log-file` / `--report` only if you
want other paths. Example dry-run output (illustrative numbers; real output is in the worked example below):

```
Group claim matching: id (auto-detected)
Entra groups selected: 4
DRY RUN (no changes). Re-run with --apply to execute.
  planned: 3
  up-to-date: 1
  role assignments planned: 6
Report: reports/run-20261217-153012.csv
Log: logs/run-20261217-153012.log
```

After applying, the tool reads CxOne again and confirms that everything it created is really there.

Optional: `--check-claim` only prints what the SAML app sends and exits, without planning anything. You never need it
before a normal run, because every run does the same check itself.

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

## Worked example (real run)

This is a real session, run with the setup below. The only edits are shortened group object IDs (`d64468ab-…`) and,
in the apply and rerun output, the per-group `plan` lines, which are identical to the dry run.

> The steps 3-5 output was captured just before group-claim auto-detection was added. Current versions also print
> `Group claim matching: id (auto-detected)` right after the line `Roles verified, ...` (see step 2 for what it is based on);
> everything else is unchanged.

| What | Value in this example |
|---|---|
| Entra tenant | a personal (free) tenant. Its tenant ID, the app's client ID and the secret are in `entra.env` and never shown |
| Entra app registration | **`CxOne-Happy`**, the SAML app for CxOne (identifier URI `https://sng.iam.checkmarx.net/auth/realms/happy`), Graph permission `Group.Read.All` |
| Entra groups | `dev` (already mapped by hand in CxOne) and the new test groups `cxtest-alpha`, `cxtest-beta`, `cxtest-gamma` |
| CxOne tenant | **`happy`**, server `https://sng.ast.checkmarx.net`, IAM `https://sng.iam.checkmarx.net` |
| CxOne SAML identity provider | alias **`saml`** (it already had 6 mappers, one of them a hand-made `dev` group mapper) |
| Roles to assign | `view-projects`, `view-scans` (read-only roles) |

**1. Configuration** (`~/.Checkmarx/config.ini`, and `entra.env` next to the code)

```ini
[CxOne]
server = https://sng.ast.checkmarx.net
access_control_url = https://sng.iam.checkmarx.net
tenant_name = happy
refresh_token = <CxOne API key>
```

```
AZURE_TENANT_ID=<tenant ID>
AZURE_CLIENT_ID=<client ID of CxOne-Happy>
AZURE_CLIENT_SECRET=<secret Value>
```

```bash
cd cxone-saml-group-mapper
set -a; . ./entra.env; set +a        # load the Entra settings into this shell
```

**2. What does the SAML app send: group IDs or names?** (read-only)

```bash
.venv/bin/python -m cxone_saml_group_mapper --alias saml --check-claim --log-file logs/claim-check.log
```
```
SAML group claim check:
  - groupMembershipClaims = SecurityGroup
  - SAML groups claim extra properties = none (default)
  - groups in tenant: 4 (4 cloud-only, 0 synced from on-premises AD)
  - Default: groups are emitted by OBJECT ID -> use --match-on id (the tool's default).
  - Existing CxOne mappers on this IdP match 4 GUID value(s) and 0 other value(s).
  - This is read from the app configuration; confirm with one real SAML assertion before a big rollout.
Group claim carries: ID  ->  run with --match-on id
Log: logs/claim-check.log
```

**3. Dry run** (changes nothing; `cxtest-beta` had been created by hand beforehand, without roles or a mapper)

```bash
.venv/bin/python -m cxone_saml_group_mapper --alias saml --name-prefix cxtest- \
    --roles view-projects view-scans --report reports/full-1-dryrun.csv --log-file logs/full-1-dryrun.log
```
```
INFO cxone-saml-group-mapper 0.2.0; mode=DRY RUN; log file: logs/full-1-dryrun.log
INFO CxOne realm: happy; identity provider alias: saml
INFO Access Management Phase 2 is not available on this tenant; using Keycloak role mappings
INFO Role backend: keycloak (client ast-app, 197 roles available)
INFO Roles verified, all 2 exist in CxOne: ['view-projects', 'view-scans']
INFO Read 3 groups from Microsoft Entra ID
INFO CxOne currently has 11 top-level groups and 6 mappers on 'saml'
INFO plan [cxtest-alpha] entra=d64468ab-… -> planned
INFO plan [cxtest-beta] entra=d608980e-… -> planned
INFO plan [cxtest-gamma] entra=76b83383-… -> planned
INFO plan [cxtest-alpha] roles wanted=['view-projects', 'view-scans'] already present=[] to add=['view-projects', 'view-scans']
INFO plan [cxtest-beta] roles wanted=['view-projects', 'view-scans'] already present=[] to add=['view-projects', 'view-scans']
INFO plan [cxtest-gamma] roles wanted=['view-projects', 'view-scans'] already present=[] to add=['view-projects', 'view-scans']
INFO summary: {'planned': 3}
Entra groups selected: 3
DRY RUN (no changes). Re-run with --apply to execute.
  planned: 3
  role assignments planned: 6
Report: reports/full-1-dryrun.csv
Log: logs/full-1-dryrun.log
```

`reports/full-1-dryrun.csv` shows per group what would happen (`create_group` is `False` for `cxtest-beta`: it exists
and is reused, only its roles and mapper are added):

```
cxone_group,create_group,create_mapper,roles_to_add,roles_added,status,detail
cxtest-alpha,True,True,view-projects|view-scans,,planned,
cxtest-beta,False,True,view-projects|view-scans,,planned,
cxtest-gamma,True,True,view-projects|view-scans,,planned,
```

**4. Apply** (same command plus `--apply`). Per group: group, then roles (verified), then mapper. `cxtest-beta` has no
"created group" line because it already existed:

```bash
.venv/bin/python -m cxone_saml_group_mapper --alias saml --name-prefix cxtest- \
    --roles view-projects view-scans --apply --report reports/full-2-apply.csv --log-file logs/full-2-apply.log
```
```
INFO cxone-saml-group-mapper 0.2.0; mode=APPLY; log file: logs/full-2-apply.log
INFO CxOne realm: happy; identity provider alias: saml
INFO Access Management Phase 2 is not available on this tenant; using Keycloak role mappings
INFO Role backend: keycloak (client ast-app, 197 roles available)
INFO Roles verified, all 2 exist in CxOne: ['view-projects', 'view-scans']
INFO Read 3 groups from Microsoft Entra ID
INFO CxOne currently has 11 top-level groups and 6 mappers on 'saml'
INFO … (one plan line per group, as in the dry run) …
INFO [cxtest-alpha] (1/3) created group id=68087c28-…
INFO [cxtest-alpha] (1/3) assigned and verified roles ['view-projects', 'view-scans']
INFO [cxtest-alpha] (1/3) created saml-groups-idp-mapper mapper cxtest-alpha-group-mapper
INFO [cxtest-beta] (2/3) assigned and verified roles ['view-projects', 'view-scans']
INFO [cxtest-beta] (2/3) created saml-groups-idp-mapper mapper cxtest-beta-group-mapper
INFO [cxtest-gamma] (3/3) created group id=590711cf-…
INFO [cxtest-gamma] (3/3) assigned and verified roles ['view-projects', 'view-scans']
INFO [cxtest-gamma] (3/3) created saml-groups-idp-mapper mapper cxtest-gamma-group-mapper
INFO verify: 13 groups and 9 mappers present in CxOne
INFO summary: {'created': 3}
Entra groups selected: 3
  created: 3
  role assignments made: 6
Report: reports/full-2-apply.csv
Log: logs/full-2-apply.log
```

**5. Run it again**: nothing is created twice, no role is assigned again:

```
INFO cxone-saml-group-mapper 0.2.0; mode=APPLY; log file: logs/full-3-rerun.log
INFO CxOne realm: happy; identity provider alias: saml
INFO Access Management Phase 2 is not available on this tenant; using Keycloak role mappings
INFO Role backend: keycloak (client ast-app, 197 roles available)
INFO Roles verified, all 2 exist in CxOne: ['view-projects', 'view-scans']
INFO Read 3 groups from Microsoft Entra ID
INFO CxOne currently has 13 top-level groups and 9 mappers on 'saml'
INFO … (one plan line per group, as in the dry run) …
INFO verify: 13 groups and 9 mappers present in CxOne
INFO summary: {'up-to-date': 3}
Entra groups selected: 3
  up-to-date: 3
  role assignments made: 0
Report: reports/full-3-rerun.csv
Log: logs/full-3-rerun.log
```

**6. Result in CxOne** (checked independently of the tool, by reading CxOne directly):

| Group | Roles | Mapper (type `saml-groups-idp-mapper`) |
|---|---|---|
| `cxtest-alpha` | `view-projects`, `view-scans` | `cxtest-alpha-group-mapper` |
| `cxtest-beta` | `view-projects`, `view-scans` | `cxtest-beta-group-mapper` |
| `cxtest-gamma` | `view-projects`, `view-scans` | `cxtest-gamma-group-mapper` |

The tenant went from 10 groups and 6 mappers to 13 groups and 9 mappers; the hand-made `dev` mapper and group were
not touched. You can see the same in CxOne under *Access Management → Groups* and *Settings → Identity Providers →
saml → Mappers*.

**Other commands used in this setup**

```bash
# only a subset of groups, by regular expression, with the roles from a file
.venv/bin/python -m cxone_saml_group_mapper --alias saml --include-regex '^cxtest-' --roles-file roles.txt --apply

# groups from a CSV file (no Microsoft Graph needed), dry run
.venv/bin/python -m cxone_saml_group_mapper --alias saml --groups-csv groups.csv --roles view-projects

# a typo in a role name is caught before anything changes
.venv/bin/python -m cxone_saml_group_mapper --alias saml --roles view-projcts
#   ERROR Role 'view-projcts' does not exist in CxOne (did you mean: view-projects, view-project-params, view-pools?)
```

## 5. How duplicates are avoided

Before changing anything, the tool reads every mapper already on the identity provider.

- A group whose claim and value are **already mapped to the same CxOne group** by an existing mapper of either
  supported type — including mappers created by hand, under any name — is reported `up-to-date`. No second
  mapper is created.
- Mappers the tool creates are named `<group-name>-group-mapper` (for example `Developers-group-mapper`). Running
  it again recognises them by their claim value, not by name. A mapper with that name but a different value is
  reported as a conflict and skipped.
- Existing CxOne groups are reused, never recreated.
- Group names containing `/` are written with `-` (CxOne uses `/` as the path separator).

## 6. Removing what the tool created

There is no cleanup command yet. Mappers created by the tool are named `<group-name>-group-mapper` and map to the CxOne group
of that name; delete them in CxOne (Settings → Identity Providers → your provider →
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
