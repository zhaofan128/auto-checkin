"""One-off probe: dump WorkBuddy billing/growth endpoint responses (no secrets)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import requests

PLUGIN = "https://copilot.tencent.com"
REFRESH = "/v2/plugin/auth/token/refresh"
BASES = ("https://www.workbuddy.cn", "https://www.codebuddy.cn")
SAFE_GETS = (
    "/v2/billing/meter/checkin-activity-status",
    "/v2/billing/account",
    "/v2/billing/account/balance",
    "/v2/billing/balance",
    "/v2/billing/usage",
    "/v2/billing/meter/balance",
    "/v2/billing/meter/usage",
    "/v2/billing/meter/points",
    "/v2/billing/meter/quota",
    "/v2/activity/growth/points",
    "/v2/activity/growth/user/points",
    "/v2/activity/growth/user/info",
    "/v2/activity/growth/energy",
    "/v2/activity/growth/streak",
    "/v2/activity/growth/tasks",
    "/v2/activity/growth/redeem/summary",
    "/v2/activity/growth/lottery/chances",
    "/v2/activity/growth/buddy/quota",
    "/v2/activity/growth/buddy/travel/status",
    "/activity/growth/buddy/travel/status",
    "/v2/user/info",

    "/v2/billing/meter/usage-summary",
    "/v2/billing/meter/usage/detail",
    "/v2/billing/meter/summary",
    "/v2/billing/meter/credit",
    "/v2/billing/meter/credits",
    "/v2/billing/meter/credit-balance",
    "/v2/billing/meter/credit/balance",
    "/v2/billing/meter/remaining",
    "/v2/billing/meter/remaining-credits",
    "/v2/billing/meter/credit-summary",
    "/v2/billing/quota",
    "/v2/billing/subscription",
    "/v2/billing/subscription/status",
    "/v2/billing/plan",
    "/v2/billing/account/info",
    "/v2/user/account",
    "/v2/user/profile",
    "/v2/user/me",
    "/v2/user/credit",
    "/v2/user/quota",
    "/v2/usage",
    "/v2/usage/summary",
    "/v2/credits",
    "/v2/credit/balance",
)
SAFE_POSTS = (
    "/v2/billing/meter/checkin-activity-status",
    "/billing/meter/checkin-activity-status",
)


def access_token() -> str:
    refresh_token = (os.environ.get("WB_RT") or "").strip()
    if not refresh_token:
        raise SystemExit("WB_RT missing")
    response = requests.post(
        PLUGIN + REFRESH,
        headers={
            "Content-Type": "application/json",
            "X-Refresh-Token": refresh_token,
            "X-Auth-Refresh-Source": "plugin",
            "X-Domain": "copilot.tencent.com",
        },
        json={},
        timeout=20,
    )
    payload = response.json()
    token = str(((payload.get("data") or {}).get("accessToken")) or "")
    if not token:
        raise SystemExit(f"refresh failed: HTTP {response.status_code} {response.text[:200]}")
    return token


def main() -> None:
    token = access_token()
    headers = {
        "Authorization": "Bearer " + token,
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "WorkBuddy-Points-Probe/1.0",
    }
    lines: list[str] = []
    for base in BASES:
        for path in SAFE_GETS:
            try:
                response = requests.get(base + path, headers=headers, timeout=20)
                lines.append(f"GET {base}{path} -> {response.status_code}")
                lines.append(response.text[:900])
            except Exception as exc:  # noqa: BLE001
                lines.append(f"GET {base}{path} -> {type(exc).__name__}: {exc}")
            lines.append("")
        for path in SAFE_POSTS:
            try:
                response = requests.post(base + path, headers=headers, json={}, timeout=20)
                lines.append(f"POST {base}{path} -> {response.status_code}")
                lines.append(response.text[:900])
            except Exception as exc:  # noqa: BLE001
                lines.append(f"POST {base}{path} -> {type(exc).__name__}: {exc}")
            lines.append("")
    output = Path("history/points-probe.log")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines[:40]))


if __name__ == "__main__":
    main()

# trigger

# trigger2

# trigger3

# trigger4
