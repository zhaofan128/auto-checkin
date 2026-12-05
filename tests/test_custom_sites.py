import json
from types import SimpleNamespace

from src.config.registry import build_default_registry
from src.core.http import HttpResponse
from src.platforms.newapi.custom import CustomNewApiAdapter, custom_platforms


class FakeHttp:
    def __init__(self, routes, failures=()):
        self.routes = routes
        self.failures = set(failures)
        self.calls = []

    def request(self, method, url, *, headers=None, json_body=None, **kwargs):
        self.calls.append((method, url, dict(headers or {}), json_body))
        for (route_method, suffix), payload in self.routes.items():
            if method == route_method and url.endswith(suffix):
                status = 401 if (route_method, suffix) in self.failures else 200
                return HttpResponse(status=status, headers={}, body=json.dumps(payload).encode())
        return HttpResponse(status=404, headers={}, body=b'{"success":false}')


def test_custom_platforms_empty_or_invalid():
    assert custom_platforms({}) == []
    assert custom_platforms({"CHECKIN_CUSTOM_SITES": "not-json"}) == []
    assert custom_platforms({"CHECKIN_CUSTOM_SITES": "{}"}) == []


def test_custom_platforms_parse_and_normalise():
    raw = json.dumps(
        [
            {"id": "My Site", "name": "我的中转", "base_url": "api.example.com/", "token": "t1", "user_id": 7},
            {"name": "No Token", "base_url": "https://nope.example.com"},
            {"id": "My Site", "name": "第二个", "base_url": "http://second.example.com", "token": "t2"},
            {"name": "Password Only", "base_url": "https://pw.example.com", "username": "u", "password": "p"},
        ]
    )
    platforms = custom_platforms({"CHECKIN_CUSTOM_SITES": raw})
    assert len(platforms) == 3
    first, second, third = platforms
    assert first.platform == "custom_my_site"
    assert first.site.base_url == "https://api.example.com"
    assert first.site.platform_name == "我的中转"
    assert second.platform == "custom_my_site_3"
    assert second.site.base_url == "http://second.example.com"
    assert "morning" in first.accounts[0].schedule_profiles
    assert third.site.base_url == "https://pw.example.com"


def test_custom_adapter_uses_synced_token():
    raw = json.dumps(
        [{"id": "demo", "name": "Demo", "base_url": "https://demo.example.com", "token": "tok", "user_id": "42"}]
    )
    platform = custom_platforms({"CHECKIN_CUSTOM_SITES": raw})[0]
    adapter = platform.account_adapter("default")
    assert isinstance(adapter, CustomNewApiAdapter)
    creds = adapter.resolve_credentials(None)  # type: ignore[arg-type]
    assert creds.raw == "tok"
    assert adapter._authenticate(None, creds).user_id == "42"  # type: ignore[arg-type]


def test_registry_includes_custom_sites(monkeypatch):
    raw = json.dumps(
        [{"id": "demo", "name": "Demo", "base_url": "https://demo.example.com", "token": "tok"}]
    )
    monkeypatch.setenv("CHECKIN_CUSTOM_SITES", raw)
    registry = build_default_registry()
    keys = [spec.account_key for spec in registry.all_specs()]
    assert "custom_demo:default" in keys
    assert len(keys) == 9
    assert len(registry.select("morning")) == 9


def test_custom_adapter_checkin_flow():
    raw = json.dumps(
        [{"id": "demo", "name": "Demo", "base_url": "https://demo.example.com", "token": "tok", "user_id": "42"}]
    )
    adapter = custom_platforms({"CHECKIN_CUSTOM_SITES": raw})[0].account_adapter("default")
    http = FakeHttp({
        ("GET", "/api/user/checkin"): {"success": True, "data": {"stats": {"checked_in_today": False}}},
        ("GET", "/api/user/self"): {"success": True, "data": {"quota": 1200}},
        ("POST", "/api/user/checkin"): {"success": True, "data": {"quota_awarded": 100}},
    })
    ctx = SimpleNamespace(http=http, force=False, dry_run=False)

    result = adapter.checkin(ctx, adapter.resolve_credentials(ctx))

    assert result.status == "success"
    assert result.points is not None
    assert result.points.gained == 100
    assert result.points.current == 1200
    claim_call = [call for call in http.calls if call[0] == "POST"][0]
    assert claim_call[2]["Authorization"] == "Bearer tok"
    assert claim_call[2]["New-Api-User"] == "42"


def test_custom_adapter_already_checked_in():
    raw = json.dumps(
        [{"id": "demo", "name": "Demo", "base_url": "https://demo.example.com", "token": "tok"}]
    )
    adapter = custom_platforms({"CHECKIN_CUSTOM_SITES": raw})[0].account_adapter("default")
    http = FakeHttp({
        ("GET", "/api/user/checkin"): {"success": True, "data": {"stats": {"checked_in_today": True}}},
        ("GET", "/api/user/self"): {"success": True, "data": {"quota": 900}},
    })
    ctx = SimpleNamespace(http=http, force=False, dry_run=False)

    result = adapter.checkin(ctx, adapter.resolve_credentials(ctx))

    assert result.status == "already_checked"
    assert result.points is not None
    assert result.points.current == 900
    assert not [call for call in http.calls if call[0] == "POST"]


def test_custom_adapter_password_mode_rolls_token_and_logs_out():
    raw = json.dumps(
        [{
            "id": "demo",
            "name": "Demo",
            "base_url": "https://demo.example.com",
            "token": "",
            "username": "alice",
            "password": "secret",
        }]
    )
    adapter = custom_platforms({"CHECKIN_CUSTOM_SITES": raw})[0].account_adapter("default")
    http = FakeHttp({
        ("POST", "/api/user/login"): {
            "success": True,
            "data": {"access_token": "fresh-token", "user": {"id": 42}},
        },
        ("GET", "/api/user/checkin"): {"success": True, "data": {"stats": {"checked_in_today": False}}},
        ("GET", "/api/user/self"): {"success": True, "data": {"quota": 500}},
        ("POST", "/api/user/checkin"): {"success": True, "data": {"quota_awarded": 10}},
        ("POST", "/api/user/logout"): {"success": True},
    })
    ctx = SimpleNamespace(http=http, force=False, dry_run=False)
    creds = adapter.resolve_credentials(ctx)
    assert creds.raw == "alice"
    assert creds.data["mode"] == "password"

    result = adapter.checkin(ctx, creds)

    assert result.status == "success"
    assert result.points is not None
    assert result.points.gained == 10
    login = [call for call in http.calls if call[1].endswith("/api/user/login")][0]
    assert login[3] == {"username": "alice", "password": "secret"}
    claim = [call for call in http.calls if call[0] == "POST" and call[1].endswith("/api/user/checkin")][0]
    assert claim[2]["Authorization"] == "Bearer fresh-token"
    assert claim[2]["New-Api-User"] == "42"
    assert any(call[1].endswith("/api/user/logout") for call in http.calls)


def test_custom_adapter_falls_back_to_token_and_keeps_session():
    raw = json.dumps(
        [{
            "id": "demo",
            "name": "Demo",
            "base_url": "https://demo.example.com",
            "token": "captured",
            "username": "alice",
            "password": "secret",
        }]
    )
    adapter = custom_platforms({"CHECKIN_CUSTOM_SITES": raw})[0].account_adapter("default")
    http = FakeHttp(
        {
            ("POST", "/api/user/login"): {"success": False, "message": "turnstile"},
            ("GET", "/api/user/checkin"): {"success": True, "data": {"stats": {"checked_in_today": True}}},
            ("GET", "/api/user/self"): {"success": True, "data": {"quota": 300}},
        },
        failures={("POST", "/api/user/login")},
    )
    ctx = SimpleNamespace(http=http, force=False, dry_run=False)

    result = adapter.checkin(ctx, adapter.resolve_credentials(ctx))

    assert result.status == "already_checked"
    assert result.points is not None
    assert result.points.current == 300
    status_call = [call for call in http.calls if call[1].endswith("/api/user/checkin")][0]
    assert status_call[2]["Authorization"] == "Bearer captured"
    assert not any(call[1].endswith("/api/user/logout") for call in http.calls)


