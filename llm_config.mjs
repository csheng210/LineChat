// llm_config.mjs - 全 repo 模型呼叫統一設定(Node 端; 與 llm_config.py 同值, 兩邊需一致)。
// 模型端點搬移時, 只需改這裡(或設環境變數/根目錄 .env 覆寫)。
// 解析順序: 環境變數 > 根目錄 .env(可選) > 本檔預設值。
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)));

function rootEnv() {
  const data = {};
  try {
    const txt = fs.readFileSync(path.join(ROOT, ".env"), "utf8");
    for (const raw of txt.split(/\r?\n/)) {
      const line = raw.trim();
      if (!line || line.startsWith("#") || !line.includes("=")) continue;
      const i = line.indexOf("=");
      data[line.slice(0, i).trim()] = line.slice(i + 1).trim().replace(/^["']|["']$/g, "");
    }
  } catch { /* .env 可能不存在 */ }
  return data;
}

const ENV = rootEnv();
const pick = (name, fallback) => process.env[name] || ENV[name] || fallback;

export const BASE_URL = pick("LLM_BASE_URL", "http://192.168.1.103:8189/v1");
export const MODEL = pick("LLM_MODEL", "qwen4-35b-a3b");
export const API_KEY =
  process.env.STRATA_API_KEY || ENV.STRATA_API_KEY ||
  process.env.VLLM_API_KEY || ENV.VLLM_API_KEY || "EMPTY";
