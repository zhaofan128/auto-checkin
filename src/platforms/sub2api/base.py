"""Sub2API gateway adapter ("Sub2API - AI API Gateway", e.g. yeflow.ink).

Sub2API is not New-API: the profile page calls ``GET /api/v1/ext/checkin/status``
and ``POST /api/v1/ext/checkin`` with a JWT ``Authorization: Bearer`` header.
Tokens are captured by the app's login WebView, or the adapter logs in with the
user's email + password (``POST /api/v1/auth/login``) every run.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from src.core.errors import ApiError
from src.core.models import AccountRef, CheckinResult, PointsResult
from src.core.points import normalize_points
from src.platforms.base import AccountContext, AccountSpec, Credentials
from src.platforms.util import as_dict, first_number, response_json

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
API_PREFIX = "/api/v1"
POINTS_UNIT = "余额"


@dataclass(frozen=True)
class Sub2ApiSite:
    site_code: str
    platform_name: str
    base_url: str
    schedule_profiles: frozenset[str] = frozenset(
        {"morning", "midmorning", "afternoon", "manual"}
    )

    @property
    def account(self) -> AccountRef:
        return AccountRef(
            platform=self.site_code,
            platform_name=self.platform_name,
            account_id="default",
            account_key=f"{self.site_code}:default",
            account_label=self.site_code,
        )

    @property
    def spec(self) -> AccountSpec:
        return AccountSpec(
            platform=self.site_code,
            platform_name=self.platform_name,
            account_id="default",
            account_key=f"{self.site_code}:default",
            secret_specs=(),
            rolling=False,
            schedule_profiles=self.schedule_profiles,
            account_label=self.site_code,
        )


class Sub2ApiAdapter:
    def __init__(
        self,
        site: Sub2ApiSite,
        token: str = "",
        refresh_token: str = "",
        user_id: str = "",
        email: str = "",
        password: str = "",
    ) -> None:
        self.site = site
        self.account = site.account
        self._token = token
        self._refresh_token = refresh_token
        self._user_id = user_id
        self._email = email
        self._password = password
        self._password_mode = bool(email and password)

    def resolve_credentials(self, ctx: AccountContext) -> Credentials:
        if self._password_mode:
            return Credentials(
                raw=self._email,
                source_key="CHECKIN_CUSTOM_SITES",
                data={"mode": "password"},
            )
        return Credentials(
            raw=self._token or self._refresh_token,
            source_key="CHECKIN_CUSTOM_SITES",
            data={"mode": "token"},
        )

    def checkin(self, ctx: AccountContext, creds: Credentials) -> CheckinResult:
        try:
            token = self._authenticate(ctx)
            status_code, status_payload = self._status(ctx, token)
            if status_code == 401:
                token = self._refresh(ctx)
                if token:
                    status_code, status_payload = self._status(ctx, token)
            data = as_dict(status_payload.get("data"))
            if status_code == 401:
                return self._failed(
                    "登录已失效，请重新在 App 里登录该站点（或填写邮箱密码）",
                    error_type="auth_expired",
                    points_message="Sub2API 登录已失效",
                )
            if status_code != 200 or status_payload.get("code") not in (0, None):
                message = str(status_payload.get("message") or "")
                return self._failed(
                    f"{self.site.platform_name} 签到状态查询失败: HTTP {status_code}"
                    + (f" {message}" if message else ""),
                    error_type="api_error",
                    detail=message,
                    points_message="签到状态查询失败",
                )
            if data.get("enabled") is False:
                return CheckinResult(
                    status="skipped",
                    message="签到功能未启用",
                    points=normalize_points(
                        gained=None,
                        current=None,
                        unit=POINTS_UNIT,
                        explicit_source="api_unavailable",
                        message="签到功能未启用",
                    ),
                    error_type="checkin_disabled",
                    skipped_reason="checkin_disabled",
                )

            today_reward = first_number(data.get("reward_amount"))
            if data.get("checked_in") and not ctx.force:
                message = "今日已签到"
                if today_reward is not None:
                    message += f"，获得 {today_reward:g} {POINTS_UNIT}"
                current, note = self._balance(ctx, token)
                return CheckinResult(
                    status="already_checked",
                    message=message,
                    points=normalize_points(
                        gained=None,
                        current=current,
                        unit=POINTS_UNIT,
                        explicit_source="api_unavailable",
                        message="本次运行前已签到"
                        + (f"；{note}" if note else ""),
                    ),
                )

            claim_code, claim_payload = self._claim(ctx, token)
            if claim_code == 401:
                token = self._refresh(ctx)
                if token:
                    claim_code, claim_payload = self._claim(ctx, token)
            claim_data = as_dict(claim_payload.get("data"))
            claim_message = str(claim_payload.get("message") or "")
            ok = claim_code == 200 and claim_payload.get("code") in (0, None)
            current, note = self._balance(ctx, token)
            if ok:
                gained = first_number(
                    claim_data.get("reward_amount"),
                    claim_data.get("amount"),
                    claim_payload.get("reward_amount"),
                    today_reward,
                )
                if gained is not None:
                    message = f"签到成功，获得 {gained:g} {POINTS_UNIT}"
                    points = normalize_points(
                        gained=gained,
                        current=current,
                        unit=POINTS_UNIT,
                    )
                else:
                    message = "签到成功"
                    points = normalize_points(
                        gained=None,
                        current=current,
                        unit=POINTS_UNIT,
                        explicit_source="api_unavailable",
                        message="签到响应未返回奖励金额" + (f"；{note}" if note else ""),
                    )
                return CheckinResult(status="success", message=message, points=points)

            if "已签到" in claim_message or "already" in claim_message.lower():
                return CheckinResult(
                    status="already_checked",
                    message="今日已签到",
                    points=normalize_points(
                        gained=None,
                        current=current,
                        unit=POINTS_UNIT,
                        explicit_source="api_unavailable",
                        message="本次运行前已签到",
                    ),
                )
            return self._failed(
                f"{self.site.platform_name} 签到失败: "
                + (claim_message or f"HTTP {claim_code}"),
                error_type="api_error",
                detail=claim_message,
                points_message="签到失败",
                current=current,
            )
        finally:
            self.logout(ctx)

    def fetch_points(self, ctx: AccountContext, creds: Credentials) -> PointsResult:
        token = self._authenticate(ctx)
        current, note = self._balance(ctx, token)
        if current is None:
            return PointsResult(None, None, POINTS_UNIT, "api_unavailable", note)
        return PointsResult(None, current, POINTS_UNIT, "api_field", None)

    def logout(self, ctx: AccountContext) -> None:
        """Password sessions log out so Sub2API session limits are not hit."""

        if not (self._password_mode and self._refresh_token):
            return
        refresh_token = self._refresh_token
        self._refresh_token = ""
        try:
            self._call(ctx, "POST", "/auth/logout", "", {"refresh_token": refresh_token})
        except Exception:  # noqa: BLE001 - logout must never fail the check-in
            pass

    def _authenticate(self, ctx: AccountContext) -> str:
        if self._password_mode:
            return self._login(ctx)
        if self._token:
            return self._token
        token = self._refresh(ctx)
        if token:
            return token
        raise ApiError(f"{self.site.platform_name} 缺少登录凭证")

    def _login(self, ctx: AccountContext) -> str:
        status, payload = self._call(
            ctx,
            "POST",
            "/auth/login",
            "",
            {"email": self._email, "password": self._password},
        )
        data = as_dict(payload.get("data"))
        token = str(data.get("access_token") or "")
        if status != 200 or payload.get("code") not in (0, None) or not token:
            message = str(payload.get("message") or "")
            raise ApiError(
                f"{self.site.platform_name} 自动登录失败: HTTP {status}"
                + (f" {message}" if message else "")
            )
        self._token = token
        self._refresh_token = str(data.get("refresh_token") or "")
        user = as_dict(data.get("user"))
        if user.get("id") is not None:
            self._user_id = str(user.get("id"))
        return token

    def _refresh(self, ctx: AccountContext) -> str:
        if not self._refresh_token:
            return ""
        status, payload = self._call(
            ctx,
            "POST",
            "/auth/refresh",
            "",
            {"refresh_token": self._refresh_token},
        )
        data = as_dict(payload.get("data"))
        token = str(data.get("access_token") or "")
        if status != 200 or payload.get("code") not in (0, None) or not token:
            return ""
        self._token = token
        self._refresh_token = str(data.get("refresh_token") or self._refresh_token)
        return token

    def _status(self, ctx: AccountContext, token: str) -> tuple[int, dict[str, Any]]:
        return self._call(ctx, "GET", "/ext/checkin/status", token)

    def _claim(self, ctx: AccountContext, token: str) -> tuple[int, dict[str, Any]]:
        return self._call(ctx, "POST", "/ext/checkin", token, {})

    def _balance(
        self,
        ctx: AccountContext,
        token: str,
    ) -> tuple[int | float | None, str | None]:
        status, payload = self._call(ctx, "GET", "/auth/me", token)
        if status != 200 or payload.get("code") not in (0, None):
            return None, "余额接口不可用"
        data = as_dict(payload.get("data"))
        user = as_dict(data.get("user") or data)
        value = first_number(user.get("balance"), data.get("balance"))
        if value is None:
            return None, "余额字段不可用"
        return value, None

    def _call(
        self,
        ctx: AccountContext,
        method: str,
        path: str,
        token: str,
        body: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        headers = {"Accept": "application/json", "User-Agent": UA}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        try:
            response = ctx.http.request(
                method,
                self.site.base_url + API_PREFIX + path,
                headers=headers,
                json_body=body,
            )
        except Exception as exc:  # noqa: BLE001 - network errors become check-in failures
            raise ApiError(f"{self.site.platform_name} 请求失败: {exc}") from exc
        return response.status, as_dict(response_json(response))

    def _failed(
        self,
        message: str,
        *,
        error_type: str,
        detail: str = "",
        current: int | float | None = None,
        points_message: str = "签到失败",
    ) -> CheckinResult:
        return CheckinResult(
            status="failed",
            message=message,
            points=normalize_points(
                gained=None,
                current=current,
                unit=POINTS_UNIT,
                explicit_source="api_unavailable",
                message=points_message,
            ),
            error_type=error_type,
            error_detail=detail[:200],
        )


class Sub2ApiPlatform:
    def __init__(
        self,
        site: Sub2ApiSite,
        token: str = "",
        refresh_token: str = "",
        user_id: str = "",
        email: str = "",
        password: str = "",
    ) -> None:
        self.site = site
        self.platform = site.site_code
        self.accounts = (site.spec,)
        self._token = token
        self._refresh_token = refresh_token
        self._user_id = user_id
        self._email = email
        self._password = password

    def account_adapter(self, account_id: str) -> Sub2ApiAdapter:
        if account_id != "default":
            raise KeyError(f"未知 {self.site.site_code} 账户: {account_id}")
        return Sub2ApiAdapter(
            self.site,
            token=self._token,
            refresh_token=self._refresh_token,
            user_id=self._user_id,
            email=self._email,
            password=self._password,
        )
