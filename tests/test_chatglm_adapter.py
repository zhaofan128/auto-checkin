import base64
import json

from src.platforms.chatglm.adapter import (
    CHATGLM_ACCOUNT,
    DAILY_LOGIN_URL,
    REFRESH_URL,
    TASK_CENTER_URL,
    TASK_CLICK_URL,
    TASK_COMPLETE_URL,
    USER_INFO_URL,
    ChatGLMAdapter,
)
from tests.fakes import FakeHttp, make_context, response


def fake_jwt(device: str = "dev-1") -> str:
    header = base64.urlsafe_b64encode(b'{"alg":"none"}').rstrip(b"=").decode()
    payload = base64.urlsafe_b64encode(
        json.dumps({"device_id": device}).encode()
    ).rstrip(b"=").decode()
    return f"{header}.{payload}.sig"


def chatglm_env(**extra: str) -> dict[str, str]:
    env = {"CHECKIN_CHATGLM_TOKEN": fake_jwt()}
    env.update(extra)
    return env


def test_chatglm_success_returns_gained_and_current(tmp_path):
    headers_seen = {}

    def handler(method, url, **kwargs):
        if url == DAILY_LOGIN_URL:
            headers_seen.update(kwargs.get("headers") or {})
            return response({"status": 0, "result": {"score": "200.00"}})
        if url == USER_INFO_URL:
            return response(
                {"status": 0, "result": {"member_info": {"left_score": "1610.23"}}}
            )
        return response({}, 404)

    http = FakeHttp(handler)
    ctx = make_context(tmp_path, http, CHATGLM_ACCOUNT, chatglm_env())
    adapter = ChatGLMAdapter()
    creds = adapter.resolve_credentials(ctx)
    result = adapter.checkin(ctx, creds)

    assert result.status == "success"
    assert result.points is not None
    assert result.points.gained == 200
    assert result.points.current == 1610.23
    assert result.points.unit == "积分"
    assert result.points.source == "api_field"
    assert headers_seen["Authorization"].startswith("Bearer ")
    assert headers_seen["X-Device-Id"] == "dev-1"
    assert headers_seen["App-Name"] == "chatglm"
    assert len(headers_seen["X-Sign"]) == 32


def test_chatglm_already_claimed_has_no_gain(tmp_path):
    def handler(method, url, **kwargs):
        if url == DAILY_LOGIN_URL:
            return response({"status": 10001, "message": "今日已领取"})
        if url == USER_INFO_URL:
            return response(
                {"status": 0, "result": {"member_info": {"left_score": "1610.23"}}}
            )
        return response({}, 404)

    http = FakeHttp(handler)
    ctx = make_context(tmp_path, http, CHATGLM_ACCOUNT, chatglm_env())
    adapter = ChatGLMAdapter()
    creds = adapter.resolve_credentials(ctx)
    result = adapter.checkin(ctx, creds)

    assert result.status == "already_checked"
    assert result.points is not None
    assert result.points.gained is None
    assert result.points.current == 1610.23
    assert result.points.source == "api_field"


def test_chatglm_expired_without_refresh_token_fails(tmp_path):
    def handler(method, url, **kwargs):
        return response({"status": 40104, "message": "unauthorized user"}, 401)

    http = FakeHttp(handler)
    ctx = make_context(tmp_path, http, CHATGLM_ACCOUNT, chatglm_env())
    adapter = ChatGLMAdapter()
    creds = adapter.resolve_credentials(ctx)
    result = adapter.checkin(ctx, creds)

    assert result.status == "failed"
    assert result.error_type == "auth_expired"


def test_chatglm_daily_tasks_award_points(tmp_path):
    def handler(method, url, **kwargs):
        if url == DAILY_LOGIN_URL:
            return response({"status": 10001, "message": "今日已领取"})
        if url == USER_INFO_URL:
            return response(
                {"status": 0, "result": {"member_info": {"left_score": "7110.23"}}}
            )
        if url == TASK_CENTER_URL:
            return response(
                {
                    "status": 0,
                    "result": {
                        "user_info": {"points_balance": "7110.23"},
                        "categories": [
                            {
                                "code": "daily",
                                "tasks": [
                                    {"task_id": "t1", "title": "与伙伴对话", "status": 1},
                                    {"task_id": "t2", "title": "与群聊对话", "status": 1},
                                ],
                            },
                            {
                                "code": "newbie",
                                "tasks": [
                                    {"task_id": "n1", "title": "新手任务", "status": 1}
                                ],
                            },
                        ],
                    },
                }
            )
        if url == TASK_CLICK_URL:
            return response({"status": 0})
        if url == TASK_COMPLETE_URL:
            return response(
                {
                    "status": 0,
                    "result": {
                        "reward": {"points_awarded": 500},
                        "user_info": {"points_balance": "7610.23"},
                    },
                }
            )
        return response({}, 404)

    http = FakeHttp(handler)
    ctx = make_context(tmp_path, http, CHATGLM_ACCOUNT, chatglm_env())
    adapter = ChatGLMAdapter()
    creds = adapter.resolve_credentials(ctx)
    result = adapter.checkin(ctx, creds)

    assert result.status == "success"
    assert result.points is not None
    assert result.points.gained == 1000
    assert result.points.current == 7610.23
    assert "每日任务 +1000" in result.message
    assert http.calls.count(("POST", TASK_COMPLETE_URL)) == 2


def test_chatglm_refresh_rotates_and_caches_tokens(tmp_path):
    def handler(method, url, **kwargs):
        if url == REFRESH_URL:
            return response(
                {
                    "status": 0,
                    "result": {
                        "access_token": fake_jwt("dev-2"),
                        "refresh_token": "new-refresh",
                    },
                }
            )
        return response({}, 404)

    http = FakeHttp(handler)
    ctx = make_context(
        tmp_path,
        http,
        CHATGLM_ACCOUNT,
        chatglm_env(CHECKIN_CHATGLM_REFRESH_TOKEN="old-refresh"),
    )
    adapter = ChatGLMAdapter()
    creds = adapter.resolve_credentials(ctx)
    rotation = adapter.refresh(ctx, creds)

    assert rotation is not None
    data = json.loads(rotation.new_value)
    assert data["refresh_token"] == "new-refresh"
    assert data["token"].startswith("ey")

    refreshed = adapter.resolve_credentials(ctx)
    assert refreshed.data["token"] == data["token"]
    assert refreshed.data["refresh_token"] == "new-refresh"
