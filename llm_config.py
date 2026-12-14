"""llm_config.py - 全 repo 模型呼叫統一設定(單一來源)。

模型端點搬移時, 只需改這裡(或設環境變數/根目錄 .env 覆寫), 各子專案自動跟隨:
  LineChatActions/src/py/*.py, LineChatAPI/uPenghu_mgr/libs/llm.py,
  ComfyAPI/*_to_prompt.py, Test/image_semantics.py, ChatAgent/llm_client.py

解析順序: 環境變數 > 根目錄 .env(可选, KEY=VALUE) > 本檔預設值。
環境變數名: LLM_BASE_URL / LLM_MODEL / STRATA_API_KEY
(Node -side 對應檔: llm_config.mjs, 兩邊數值需一致。)
"""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _load_root_env():
    """讀根目錄 .env(KEY=VALUE, 可選), 不覆蓋既有環境變數。純標準函式庫。"""
    try:
        with open(ROOT / ".env", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, val = line.split("=", 1)
                key = key.strip()
                if key and key not in os.environ:
                    os.environ[key] = val.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass


_load_root_env()

BASE_URL = os.environ.get("LLM_BASE_URL") or "http://192.168.1.103:8189/v1"
MODEL = os.environ.get("LLM_MODEL") or "qwen4-35b-a3b"
API_KEY = os.environ.get("STRATA_API_KEY") or os.environ.get("VLLM_API_KEY") or "EMPTY"


def get_client():
    """建立 OpenAI 相容 client(延遲 import, 未裝 openai 時不影響只讀設定的場景)。"""
    from openai import OpenAI
    return OpenAI(base_url=BASE_URL, api_key=API_KEY)


def chat(prompt: str, system: str | None = None, temperature: float | None = None) -> str:
    """共用模型呼叫: 送出單一則訊息, 回傳文字回覆。"""
    client = get_client()
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    kwargs = {}
    if temperature is not None:
        kwargs["temperature"] = temperature
    resp = client.chat.completions.create(model=MODEL, messages=messages, **kwargs)
    content = resp.choices[0].message.content
    return content if content else ""


if __name__ == "__main__":
    print(f"BASE_URL={BASE_URL} MODEL={MODEL} API_KEY={'set' if API_KEY else '(empty)'}")
