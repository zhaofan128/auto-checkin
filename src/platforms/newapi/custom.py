"""Dynamic New-API sites synced from the mobile app.

The app encrypts the site list into the ``CHECKIN_CUSTOM_SITES`` secret:
``[{"id": "...", "name": "...", "base_url": "...", "token": "...", "user_id": "..."}]``
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Mapping

from src.platforms.base import AccountContext, Credentials
from src.platforms.newapi.base import NewApiAdapter, NewApiPlatform, NewApiSite, _Session

CUSTOM_ENV = "CHECKIN_CUSTOM_SITES"
MAX_SITES = 20
_SLUG_RE = re.compile(r"[^a-z0-9]+")


class CustomNewApiAdapter(NewApiAdapter):
    """New-API adapter whose token comes from the synced site list."""

    def __init__(self, site: NewApiSite, token: str, user_id: str = "") -> None:
        super().__init__(site)
        self._token = token
        self._user_id = user_id

    def resolve_credentials(self, ctx: AccountContext) -> Credentials:
        return Credentials(
            raw=self._token,
            source_key=CUSTOM_ENV,
            data={"mode": "token"},
        )

    def _authenticate(self, ctx: AccountContext, creds: Credentials) -> _Session:
        session = _Session(token=self._token, user_id=self._user_id)
        self._last_session = session
        return session


class CustomNewApiPlatform(NewApiPlatform):
    def __init__(self, site: NewApiSite, token: str, user_id: str = "") -> None:
        super().__init__(site)
        self._token = token
        self._user_id = user_id

    def account_adapter(self, account_id: str) -> CustomNewApiAdapter:
        if account_id != "default":
            raise KeyError(f"未知 {self.site.site_code} 账户: {account_id}")
        return CustomNewApiAdapter(self.site, self._token, self._user_id)


def _slug(value: str) -> str:
    slug = _SLUG_RE.sub("_", value.strip().lower()).strip("_")
    return slug[:32] or "site"


def _normalise_base(value: str) -> str:
    base = value.strip().rstrip("/")
    if not base.startswith(("http://", "https://")):
        base = "https://" + base
    return base


def custom_platforms(env: Mapping[str, str] | None = None) -> list[CustomNewApiPlatform]:
    """Build adapters from ``CHECKIN_CUSTOM_SITES``; invalid entries are ignored."""

    raw = ((env or os.environ).get(CUSTOM_ENV) or "").strip()
    if not raw:
        return []
    try:
        items: Any = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(items, list):
        return []

    platforms: list[CustomNewApiPlatform] = []
    used: set[str] = set()
    for index, item in enumerate(items[:MAX_SITES]):
        if not isinstance(item, dict):
            continue
        token = str(item.get("token") or "").strip()
        base_url = _normalise_base(str(item.get("base_url") or ""))
        if not token or not base_url:
            continue
        site_id = _slug(str(item.get("id") or item.get("name") or f"site{index + 1}"))
        code = f"custom_{site_id}"
        if code in used:
            code = f"custom_{site_id}_{index + 1}"
        used.add(code)
        name = str(item.get("name") or base_url.split("//", 1)[-1].split("/", 1)[0])
        site = NewApiSite(
            site_code=code,
            platform_name=name[:40],
            base_url=base_url,
            auth_mode="token",
        )
        platforms.append(
            CustomNewApiPlatform(
                site,
                token,
                str(item.get("user_id") or ""),
            )
        )
    return platforms
