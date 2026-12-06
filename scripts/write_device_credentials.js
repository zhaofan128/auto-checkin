#!/usr/bin/env node
/**
 * Encrypt the platform credentials for the Android app.
 * The app decrypts with DEVICE_SYNC_KEY and runs the same Python adapters locally.
 */
const crypto = require("crypto");
const fs = require("fs");

const key = (process.env.DEVICE_SYNC_KEY || "").trim();
if (!key) {
  console.log("DEVICE_SYNC_KEY not set; skip device credential export");
  process.exit(0);
}

const fields = {
  workbuddy: process.env.WB_RT,
  traework: process.env.TRAE_CREDS,
  qoder_cn: process.env.QODER_CN_TOKEN,
  qoder_global: process.env.QODER_GLOBAL_TOKEN,
  minimax: process.env.MM_CREDS,
  seekai: process.env.SEEKAI_TOKEN,
  benst: process.env.BENST_TOKEN,
  chatglm: process.env.CHECKIN_CHATGLM_TOKEN,
};

const payload = {};
for (const [name, value] of Object.entries(fields)) {
  const clean = String(value || "").trim();
  if (clean) payload[name] = clean;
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
