#!/usr/bin/env node
/**
 * Encrypt the platform credentials for the Android app.
 * The app decrypts with DEVICE_SYNC_KEY and runs the same Python adapters locally.
 * Rotated values written during this run are merged over the job's original env.
 */
const crypto = require("crypto");
const fs = require("fs");

const key = (process.env.DEVICE_SYNC_KEY || "").trim();
if (!key) {
  console.log("DEVICE_SYNC_KEY not set; skip device credential export");
  process.exit(0);
}

const secretNames = {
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

let rotated = {};
const rotatedPath = (process.env.CHECKIN_ROTATED_FILE || "").trim();
if (rotatedPath && fs.existsSync(rotatedPath)) {
  try {
    rotated = JSON.parse(fs.readFileSync(rotatedPath, "utf8"));
  } catch (err) {
    rotated = {};
  }
}

const payload = {};
for (const [name, secret] of Object.entries(secretNames)) {
  const value = String(rotated[secret] || process.env[secret] || "").trim();
  if (value) payload[name] = value;
}

const salt = crypto.randomBytes(16);
const iv = crypto.randomBytes(12);
const derived = crypto.pbkdf2Sync(key, salt, 150000, 32, "sha256");
const cipher = crypto.createCipheriv("aes-256-gcm", derived, iv);
const data = Buffer.concat([cipher.update(Buffer.from(JSON.stringify(payload), "utf8")), cipher.final()]);
const tag = cipher.getAuthTag();

fs.mkdirSync("state", { recursive: true });
fs.writeFileSync(
  "state/device-credentials.enc",
  JSON.stringify({
    v: 1,
    salt: salt.toString("base64"),
    iv: iv.toString("base64"),
    tag: tag.toString("base64"),
    data: data.toString("base64"),
    updated_at: new Date().toISOString(),
  }),
);
console.log("device credentials exported:", Object.keys(payload).join(","));
