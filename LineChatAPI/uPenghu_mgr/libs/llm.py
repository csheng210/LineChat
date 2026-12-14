"""llm.py -- 共用的 vLLM (OpenAI 相容) 模型建構與訊息解析助手.

order_agent / company_agent 共用這裡, 避免各自重複實作。模型沿用專案既有 vLLM
端點 (OpenAI 相容), 可用環境變數覆寫:
  模型端點/模型/金鑰統一於 repo 根 llm_config.py (BASE_URL/MODEL/API_KEY);
  環境變數 VLLM_BASE_URL / VLLM_MODEL / VLLM_API_KEY 可暫時覆寫。
  VLLM_TIMEOUT   預設 120 (秒)
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from langchain_openai import ChatOpenAI

# 模型設定統一於 repo 根 llm_config.py(搬移端點只改該檔; 環境變數 VLLM_* 可暫時覆寫)
_ROOT = str(Path(__file__).resolve().parents[3])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
import llm_config  # noqa: E402

DEFAULT_BASE_URL = os.environ.get("VLLM_BASE_URL") or llm_config.BASE_URL
DEFAULT_MODEL = os.environ.get("VLLM_MODEL") or llm_config.MODEL
DEFAULT_API_KEY = llm_config.API_KEY


def build_llm():
    """建立連往 vLLM 的 ChatOpenAI."""
    from pydantic import SecretStr

    return ChatOpenAI(
        base_url=DEFAULT_BASE_URL,
        api_key=SecretStr(DEFAULT_API_KEY),
        model=DEFAULT_MODEL,
        temperature=0.1,
        timeout=float(os.environ.get("VLLM_TIMEOUT", "120")),
    )


def last_text(result) -> str:
    """從 LangChain agent 回傳的 messages 取出最後一則 AI 文字 (字串或多塊)."""
    msgs = result.get("messages") if isinstance(result, dict) else None
    if not msgs:
        return ""
    content = getattr(msgs[-1], "content", "")
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(block.get("text", ""))
            elif isinstance(block, str):
                parts.append(block)
        content = "".join(parts)
    return str(content or "").strip()
