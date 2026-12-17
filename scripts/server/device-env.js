#!/usr/bin/env node
/**
 * 解密 state/device-credentials.enc，输出 shell export 语句，供 run.sh eval。
 * 用法: node scripts/server/device-env.js state/device-credentials.enc "$DEVICE_SYNC_KEY"
 */
const crypto = require("crypto");
const fs = require("fs");

const MAP = {
  workbuddy: "WB_RT",
  traework: "TRAE_CREDS",
  qoder_cn: "QODER_CN_TOKEN",
  qoder_global: "QODER_GLOBAL_TOKEN",
  minimax: "MM_CREDS",
  seekai: "SEEKAI_TOKEN",
  benst: "BENST_TOKEN",
  chatglm: "CHECKIN_CHATGLM_TOKEN",
  chatglm_refresh: "CHECKIN_CHATGLM_REFRESH_TOKEN",
  seekai_turnstile: "SEEKAI_TURNSTILE_TOKEN",
  custom_sites: "CHECKIN_CUSTOM_SITES",
  musec_username: "CHECKIN_USERNAME",
  musec_password: "CHECKIN_PASSWORD",
};

const [, , bundlePath, key] = process.argv;
if (!bundlePath || !key) {
  console.error("usage: device-env.js <bundle.json> <DEVICE_SYNC_KEY>");
  process.exit(2);
}

try {
  const bundle = JSON.parse(fs.readFileSync(bundlePath, "utf8"));
  const salt = Buffer.from(bundle.salt, "base64");
  const iv = Buffer.from(bundle.iv, "base64");
  const tag = Buffer.from(bundle.tag, "base64");
  const data = Buffer.from(bundle.data, "base64");
  const derived = crypto.pbkdf2Sync(key, salt, 150000, 32, "sha256");
  const decipher = crypto.createDecipheriv("aes-256-gcm", derived, iv);
  decipher.setAuthTag(tag);
  const plain = Buffer.concat([decipher.update(data), decipher.final()]).toString("utf8");
  const creds = JSON.parse(plain);
  const quote = (value) => "'" + String(value).replace(/'/g, "'\\''") + "'";
  const lines = [];
  for (const [name, envName] of Object.entries(MAP)) {
    const value = String(creds[name] || "").trim();
    if (value) lines.push(`export ${envName}=${quote(value)}`);
  }
  process.stdout.write(lines.join("\n") + (lines.length ? "\n" : ""));
} catch (err) {
  console.error("凭证包解密失败：检查 DEVICE_SYNC_KEY 是否与云端一致");
  process.exit(1);
}
