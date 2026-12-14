"""模型調用函數：透過 OpenAI 相容 API 呼叫遠端 LLM。

模型設定統一於 repo 根 llm_config.py（BASE_URL / MODEL / API_KEY）；
搬移端點時只改那個檔。ChatAgent/.env 或環境變數的 VLLM_BASE_URL / VLLM_MODEL /
VLLM_API_KEY 仍可暫時覆寫（本檔先載入 .env 再讀 llm_config）。
"""

import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI
from openai.types.chat import ChatCompletionMessageParam

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

# 先載入 ChatAgent/.env(讓 VLLM_* 暫時覆寫生效), 再取統一設定
load_dotenv(Path(__file__).resolve().parent / ".env")

import llm_config  # noqa: E402

BASE_URL = os.environ.get("VLLM_BASE_URL") or llm_config.BASE_URL
MODEL = os.environ.get("VLLM_MODEL") or llm_config.MODEL
API_KEY = llm_config.API_KEY


def get_client() -> OpenAI:
    return OpenAI(base_url=BASE_URL, api_key=API_KEY)


def chat(prompt: str, system: str | None = None, temperature: float | None = None) -> str:
    """送出單一則訊息，回傳模型的文字回覆。"""
    client = get_client()
    messages: list[ChatCompletionMessageParam] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})

    kwargs = {}
    if temperature is not None:
        kwargs["temperature"] = temperature
    resp = client.chat.completions.create(
        model=MODEL,
        messages=messages,
        **kwargs,
    )
    content = resp.choices[0].message.content
    return content if content else ''


def chat_multi(messages: list[ChatCompletionMessageParam]) -> str:
    """送出多輪訊息列表（OpenAI messages 格式），回傳模型回覆。"""
    client = get_client()
    resp = client.chat.completions.create(model=MODEL, messages=messages)
    content = resp.choices[0].message.content
    return content if content else ''


if __name__ == "__main__":
    print(f"BASE_URL={BASE_URL} MODEL={MODEL}")
    reply = chat("用一句話介紹你自己。", system="你是一個友善的助理。")
    print(reply)
