#!/usr/bin/env bash
# 服务器环境安装（Ubuntu 24.04）。Node 需已安装 18+。
set -e

ROOT="${CHECKIN_ROOT:-/opt/auto-checkin}"
cd "$ROOT"

export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq git curl xvfb gh python3.12-venv cron

python3 -m venv .venv
.venv/bin/pip install -q -U pip
.venv/bin/pip install -q -r requirements.txt
.venv/bin/python -m playwright install --with-deps chromium

npm ci --no-audit --no-fund
npx playwright install --with-deps chromium

echo "安装完成：$ROOT"
