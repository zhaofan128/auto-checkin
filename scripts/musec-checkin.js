#!/usr/bin/env node
/**
 * 星流（原暮色公益迁移站）公益钱包每日签到。
 *
 * 登录和签到都需要 Cloudflare Turnstile，因此整个流程在真实浏览器中执行：
 * 1. 登录页完成 Turnstile，调用 /api/user/login 获取 JWT
 * 2. 查询 /api/welfare/checkin/status
 * 3. 未签到则重新获取 Turnstile，调用 /api/welfare/checkin?turnstile=...
 *
 * 使用 Node Playwright（Python 版 Turnstile 在数据中心 IP 下无法自动通过）。
 */

const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const BASE = (process.env.MUSEC_BASE_URL || 'https://ai.musecz.xyz').replace(/\/+$/, '');
const USERNAME = (process.env.CHECKIN_USERNAME || '').trim();
const PASSWORD = process.env.CHECKIN_PASSWORD || '';
const MAX_ATTEMPTS = Math.max(1, Number(process.env.KK_MAX_ATTEMPTS) || 3);
const TIMEOUT_MS = Math.max(30000, Number(process.env.KK_TOKEN_TIMEOUT_MS) || 90000);
const QUOTA_PER_USD = 500000;

const log = (...args) => console.log(new Date().toISOString(), '[musec]', ...args);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function usd(amount) {
  if (typeof amount !== 'number') return null;
  return `$${(amount / QUOTA_PER_USD).toFixed(2)}`;
}

async function launchBrowser() {
  const options = {
    headless: process.env.KK_HEADLESS !== '0',
    args: ['--no-sandbox', '--disable-dev-shm-usage', '--disable-blink-features=AutomationControlled'],
  };
  if (process.env.PLAYWRIGHT_CHROME_PATH) options.executablePath = process.env.PLAYWRIGHT_CHROME_PATH;
  const proxy = process.env.KK_PROXY || process.env.HTTPS_PROXY || process.env.HTTP_PROXY;
  if (proxy) options.proxy = { server: proxy };
  const channel = process.env.KK_CHANNEL;
  if (channel) {
    try {
      return await chromium.launch({ ...options, channel });
    } catch (err) {
      log(`启动 ${channel} 失败，回退到内置 Chromium: ${String(err.message).split('\n')[0]}`);
    }
  }
  return chromium.launch(options);
}

async function waitToken(page) {
  const deadline = Date.now() + TIMEOUT_MS;
  let lastClick = 0;
  let clicks = 0;
  while (Date.now() < deadline) {
    const token = await page.evaluate(() => {
      const input = document.querySelector('input[name="cf-turnstile-response"]');
      if (input && input.value) return input.value;
      try {
        return (window.turnstile && window.turnstile.getResponse && window.turnstile.getResponse()) || '';
      } catch {
        return '';
      }
    });
    if (token) return token;
    if (clicks < 3 && Date.now() - lastClick > 15000) {
      const frame = page.frames().find((f) => f.url().includes('challenges.cloudflare.com'));
      if (frame) {
        const element = await frame.frameElement().catch(() => null);
        const box = element && (await element.boundingBox().catch(() => null));
        if (box && box.width > 50 && box.height > 20) {
          await page.mouse.click(box.x + 24, box.y + box.height / 2).catch(() => {});
          clicks += 1;
          lastClick = Date.now();
          log('检测到人机验证，已尝试点击');
        }
      }
    }
    await page.waitForTimeout(2000);
  }
  return '';
}

async function attempt(runAttempt) {
  const browser = await launchBrowser();
  try {
    const context = await browser.newContext({
      locale: 'zh-CN',
      timezoneId: 'Asia/Shanghai',
      viewport: { width: 1366, height: 800 },
    });
    const page = await context.newPage();
    await page.goto(BASE + '/login', { waitUntil: 'domcontentloaded', timeout: 60000 });
    const loginToken = await waitToken(page);
    if (!loginToken) {
      await page.screenshot({ path: `/tmp/turnstile-timeout-musec-node-${runAttempt}.png` }).catch(() => {});
      throw new Error('登录 Turnstile 验证超时');
    }

    const login = await page.evaluate(async ({ url, username, password }) => {
      try {
        const r = await fetch(url, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ username, password }),
        });
        return { status: r.status, text: await r.text() };
      } catch (err) {
        return { error: String(err) };
      }
    }, {
      url: BASE + '/api/user/login?turnstile=' + encodeURIComponent(loginToken),
      username: USERNAME,
      password: PASSWORD,
    });
    if (login.error) throw new Error('登录请求失败: ' + login.error);
    const loginPayload = JSON.parse(login.text);
    if (!loginPayload.success) {
      throw new Error('登录失败: ' + (loginPayload.message || '用户名或密码错误'));
    }
    const jwt = loginPayload.data && loginPayload.data.access_token;
    if (!jwt) throw new Error('登录成功但未返回访问令牌');

    const status = await page.evaluate(async ({ url, auth }) => {
      const r = await fetch(url, { headers: { Authorization: 'Bearer ' + auth } });
      return { status: r.status, text: await r.text() };
    }, { url: BASE + '/api/welfare/checkin/status', auth: jwt });
    const statusPayload = JSON.parse(status.text);
    if (!statusPayload.success || !statusPayload.data) {
      throw new Error('签到状态查询失败: ' + (statusPayload.message || '未知错误'));
    }

    const data = statusPayload.data;
    const streak = data.day_streak;
    if (!data.enabled) {
      return { status: 'skipped', message: '公益钱包签到未启用' };
    }
    if (data.checked_in_today) {
      const parts = [`今日已签到（连续 ${streak} 天）`];
      if (usd(data.today_amount)) parts.push(`今日 ${usd(data.today_amount)}`);
      if (usd(data.next_amount)) parts.push(`明日 ${usd(data.next_amount)}`);
      return { status: 'already_checked', message: parts.join('，'), data };
    }

    // 签到需要第二个 Turnstile token，用干净的上下文获取
    const freshContext = await browser.newContext({
      locale: 'zh-CN',
      timezoneId: 'Asia/Shanghai',
      viewport: { width: 1366, height: 800 },
    });
    const freshPage = await freshContext.newPage();
    await freshPage.goto(BASE + '/login', { waitUntil: 'domcontentloaded', timeout: 60000 });
    const checkinToken = await waitToken(freshPage);
    if (!checkinToken) {
      await freshPage.screenshot({ path: `/tmp/turnstile-timeout-musec-node-${runAttempt}.png` }).catch(() => {});
      throw new Error('签到 Turnstile 验证超时');
    }

    const claim = await page.evaluate(async ({ url, auth }) => {
      try {
        const r = await fetch(url, { method: 'POST', headers: { Authorization: 'Bearer ' + auth } });
        return { status: r.status, text: await r.text() };
      } catch (err) {
        return { error: String(err) };
      }
    }, {
      url: BASE + '/api/welfare/checkin?turnstile=' + encodeURIComponent(checkinToken),
      auth: jwt,
    });
    if (claim.error) throw new Error('签到请求失败: ' + claim.error);
    const claimPayload = JSON.parse(claim.text);
    const message = String(claimPayload.message || '');

    if (claimPayload.success) {
      const d = claimPayload.data || {};
      const gained = [d.quota_awarded, d.amount, d.today_amount, data.today_amount]
        .find((v) => typeof v === 'number');
      const parts = ['签到成功'];
      if (usd(gained)) parts.push(`获得 ${usd(gained)}`);
      if (streak) parts.push(`连续 ${streak} 天`);
      return { status: 'success', message: parts.join('，'), data: d };
    }
    if (message.includes('已经签') || message.includes('已签到') || /already/i.test(message)) {
      return { status: 'already_checked', message: '今日已签到', data: claimPayload.data || {} };
    }
    throw new Error('签到失败: ' + (message || `HTTP ${claim.status}`));
  } finally {
    await browser.close().catch(() => {});
  }
}

function appendHistory(status, message) {
  try {
    const dir = process.env.CHECKIN_HISTORY_DIR || 'history';
    fs.mkdirSync(dir, { recursive: true });
    const line = `${new Date().toISOString()} | 星流公益 | ${status} | ${message}\n`;
    fs.appendFileSync(path.join(dir, 'musec.log'), line, 'utf8');
  } catch (err) {
    log('写入历史失败:', err.message);
  }
}

async function main() {
  if (!USERNAME || !PASSWORD) {
    throw new Error('缺少 CHECKIN_USERNAME / CHECKIN_PASSWORD');
  }

  let lastError = '';
  for (let i = 1; i <= MAX_ATTEMPTS; i += 1) {
    try {
      log(`第 ${i}/${MAX_ATTEMPTS} 次尝试`);
      const result = await attempt(i);
      log(result.message);
      appendHistory(result.status, result.message);
      return;
    } catch (err) {
      lastError = err.message;
      log(`失败: ${lastError}`);
      // 409 Conflict 通常是账号已有会话，重试只会继续冲突并拖慢整条运行
      if (/Conflict/i.test(lastError)) {
        log('登录冲突，不再重试');
        break;
      }
      if (i < MAX_ATTEMPTS) await sleep(10000 * i);
    }
  }

  appendHistory('failed', lastError);
  throw new Error(lastError || '签到失败');
}

main().catch((err) => {
  console.error(new Date().toISOString(), '[musec] 执行失败:', err.message);
  process.exit(1);
});
