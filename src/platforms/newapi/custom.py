"""Dynamic New-API sites synced from the mobile app.

The app encrypts the site list into the ``CHECKIN_CUSTOM_SITES`` secret:
``[{"id": "...", "name": "...", "base_url": "...", "token": "...", "user_id": "...",
"username": "...", "password": "..."}]``.

Sites with ``username`` + ``password`` use rolling-token mode: the cloud logs in
before every run, gets a fresh token, then logs out. Token-only sites fall back
to the token captured by the app's WebView.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Mapping

from src.core.errors import ApiError
from src.platforms.base import AccountContext, Credentials
from src.platforms.newapi.base import (
    UA,
    NewApiAdapter,
    NewApiPlatform,
    NewApiSite,
    _Session,
)
from src.platforms.util import as_dict, response_json

CUSTOM_ENV = "CHECKIN_CUSTOM_SITES"
MAX_SITES = 20
_SLUG_RE = re.compile(r"[^a-z0-9]+")


class CustomNewApiAdapter(NewApiAdapter):
    """New-API adapter with optional password login (rolling token)."""

    def __init__(
        self,
        site: NewApiSite,
        token: str,
        user_id: str = "",
        username: str = "",
        password: str = "",
        cookies: str = "",
    ) -> None:
        super().__init__(site)
        self._token = token
        self._user_id = user_id
        self._username = username
        self._password = password
        self._cookies = cookies
        self._password_mode = bool(username and password)
        self._session_from_login = False

    def resolve_credentials(self, ctx: AccountContext) -> Credentials:
        if self._password_mode:
            return Credentials(
                raw=self._username,
                source_key=CUSTOM_ENV,
                data={"mode": "password"},
            )
        return Credentials(
            raw=self._token or self._cookies,
            source_key=CUSTOM_ENV,
            data={"mode": "cookie" if self._cookies and not self._token else "token"},
        )

    def _authenticate(self, ctx: AccountContext, creds: Credentials) -> _Session:
        if self._password_mode:
            try:
                session = self._login(ctx)
                self._session_from_login = True
                return session
            except ApiError:
                if not self._token and not self._cookies:
                    raise
                # Turnstile/短信验证会阻断密码登录；回退到 App 抓取的 token/Cookie。
        self._session_from_login = False
        session = _Session(token=self._token, cookies=self._cookies, user_id=self._user_id)
        self._last_session = session
        return session

    def _login(self, ctx: AccountContext) -> _Session:
        try:
            response = ctx.http.request(
                "POST",
                self.site.base_url + "/api/user/login",
                headers={"Content-Type": "application/json", "User-Agent": UA},
                json_body={"username": self._username, "password": self._password},
            )
        except Exception as exc:  # noqa: BLE001 - fall back to the captured token
            raise ApiError(f"{self.site.platform_name} 自动登录请求失败: {exc}") from exc
        payload = as_dict(response_json(response))
        data = as_dict(payload.get("data"))
        user = as_dict(data.get("user") or data)
        token = str(data.get("access_token") or data.get("token") or "")
        user_id = str(user.get("id") or "")
        cookies = "; ".join(cookie.split(";", 1)[0] for cookie in response.set_cookies)
        if response.status != 200 or payload.get("success") is False or (not token and not cookies):
            message = str(payload.get("message") or payload.get("msg") or "")
            raise ApiError(
                f"{self.site.platform_name} 自动登录失败: HTTP {response.status}"
                + (f" {message}" if message else "")
            )
        session = _Session(
            token=token or self._token,
            cookies=cookies,
            user_id=user_id or self._user_id,
        )
        self._last_session = session
        return session

    def logout(self, ctx: AccountContext) -> None:
        """Log out password sessions so New-API session limits are not hit."""

        if not (self._password_mode and self._session_from_login):
            return
        self._session_from_login = False
        session = self._last_session
        self._last_session = None
        if session is None:
            return
        try:
            self._call(ctx, "POST", self.site.base_url + "/api/user/logout", session=session)
        except Exception:  # noqa: BLE001 - logout must never fail the check-in
            pass


class CustomNewApiPlatform(NewApiPlatform):
    def __init__(
        self,
        site: NewApiSite,
        token: str,
        user_id: str = "",
        username: str = "",
        password: str = "",
        cookies: str = "",
    ) -> None:
        super().__init__(site)
        self._token = token
        self._user_id = user_id
        self._username = username
        self._password = password
        self._cookies = cookies

    def account_adapter(self, account_id: str) -> CustomNewApiAdapter:
        if account_id != "default":
            raise KeyError(f"未知 {self.site.site_code} 账户: {account_id}")
        return CustomNewApiAdapter(
            self.site,
            self._token,
            self._user_id,
            self._username,
            self._password,
            self._cookies,
        )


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
        if str(item.get("vendor") or "").strip().lower() == "sub2api":
            continue
        token = str(item.get("token") or "").strip()
        cookies = str(item.get("cookies") or "").strip()
        username = str(item.get("username") or "").strip()
        password = str(item.get("password") or "")
        base_url = _normalise_base(str(item.get("base_url") or ""))
        if not base_url or not (token or cookies or (username and password)):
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
                username,
                password,
                cookies,
            )
        )
    return platforms
