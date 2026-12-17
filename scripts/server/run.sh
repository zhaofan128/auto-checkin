#!/usr/bin/env bash
# 服务器端单次签到：拉取最新状态 -> 解密凭证 -> Python/星流签到 -> 回写日志与凭证包。
# 用法: scripts/server/run.sh [quota|morning|midmorning|qoder|afternoon|manual]
set -u

ROOT="${CHECKIN_ROOT:-/opt/auto-checkin}"
cd "$ROOT" || exit 1

if [ -f .env ]; then
  set -a
  . ./.env
  set +a
fi

PROFILE="${1:-manual}"
REPO="${CHECKIN_GITHUB_REPO:-zhaofan128/auto-checkin}"

if [ -z "${DEVICE_SYNC_KEY:-}" ]; then
  echo "$(date -Is) DEVICE_SYNC_KEY 未配置，跳过本次运行" >&2
  exit 3
fi
export CHECKIN_HISTORY_DIR="$ROOT/history"
export CHECKIN_STATE_DIR="$ROOT/state"
export CHECKIN_GITHUB_REPO="$REPO"
export CHECKIN_ROTATED_FILE="$ROOT/.runtime/rotated-secrets.json"

mkdir -p .runtime history state
rm -f "$CHECKIN_ROTATED_FILE"

if [ -n "${GH_PAT:-}" ]; then
  REPO_URL="https://x-access-token:${GH_PAT}@github.com/${REPO}.git"
else
  REPO_URL="https://github.com/${REPO}.git"
fi

# 追加型日志用 union 合并，避免和手机/云端记录冲突
git config merge.union.driver "git merge-file --union %A %O %B"

# 先同步远端的最新 state（失败也继续跑）
git pull --ff-only -q "$REPO_URL" main >/dev/null 2>&1 || true

# 解密手机凭证包，得到会轮换的 token
if [ -f state/device-credentials.enc ] && [ -n "${DEVICE_SYNC_KEY:-}" ]; then
  if ! CREDS_EXPORTS="$(node scripts/server/device-env.js state/device-credentials.enc "$DEVICE_SYNC_KEY")"; then
    echo "$(date -Is) 凭证包解密失败：检查 DEVICE_SYNC_KEY" >&2
    exit 2
  fi
  eval "$CREDS_EXPORTS"
fi

PY_CODE=0
xvfb-run -a .venv/bin/python -m src.main --profile "$PROFILE" || PY_CODE=$?

# 星流公益（Node + Turnstile），有账号密码才跑
if [ -n "${CHECKIN_USERNAME:-}" ] && [ -n "${CHECKIN_PASSWORD:-}" ]; then
  xvfb-run -a node scripts/musec-checkin.js || true
else
  echo "$(date -Is) musec skipped: CHECKIN_USERNAME/CHECKIN_PASSWORD missing" >> history/musec.log
fi

# 重新导出凭证包（合并本次轮换出的新 token）
node scripts/write_device_credentials.js || true

# 回写 history/state，手机 App 才能看到
git add history state
if ! git diff --cached --quiet; then
  SUMMARY="$(cat history/last-summary.txt 2>/dev/null || true)"
  git -c user.name="auto-checkin-server" -c user.email="server@local" \
    commit -q -m "server checkin $(date -u +'%Y-%m-%dT%H:%MZ') ${SUMMARY}"
  for attempt in 1 2 3; do
    if GIT_MERGE_AUTOEDIT=no git pull --no-rebase -q "$REPO_URL" main >/dev/null 2>&1 \
      && git push -q "$REPO_URL" HEAD:main; then
      break
    fi
    git merge --abort 2>/dev/null || true
    sleep $((attempt * 3))
  done
fi

exit "$PY_CODE"
