import json

from src.config.registry import build_default_registry
from src.platforms.newapi.custom import CustomNewApiAdapter, custom_platforms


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
        ]
    )
    platforms = custom_platforms({"CHECKIN_CUSTOM_SITES": raw})
    assert len(platforms) == 2
    first, second = platforms
    assert first.platform == "custom_my_site"
    assert first.site.base_url == "https://api.example.com"
    assert first.site.platform_name == "我的中转"
    assert second.platform == "custom_my_site_3"
    assert second.site.base_url == "http://second.example.com"
    assert "morning" in first.accounts[0].schedule_profiles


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
    assert len(keys) == 10
    assert len(registry.select("morning")) == 10
