#!/usr/bin/env bash
# 启动 cron（容器没有 systemd，重启后需要再执行一次本脚本）
set -e

ROOT="${CHECKIN_ROOT:-/opt/auto-checkin}"
export DEBIAN_FRONTEND=noninteractive
apt-get install -y -qq cron >/dev/null 2>&1 || true

install -m 644 "$ROOT/scripts/server/auto-checkin.cron" /etc/cron.d/auto-checkin
service cron start >/dev/null 2>&1 || true

if pgrep -x cron >/dev/null; then
  echo "cron 已启动"
else
  echo "cron 未能启动，请检查容器是否允许后台进程" >&2
  exit 1
fi
