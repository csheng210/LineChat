"""formats/format_fit_agent.py - 格式適配檢查(format_agent)。

算繪前詢問模型「建議回覆的內容是否適用候選 format 的定位」
(判準来自 formats/fit_rules.py):
  - fit=True  -> 沿用候選 format
  - fit=False -> 呼叫端降級 flex_general_card.py
  - 載入/呼叫失敗或無法解析 -> None; 呼叫端依失敗策略 B 降級通用卡片。
Reuse chat_vllm_suggest 的 call_vllm_json(與第一回/第二回同一 vLLM endpoint)。
"""
from __future__ import annotations

import json
import re
import sys

import config
from formats import fit_rules

# 模型輸出解析: 允許 ```json 圍欄或前后文字, 取第一個含 fit 的 JSON 物件。
_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)
_BRACE_RE = re.compile(r"\{[^{}]*\}", re.S)

MAX_TOKENS = 300


def _load():
    """延遲 import chat_vllm_suggest(跨目錄); 失敗回 None(呼叫端降級)。"""
    try:
        d = str(config.ACTIONS_PY_DIR)
        if d not in sys.path:
            sys.path.insert(0, d)
        import chat_vllm_suggest as mod  # noqa: E402
        return mod
    except Exception as e:
        print(f"[format-fit] import chat_vllm_suggest 失敗: {e}")
        return None


def _parse(raw):
    """從模型輸出取 (fit, reason); 無 fit 布林值回 None。"""
    text = str(raw or "").strip()
    if not text:
        return None
    for pattern in (_FENCE_RE, _BRACE_RE):
        m = pattern.search(text)
        if not m:
            continue
        chunk = m.group(1) if m.re is _FENCE_RE and m.lastindex else m.group(0)
        try:
            data = json.loads(chunk)
        except Exception:
            continue
        if isinstance(data, dict) and isinstance(data.get("fit"), bool):
            return bool(data["fit"]), str(data.get("reason") or "").strip()
    return None


def build_prompt(fmt, *, question, reply, rule):
    """format_agent 提示詞(只要求一行 JSON)。"""
    return (
        "你是 LINE 民宿客服卡片的格式審查員。\n\n"
        f"候選格式: {fmt}\n"
        f"此格式的適用定位/判準: {rule}\n\n"
        f"客人的問題:\n{str(question or '').strip() or '(無)'}\n\n"
        f"即將回覆給客人的建議回覆:\n{str(reply or '').strip() or '(無)'}\n\n"
        "請判斷上方「建議回覆」的主體內容是否適用候選格式的定位。\n"
        "只輸出一行 JSON, 不要其他文字: {\"fit\": true 或 false, \"reason\": \"20字以内\"}\n"
        "例: {\"fit\": false, \"reason\": \"主體是接送服務而非位置\"}"
    )


def format_fits(fmt, *, question="", reply="", timeout_s=None):
    """格式適配檢查。回傳 (fit, reason):

    fit=True/False 模型判斷結果; None=檢查失敗(呼叫端降級通用卡片)。
    無判準的 format(通用卡片等)直接回 (True, "無判準") 不呼叫模型。
    """
    fmt = str(fmt or "").strip()
    rule = fit_rules.rule_for(fmt)
    if not rule:
        return True, "無判準, 視為適用"
    mod = _load()
    if mod is None:
        return None, "chat_vllm_suggest 載入失敗"
    prompt = build_prompt(fmt, question=question, reply=reply, rule=rule)
    try:
        outcome = mod.call_vllm_json(
            [{"role": "user", "content": prompt}],
            base_url=mod.DEFAULT_BASE_URL, model=mod.DEFAULT_MODEL,
            timeout=timeout_s or config.FORMAT_FIT_AGENT_TIMEOUT_S,
            max_tokens=MAX_TOKENS, temperature=0.0, parse=_parse)
    except Exception as e:
        print(f"[format-fit] call_vllm_json 例外: {e}")
        return None, f"呼叫例外: {e}"
    parsed = (outcome or {}).get("result")
    if parsed is None:
        return None, "輸出無法解析"
    return parsed
