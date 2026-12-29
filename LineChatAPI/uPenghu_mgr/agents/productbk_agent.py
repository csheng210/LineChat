"""productbk_agent.py -- 需求單消費明細 agent (專業: 某張 demand 的完整消費明細).

輸入: dmid (需求單編號)。
輸出: 該需求單的純文字消費明細 (住宿/接送/租車/加購分組、折價、總計、已付、尾款)。

流程:
  1. 工具 get_demand_billing 向 svc125 Web API 取得 ProductBK 明細 + PayFlow 付款流水
     + Demand 基本資料, 金額在 api 層確定性算好 (見 api_clients/demand_billing_api.py)。
  2. LLM 只把結構化結果整理成繁體中文消費明細文字, 嚴禁自行計算或捏造金額。

另有 force_fallback 的確定性後備 (直接叫 api 層組文字), 不依賴模型 tool-calling。

CLI:
  python -m uPenghu_mgr.agents.productbk_agent --dmid 52136
  python -m uPenghu_mgr.agents.productbk_agent --dmid 52136 --fallback
"""
from __future__ import annotations

import json

from ..api_clients import demand_billing_api
from ..libs.llm import build_llm, last_text
from ..agent_tools import PRODUCTBK_TOOLS, get_demand_billing

SYSTEM_PROMPT = (
    "你是民宿會計助理。使用者會給你一張需求單編號 (dmid)。\n"
    "你必須:\n"
    "1) 透過 get_demand_billing 工具取得該需求單的消費明細資料, 嚴禁憑空捏造任何金額。\n"
    "2) 把工具回傳的 JSON 整理成繁體中文純文字消費明細, 依序呈現:\n"
    "   需求單編號與民宿、旅客與電話、入住期間/人數/狀態、"
    "各分組明細 (每項: 名稱、數量 x 單價 = 小計; 僅租車且 days > 1 時才顯示天數) 與組小計、"
    "優惠折價、總計、已付與未付尾款 (或超付/已結清)、付款紀錄。\n"
    "3) 所有數字 (小計/總計/折價/已付/尾款) 必須與工具回傳完全一致, 只能轉述不能重算。\n"
    "4) 若 JSON 有 rental_days_note (租車天數與 mgr PayTotal 口徑的差額說明)、"
    "total_mismatch 或 error 欄, 如實轉告。\n"
    "輸出保持 LINE 訊息友善的簡潔純文字, 不要 Markdown 表格。"
)


def build_agent():
    """LangChain 1.x: create_agent 回傳已編譯的 LangGraph 代理圖 (綁消費明細工具)."""
    from langchain.agents import create_agent

    return create_agent(build_llm(), PRODUCTBK_TOOLS, system_prompt=SYSTEM_PROMPT)


def _deterministic_report(dmid: int) -> str:
    """不依賴模型的後備: 直接叫 api 層組裝並格式化消費明細."""
    data = demand_billing_api.build_billing_summary(dmid)
    return demand_billing_api.format_report(data)


def run(dmid: int | str, *, force_fallback: bool = False) -> str:
    """輸出某張需求單的消費明細文字.

    force_fallback=True 時跳過 LLM, 直接用 api 層的確定性報告。
    """
    dmid = int(dmid)
    if force_fallback:
        try:
            return _deterministic_report(dmid)
        except demand_billing_api.DemandBillingError as exc:
            return f"查詢失敗: {exc}"
    try:
        result = build_agent().invoke({"messages": [("user", f"請輸出需求單 {dmid} 的消費明細")]})
        out = last_text(result)
        if out:
            return out
    except Exception as exc:  # noqa: BLE001 - 回退到確定性報告而非整個失敗
        return f"[消費明細 agent LLM 路徑失敗, 改用備援報告] {exc}\n\n" + _safe_fallback(dmid)
    return _safe_fallback(dmid)


def _safe_fallback(dmid: int) -> str:
    try:
        return _deterministic_report(dmid)
    except demand_billing_api.DemandBillingError as exc:
        return f"查詢失敗: {exc}"


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="需求單消費明細 agent")
    ap.add_argument("--dmid", type=int, required=True, help="需求單 DMID")
    ap.add_argument("--fallback", action="store_true", help="跳過 LLM, 用確定性報告")
    args = ap.parse_args()
    print(run(args.dmid, force_fallback=args.fallback))
