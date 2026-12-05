"""Zhipu Qingyan (ChatGLM) daily login score adapter.

The mobile app claims the daily login reward via the member API. The API is
signed with a rolling timestamp/nonce/MD5 header triple, and the access token
is a 24h JWT. A refresh token (when present) rotates the pair.
"""

from __future__ import annotations

import base64
import hashlib
import json
import time
import uuid
from typing import Any

from src.core.errors import ApiError, RefreshFailed, RefreshRequired
from src.core.models import AccountRef, CheckinResult, PointsResult, RotationResult
from src.core.points import normalize_points
from src.core.secrets import SecretSpec
from src.platforms.base import AccountContext, AccountSpec, Credentials
from src.platforms.util import as_dict, response_json

API_BASE = "https://chatglm.cn"
DAILY_LOGIN_URL = API_BASE + "/chatglm/member-api/member/daily_login_score"
USER_INFO_URL = API_BASE + "/chatglm/user-api/user/info"
REFRESH_URL = API_BASE + "/chatglm/user-api/user/refresh"
TASK_CENTER_URL = API_BASE + "/chatglm/agent-api/task/center"
TASK_CLICK_URL = API_BASE + "/chatglm/agent-api/task/click"
TASK_COMPLETE_URL = API_BASE + "/chatglm/agent-api/task/complete"
SIGN_SECRET = "8a1317a7468aa3ad86e997d08f3f31cb"
MOBILE_UA = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
)
APP_VERSION = "3.8.6"
UNIT = "积分"

CHATGLM_SECRET = SecretSpec(
    logical_name="chatglm_token",
    primary="CHECKIN_CHATGLM_TOKEN",
    legacy=("CHATGLM_TOKEN",),
    rolling=True,
)
CHATGLM_REFRESH_SECRET = SecretSpec(
    logical_name="chatglm_refresh",
    primary="CHECKIN_CHATGLM_REFRESH_TOKEN",
    legacy=("CHATGLM_REFRESH_TOKEN",),
)

CHATGLM_ACCOUNT = AccountRef(
    platform="chatglm",
    platform_name="智谱清言",
    account_id="default",
    account_key="chatglm:default",
    account_label="chatglm",
)
CHATGLM_SPEC = AccountSpec(
    platform="chatglm",
    platform_name="智谱清言",
    account_id="default",
    account_key="chatglm:default",
    secret_specs=(CHATGLM_SECRET,),
    rolling=True,
    schedule_profiles=frozenset({"morning", "midmorning", "afternoon", "manual"}),
    enabled_flag="CHATGLM_ENABLED",
    account_label="chatglm",
)


def _sign() -> tuple[str, str, str]:
    raw = str(int(time.time() * 1000))
    digits = [int(c) for c in raw]
    check = (sum(digits) - digits[-2]) % 10
    timestamp = raw[:-2] + str(check) + raw[-1]
    nonce = uuid.uuid4().hex
    sign = hashlib.md5(f"{timestamp}-{nonce}-{SIGN_SECRET}".encode()).hexdigest()
    return timestamp, nonce, sign


def _jwt_payload(token: str) -> dict[str, Any]:
    try:
        part = token.split(".")[1]
        part += "=" * (-len(part) % 4)
        data = json.loads(base64.urlsafe_b64decode(part))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 - opaque tokens are allowed
        return {}


def _number(value: Any) -> int | float | None:
    if value is None:
        return None
    try:
        number = float(str(value))
    except (TypeError, ValueError):
        return None
    return int(number) if number.is_integer() else number


class ChatGLMAdapter:
    def __init__(self, account: AccountRef = CHATGLM_ACCOUNT) -> None:
        self.account = account
        self._tokens: dict[str, str] = {}
        self._refresh_tokens: dict[str, str] = {}
        self._warnings: dict[str, str] = {}

    def resolve_credentials(self, ctx: AccountContext) -> Credentials:
        secret = ctx.secrets.require(CHATGLM_SECRET)
        raw = secret.value.strip()
        data: dict[str, Any] = {}
        token = raw
        if raw.startswith("{"):
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise ApiError("ChatGLM token secret 不是合法 JSON") from exc
            if not isinstance(parsed, dict):
                raise ApiError("ChatGLM token secret 不是 JSON 对象")
            data = parsed
            token = str(data.get("token") or data.get("access_token") or "")

        key = ctx.account.account_key
        token = self._tokens.get(key) or token
        if not token:
            raise ApiError("ChatGLM token 为空")

        refresh = self._refresh_tokens.get(key) or str(data.get("refresh_token") or "")
        if not refresh:
            extra = ctx.secrets.resolve(CHATGLM_REFRESH_SECRET)
            if extra is not None:
                refresh = extra.value.strip()

        merged = dict(data)
        merged["token"] = token
        merged["refresh_token"] = refresh
        exp = _jwt_payload(refresh).get("exp")
        if isinstance(exp, (int, float)):
            days = int((exp - time.time()) // 86400)
            if days <= 30:
                self._warnings[key] = f"refresh token 将在 {days} 天后过期，请重新登录"
            else:
                self._warnings.pop(key, None)
        return Credentials(raw=raw, source_key=secret.source_key, data=merged)

    def refresh(self, ctx: AccountContext, creds: Credentials) -> RotationResult | None:
        key = ctx.account.account_key
        refresh_token = self._refresh_tokens.get(key) or str(creds.data.get("refresh_token") or "")
        if not refresh_token:
            return None

        status, payload = self._call(
            ctx,
            "POST",
            REFRESH_URL,
            token=refresh_token,
            body={},
            refresh=True,
            device_token=str(creds.data.get("token") or ""),
        )
        data = as_dict(as_dict(payload).get("result"))
        token = str(data.get("access_token") or "")
        new_refresh = str(data.get("refresh_token") or refresh_token)
        if status != 200 or not token:
            message = str(as_dict(payload).get("message") or "")
            raise RefreshFailed(f"ChatGLM 续期失败: HTTP {status} {message}".strip())

        self._tokens[key] = token
        self._refresh_tokens[key] = new_refresh
        return RotationResult(
            new_value=json.dumps(
                {"token": token, "refresh_token": new_refresh},
                ensure_ascii=False,
            ),
            reason="chatglm_refresh",
        )

    def checkin(self, ctx: AccountContext, creds: Credentials) -> CheckinResult:
        token = self._token(ctx, creds)
        status, payload = self._call(ctx, "POST", DAILY_LOGIN_URL, token=token, body={})
        data = as_dict(payload)
        code = data.get("status")
        message = str(data.get("message") or "")

        if status == 401 or code in (401, 40104):
            return self._auth_failure(creds)

        login_status = "unknown"
        login_gained = None
        login_current = None
        login_note = ""
        if code == 0:
            login_status = "success"
            login_gained = _number(as_dict(data.get("result")).get("score"))
            login_current = self._current_points(ctx, token)
            login_note = "每日登录"
        elif code == 10001:
            login_status = "already_checked"
            login_current = self._current_points(ctx, token)
            login_note = "每日登录已领取"
        elif code == 500 and "活动已结束" in message:
            login_status = "skipped"
            login_note = "每日登录活动已结束"
        else:
            login_status = "failed"
            login_note = f"每日登录失败: {message or code}"

        task_gained, task_balance, task_titles, task_errors = self._complete_daily_tasks(ctx, token)
        total_gained = (login_gained or 0) + (task_gained or 0)
        if isinstance(total_gained, float) and total_gained.is_integer():
            total_gained = int(total_gained)
        current = task_balance if task_balance is not None else login_current

        parts: list[str] = []
        if login_status == "failed":
            parts.append(login_note)
        elif login_gained:
            parts.append(f"每日登录 +{login_gained}")
        elif login_status == "already_checked":
            parts.append("每日登录已领取")
        elif login_status == "skipped":
            parts.append(login_note)
        if task_titles:
            parts.append(f"每日任务 +{task_gained}（{'、'.join(task_titles)}）")
        elif task_errors:
            parts.append("每日任务异常: " + "；".join(task_errors))
        if not parts:
            parts.append(login_note or message or "无新增积分")

        summary = "；".join(parts)
        if login_status == "failed" and not task_titles:
            return CheckinResult(
                status="failed",
                message=self._with_warning(ctx, summary),
                error_type="api_error",
                error_detail=(message or str(code))[:200],
            )

        if total_gained > 0:
            result_status = "success"
        elif login_status == "success":
            result_status = "success"
        elif login_status == "already_checked":
            result_status = "already_checked"
        elif login_status == "skipped":
            result_status = "skipped"
        else:
            result_status = "failed"

        points = normalize_points(
            gained=total_gained if total_gained > 0 else None,
            current=current,
            unit=UNIT,
            explicit_source="api_field" if current is not None else None,
            message=summary,
        )
        return CheckinResult(
            status=result_status,
            message=self._with_warning(ctx, summary),
            points=points,
            skipped_reason="inactive" if result_status == "skipped" else None,
        )

    def _complete_daily_tasks(
        self,
        ctx: AccountContext,
        token: str,
    ) -> tuple[int | float, int | float | None, list[str], list[str]]:
        try:
            status, payload = self._call(ctx, "GET", TASK_CENTER_URL, token=token)
        except Exception as exc:  # noqa: BLE001 - task bonus must not break check-in
            return 0, None, [], [str(exc)[:80]]

        data = as_dict(payload)
        if status != 200 or data.get("status") != 0:
            return 0, None, [], [str(data.get("message") or f"HTTP {status}")[:80]]

        result = as_dict(data.get("result"))
        balance = _number(as_dict(result.get("user_info")).get("points_balance"))
        gained: int | float = 0
        titles: list[str] = []
        errors: list[str] = []

        for category in result.get("categories") or []:
            cat = as_dict(category)
            if cat.get("code") != "daily":
                continue
            for task in cat.get("tasks") or []:
                item = as_dict(task)
                if item.get("status") == 3:
                    continue
                task_id = str(item.get("task_id") or "")
                if not task_id:
                    continue
                title = str(item.get("title") or task_id)
                try:
                    self._call(ctx, "POST", TASK_CLICK_URL, token=token, body={"task_id": task_id})
                except Exception:  # noqa: BLE001 - click is only tracking
                    pass
                try:
                    cstatus, cpayload = self._call(
                        ctx, "POST", TASK_COMPLETE_URL, token=token, body={"task_id": task_id}
                    )
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{title}:{str(exc)[:40]}")
                    continue
                cdata = as_dict(cpayload)
                if cstatus == 200 and cdata.get("status") == 0:
                    cresult = as_dict(cdata.get("result"))
                    reward = as_dict(cresult.get("reward"))
                    gained += _number(reward.get("points_awarded")) or 0
                    titles.append(title)
                    new_balance = _number(as_dict(cresult.get("user_info")).get("points_balance"))
                    if new_balance is not None:
                        balance = new_balance
                else:
                    errors.append(f"{title}:{cdata.get('message') or f'HTTP {cstatus}'}")

        return gained, balance, titles, errors

    def _with_warning(self, ctx: AccountContext, message: str) -> str:
        warning = self._warnings.get(ctx.account.account_key)
        return f"{message}；{warning}" if warning else message

    def fetch_points(self, ctx: AccountContext, creds: Credentials) -> PointsResult:
        token = self._token(ctx, creds)
        current = self._current_points(ctx, token)
        return PointsResult(
            gained=None,
            current=current,
            unit=UNIT,
            source="api_field" if current is not None else "api_unavailable",
            message="来自用户信息 left_score" if current is not None else "用户信息未返回 left_score",
        )

    def _token(self, ctx: AccountContext, creds: Credentials) -> str:
        token = self._tokens.get(ctx.account.account_key) or str(creds.data.get("token") or creds.raw)
        if not token:
            raise ApiError("ChatGLM token 为空")
        return token

    def _auth_failure(self, creds: Credentials) -> CheckinResult:
        if creds.data.get("refresh_token"):
            raise RefreshRequired("ChatGLM token 已失效，需要刷新")
        return CheckinResult(
            status="failed",
            message="ChatGLM token 已过期，请重新登录获取",
            error_type="auth_expired",
        )

    def _current_points(self, ctx: AccountContext, token: str) -> int | float | None:
        try:
            status, payload = self._call(ctx, "GET", USER_INFO_URL, token=token)
        except Exception:  # noqa: BLE001 - points lookup must not break the check-in
            return None
        if status != 200:
            return None
        member = as_dict(as_dict(as_dict(payload).get("result")).get("member_info"))
        return _number(member.get("left_score"))

    def _call(
        self,
        ctx: AccountContext,
        method: str,
        url: str,
        *,
        token: str,
        body: Any = None,
        refresh: bool = False,
        device_token: str = "",
    ) -> tuple[int, Any]:
        headers = self._headers(token, refresh=refresh, device_token=device_token)
        try:
            response = ctx.http.request(method, url, headers=headers, json_body=body)
        except Exception as exc:  # noqa: BLE001
            raise ApiError(f"ChatGLM 请求失败: {exc}") from exc
        return response.status, response_json(response)

    @staticmethod
    def _headers(token: str, *, refresh: bool, device_token: str = "") -> dict[str, str]:
        timestamp, nonce, sign = _sign()
        device_id = str(_jwt_payload(token).get("device_id") or "")
        if not device_id and device_token:
            device_id = str(_jwt_payload(device_token).get("device_id") or "")
        headers = {
            "Content-Type": "application/json;charset=utf-8",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "User-Agent": MOBILE_UA,
            "App-Name": "chatglm_h5" if refresh else "chatglm",
            "X-Device-Id": device_id or uuid.uuid4().hex,
            "X-Request-Id": uuid.uuid4().hex,
            "X-App-Platform": "h5" if refresh else "android",
            "X-App-Version": "0.0.1" if refresh else APP_VERSION,
            "X-Timestamp": timestamp,
            "X-Nonce": nonce,
            "X-Sign": sign,
            "Authorization": "Bearer " + token,
            "Origin": API_BASE,
            "Referer": API_BASE + "/",
        }
        if refresh:
            headers.update(
                {
                    "Platform": "h5",
                    "Version": "0.0.1",
                    "fr": "",
                    "X-App-fr": "",
                    "X-Exp-Groups": "",
                    "X-Device-Model": "",
                    "X-Device-Brand": "",
                    "X-app-site": "",
                }
            )
        return headers


class ChatGLMPlatform:
    platform = "chatglm"
    accounts = (CHATGLM_SPEC,)

    def account_adapter(self, account_id: str) -> ChatGLMAdapter:
        if account_id != CHATGLM_ACCOUNT.account_id:
            raise KeyError(f"未知 ChatGLM 账户: {account_id}")
        return ChatGLMAdapter(CHATGLM_ACCOUNT)


def chatglm_platform() -> ChatGLMPlatform:
    return ChatGLMPlatform()
