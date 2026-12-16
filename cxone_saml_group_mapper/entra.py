"""Read groups from Microsoft Entra ID through Microsoft Graph (msal + httpx)."""
import re
import time
from dataclasses import dataclass
from typing import Iterator, List, Optional

import httpx
import msal

GRAPH = "https://graph.microsoft.com/v1.0"
SCOPE = ["https://graph.microsoft.com/.default"]


@dataclass(frozen=True)
class EntraGroup:
    object_id: str
    display_name: str
    security_enabled: Optional[bool] = None


class EntraClient:
    def __init__(self, tenant_id: str, client_id: str, client_secret: str, timeout: float = 30):
        self._app = msal.ConfidentialClientApplication(
            client_id,
            authority=f"https://login.microsoftonline.com/{tenant_id}",
            client_credential=client_secret,
        )
        self._http = httpx.Client(timeout=timeout)

    def _token(self) -> str:
        # msal caches the token and refreshes it when it expires.
        result = self._app.acquire_token_for_client(scopes=SCOPE)
        if "access_token" not in result:
            raise RuntimeError(
                f"Entra token request failed: {result.get('error')}: {result.get('error_description')}"
            )
        return result["access_token"]

    def _get(self, url: str, params: Optional[dict] = None) -> dict:
        for _ in range(6):
            resp = self._http.get(url, params=params, headers={"Authorization": f"Bearer {self._token()}"})
            if resp.status_code in (429, 503, 504):
                time.sleep(int(resp.headers.get("Retry-After", "5")))
                continue
            resp.raise_for_status()
            return resp.json()
        raise RuntimeError(f"Microsoft Graph kept throttling {url}")

    def iter_groups(self, name_prefix: Optional[str] = None, security_only: bool = False) -> Iterator[EntraGroup]:
        params = {"$select": "id,displayName,securityEnabled", "$top": "999"}
        filters = []
        if name_prefix:
            filters.append("startswith(displayName,'%s')" % name_prefix.replace("'", "''"))
        if security_only:
            filters.append("securityEnabled eq true")
        if filters:
            params["$filter"] = " and ".join(filters)
        url, p = f"{GRAPH}/groups", params
        while url:
            page = self._get(url, p)
            for g in page.get("value", []):
                yield EntraGroup(g["id"], g.get("displayName") or "", g.get("securityEnabled"))
            url, p = page.get("@odata.nextLink"), None  # nextLink already carries the query

    def list_groups(self, name_prefix=None, security_only=False, include_regex: Optional[str] = None) -> List[EntraGroup]:
        return filter_groups(self.iter_groups(name_prefix, security_only), include_regex=include_regex)


def filter_groups(groups, name_prefix: Optional[str] = None, include_regex: Optional[str] = None) -> List[EntraGroup]:
    rx = re.compile(include_regex) if include_regex else None
    return [
        g for g in groups
        if g.display_name and (not name_prefix or g.display_name.startswith(name_prefix))
        and (rx is None or rx.search(g.display_name))
    ]


def read_groups_csv(path: str) -> List[EntraGroup]:
    """Offline source: CSV with columns id (or objectId) and displayName, e.g. exported from the Entra portal."""
    import csv
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    out = []
    for r in rows:
        low = {k.strip().lower(): (v or "").strip() for k, v in r.items() if k}
        oid, name = low.get("id") or low.get("objectid") or low.get("object id"), low.get("displayname") or low.get("display name")
        if not oid and not name:
            continue  # blank line
        if not oid or not name:
            raise ValueError(f"{path}: every row needs id and displayName columns, got {list(r)}")
        out.append(EntraGroup(oid, name))
    return out
