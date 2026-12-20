import json
from types import SimpleNamespace

from src.config.registry import build_default_registry
from src.core.http import HttpResponse
from src.platforms.newapi.custom import custom_platforms
from src.platforms.sub2api.base import Sub2ApiAdapter
from src.platforms.sub2api.custom import custom_sub2api_platforms


class FakeHttp:
    """Route table with per-call status sequences for 401-then-refresh tests."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def request(self, method, url, *, headers=None, json_body=None, **kwargs):
        self.calls.append((method, url, dict(headers or {}), json_body))
        route = self.routes.get((method, url))
        if route is None:
            return HttpResponse(status=404, headers={}, body=b'{"code":"NOT_FOUND"}')
        if isinstance(route, list):
            status, payload = route.pop(0)
        else:
            status, payload = 200, route
        return HttpResponse(status=status, headers={}, body=json.dumps(payload).encode())


def _site_raw(**overrides):
    item = {
        "id": "yeflow",
        "name": "Yezi",
        "base_url": "https://yeflow.ink",
        "vendor": "sub2api",
        "token": "tok",
    }
    item.update(overrides)
    return json.dumps([item])


def _adapter(raw):
    return custom_sub2api_platforms({"CHECKIN_CUSTOM_SITES": raw})[0].account_adapter("default")


def _ctx(http):
    return SimpleNamespace(http=http, force=False, dry_run=False)


def test_sub2api_platforms_parse_vendor_only():
    raw = json.dumps(
        [
            {"id": "yeflow", "base_url": "https://yeflow.ink", "vendor": "sub2api", "token": "t"},
            {"id": "other", "base_url": "https://other.example.com", "token": "t2"},
            {"id": "pw", "base_url": "https://pw.example.com", "vendor": "Sub2API",
             "username": "me@example.com", "password": "pw"},
            {"id": "empty", "base_url": "https://empty.example.com", "vendor": "sub2api"},
        ]
    )
    env = {"CHECKIN_CUSTOM_SITES": raw}
    platforms = custom_sub2api_platforms(env)
    assert [p.platform for p in platforms] == ["custom_yeflow", "custom_pw"]
    assert platforms[1].account_adapter("default")._email == "me@example.com"
    # New-API adapter must ignore Sub2API entries.
    assert [p.platform for p in custom_platforms(env)] == ["custom_other"]


def test_sub2api_checkin_success():
    adapter = _adapter(_site_raw())
    http = FakeHttp({
        ("GET", "https://yeflow.ink/api/v1/ext/checkin/status"): {
            "code": 0,
            "data": {"enabled": True, "checked_in": False, "reward_min": 3, "reward_max": 6},
        },
        ("POST", "https://yeflow.ink/api/v1/ext/checkin"): {
            "code": 0,
            "data": {"checked_in": True, "reward_amount": 3.66},
        },
        ("GET", "https://yeflow.ink/api/v1/auth/me"): {
            "code": 0,
            "data": {"user": {"id": 7, "balance": 12.5}},
        },
    })

    result = adapter.checkin(_ctx(http), adapter.resolve_credentials(None))

    assert result.status == "success"
    assert result.points.gained == 3.66
    assert result.points.current == 12.5
    assert result.points.unit == "余额"
    claim = [c for c in http.calls if c[0] == "POST"][0]
    assert claim[2]["Authorization"] == "Bearer tok"


def test_sub2api_already_checked_today():
    adapter = _adapter(_site_raw())
    http = FakeHttp({
        ("GET", "https://yeflow.ink/api/v1/ext/checkin/status"): {
            "code": 0,
            "data": {"enabled": True, "checked_in": True, "reward_amount": 3.66},
        },
        ("GET", "https://yeflow.ink/api/v1/auth/me"): {
            "code": 0,
            "data": {"user": {"balance": 20}},
        },
    })

    result = adapter.checkin(_ctx(http), adapter.resolve_credentials(None))

    assert result.status == "already_checked"
    assert "3.66" in result.message
    assert result.points.current == 20
    assert not [c for c in http.calls if c[0] == "POST"]


def test_sub2api_checkin_disabled():
    adapter = _adapter(_site_raw())
    http = FakeHttp({
        ("GET", "https://yeflow.ink/api/v1/ext/checkin/status"): {
            "code": 0,
            "data": {"enabled": False},
        },
    })

    result = adapter.checkin(_ctx(http), adapter.resolve_credentials(None))

    assert result.status == "skipped"
    assert result.skipped_reason == "checkin_disabled"


def test_sub2api_password_login_rolls_session_and_logs_out():
    adapter = _adapter(
        _site_raw(token="", username="me@example.com", password="secret")
    )
    http = FakeHttp({
        ("POST", "https://yeflow.ink/api/v1/auth/login"): {
            "code": 0,
            "data": {
                "access_token": "fresh",
                "refresh_token": "refresh-1",
                "user": {"id": 9},
            },
        },
        ("GET", "https://yeflow.ink/api/v1/ext/checkin/status"): {
            "code": 0,
            "data": {"enabled": True, "checked_in": False},
        },
        ("POST", "https://yeflow.ink/api/v1/ext/checkin"): {
            "code": 0,
            "data": {"reward_amount": 5.2},
        },
        ("GET", "https://yeflow.ink/api/v1/auth/me"): {
            "code": 0,
            "data": {"user": {"balance": 30}},
        },
        ("POST", "https://yeflow.ink/api/v1/auth/logout"): {"code": 0},
    })

    creds = adapter.resolve_credentials(None)
    assert creds.data["mode"] == "password"
    result = adapter.checkin(_ctx(http), creds)

    assert result.status == "success"
    login = [c for c in http.calls if c[1].endswith("/auth/login")][0]
    assert login[3] == {"email": "me@example.com", "password": "secret"}
    status = [c for c in http.calls if c[1].endswith("/ext/checkin/status")][0]
    assert status[2]["Authorization"] == "Bearer fresh"
    logout = [c for c in http.calls if c[1].endswith("/auth/logout")][0]
    assert logout[3] == {"refresh_token": "refresh-1"}


def test_sub2api_refreshes_expired_access_token():
    adapter = _adapter(_site_raw(token="expired", refresh_token="refresh-0"))
    http = FakeHttp({
        ("GET", "https://yeflow.ink/api/v1/ext/checkin/status"): [
            (401, {"code": "UNAUTHORIZED", "message": "token expired"}),
            (200, {"code": 0, "data": {"enabled": True, "checked_in": True,
                                       "reward_amount": 3.0}}),
        ],
        ("POST", "https://yeflow.ink/api/v1/auth/refresh"): {
            "code": 0,
            "data": {"access_token": "new-token", "refresh_token": "refresh-1"},
        },
        ("GET", "https://yeflow.ink/api/v1/auth/me"): {
            "code": 0,
            "data": {"user": {"balance": 9}},
        },
    })

    result = adapter.checkin(_ctx(http), adapter.resolve_credentials(None))

    assert result.status == "already_checked"
    refresh = [c for c in http.calls if c[1].endswith("/auth/refresh")][0]
    assert refresh[3] == {"refresh_token": "refresh-0"}
    last_status = [c for c in http.calls if c[1].endswith("/ext/checkin/status")][-1]
    assert last_status[2]["Authorization"] == "Bearer new-token"


def test_sub2api_token_expired_without_refresh_reports_auth_expired():
    adapter = _adapter(_site_raw(token="expired"))
    http = FakeHttp({
        ("GET", "https://yeflow.ink/api/v1/ext/checkin/status"): [
            (401, {"code": "UNAUTHORIZED", "message": "token expired"}),
        ],
    })

    result = adapter.checkin(_ctx(http), adapter.resolve_credentials(None))

    assert result.status == "failed"
    assert result.error_type == "auth_expired"


def test_registry_routes_sub2api_vendor(monkeypatch):
    monkeypatch.setenv("CHECKIN_CUSTOM_SITES", _site_raw())
    registry = build_default_registry()
    keys = [spec.account_key for spec in registry.all_specs()]
    assert "custom_yeflow:default" in keys
    adapter = registry.adapter_for("custom_yeflow:default").account_adapter("default")
    assert isinstance(adapter, Sub2ApiAdapter)
