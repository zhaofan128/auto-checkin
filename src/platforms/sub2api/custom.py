"""Sub2API custom sites synced from the mobile app.

Entries in ``CHECKIN_CUSTOM_SITES`` with ``"vendor": "sub2api"`` are routed
here; everything else keeps using the New-API adapter.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Mapping

from src.platforms.sub2api.base import Sub2ApiPlatform, Sub2ApiSite

CUSTOM_ENV = "CHECKIN_CUSTOM_SITES"
MAX_SITES = 20
_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _slug(value: str) -> str:
    slug = _SLUG_RE.sub("_", value.strip().lower()).strip("_")
    return slug[:32] or "site"


def _normalise_base(value: str) -> str:
    base = value.strip().rstrip("/")
    if not base.startswith(("http://", "https://")):
        base = "https://" + base
    return base


def custom_sub2api_platforms(
    env: Mapping[str, str] | None = None,
) -> list[Sub2ApiPlatform]:
    """Build Sub2API adapters from ``CHECKIN_CUSTOM_SITES`` vendor entries."""

    raw = ((env or os.environ).get(CUSTOM_ENV) or "").strip()
    if not raw:
        return []
    try:
        items: Any = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(items, list):
        return []

    platforms: list[Sub2ApiPlatform] = []
    used: set[str] = set()
    for index, item in enumerate(items[:MAX_SITES]):
        if not isinstance(item, dict):
            continue
        if str(item.get("vendor") or "").strip().lower() != "sub2api":
            continue
        token = str(item.get("token") or "").strip()
        refresh_token = str(item.get("refresh_token") or "").strip()
        email = str(item.get("email") or item.get("username") or "").strip()
        password = str(item.get("password") or "")
        base_url = _normalise_base(str(item.get("base_url") or ""))
        if not base_url or not (token or refresh_token or (email and password)):
            continue
        site_id = _slug(str(item.get("id") or item.get("name") or f"site{index + 1}"))
        code = f"custom_{site_id}"
        if code in used:
            code = f"custom_{site_id}_{index + 1}"
        used.add(code)
        name = str(item.get("name") or base_url.split("//", 1)[-1].split("/", 1)[0])
        site = Sub2ApiSite(
            site_code=code,
            platform_name=name[:40],
            base_url=base_url,
        )
        platforms.append(
            Sub2ApiPlatform(
                site,
                token=token,
                refresh_token=refresh_token,
                user_id=str(item.get("user_id") or ""),
                email=email,
                password=password,
            )
        )
    return platforms
