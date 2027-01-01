"""upenghu_lib.py -- uPenghu 訂單/公司查詢的端點實作邏輯.

這裡放與 /api/orders、/api/companies 端點相關的「實作邏輯」;
main.py 只負責把它們接成 HTTP 端點 (委派到本模組的函式)。

依賴方向: 本模組 -> uPenghu_mgr.agents / uPenghu_mgr.api_clients (探用延遲 import,
避免在 web 層載入時就拉進整套 langchain)。
"""
from __future__ import annotations

from fastapi import HTTPException


def orders_report(prompt: str, fallback: bool = False) -> str:
    """以一段提示詞查詢該期間訂單狀況; fallback=True 走確定性報告。"""
    from uPenghu_mgr.agents import order_agent

    return order_agent.run(prompt, force_fallback=fallback)


def orders_raw(cpid: str, dtfrom: str, dtto: str) -> dict:
    """直接取得訂單彙總 JSON (跳過 LLM)。"""
    from uPenghu_mgr.api_clients import order_api

    try:
        return order_api.fetch_order_status(cpid, dtfrom, dtto)
    except order_api.OrderApiError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def companies_report(prompt: str, fallback: bool = False) -> str:
    """以一段提示詞查詢公司清單; fallback=True 走確定性報告。"""
    from uPenghu_mgr.agents import company_agent

    return company_agent.run(prompt, force_fallback=fallback)


def companies_raw(query: str = "", cp_type: str = "", online_only: bool = False) -> dict:
    """直接取得公司清單彙總 JSON (跳過 LLM)。"""
    from uPenghu_mgr.api_clients import company_api

    try:
        return company_api.query_companies(query, cp_type, online_only)
    except company_api.CompanyApiError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def room_report(prompt: str, fallback: bool = False) -> str:
    """以一段提示詞查詢房間空房狀況; fallback=True 走確定性報告。"""
    from uPenghu_mgr.agents import room_agent

    return room_agent.run(prompt, force_fallback=fallback)


def room_booking_report(prompt: str, chat_text: str = "", fallback: bool = False,
                        line_user_id: str = "") -> str:
    """線上訂房 State Machine agent; chat_text 為整段聊天紀錄(可選),
    fallback=True 跳過 LLM 抽取(規則式)。"""
    from uPenghu_mgr.agents import room_booking_agent

    return room_booking_agent.run(prompt, chat_text=chat_text, force_fallback=fallback,
                                  line_user_id=line_user_id)


def room_booking_detail(prompt: str, chat_text: str = "", fallback: bool = False,
                        line_user_id: str = "") -> dict:
    """線上訂房 agent 明細: {"state": missing|confirm|book, "report", "order"}。"""
    from uPenghu_mgr.agents import room_booking_agent

    return room_booking_agent.run_detail(prompt, chat_text=chat_text,
                                         force_fallback=fallback,
                                         line_user_id=line_user_id)



def room_query_info_report(prompt: str, chat_text: str = "", question: str = "",
                           fallback: bool = False) -> str:
    """空房查詢與房間資訊 State Machine agent; chat_text 為整段聊天紀錄(可選),
    question 為客人最新提問(抽取錨點), fallback=True 跳過 LLM 抽取(規則式)。"""
    from uPenghu_mgr.agents import room_query_info_agent

    return room_query_info_agent.run(prompt, chat_text=chat_text, question=question,
                                     force_fallback=fallback)


def room_query_info_detail(prompt: str, chat_text: str = "", question: str = "",
                           fallback: bool = False) -> dict:
    """空房/房間資訊 agent 明細: {"state": vacancy|rooms|ask_hotel, "report",
    "rooms", "gallery_url", "ask_kind", "note", ...}。"""
    from uPenghu_mgr.agents import room_query_info_agent

    return room_query_info_agent.run_detail(prompt, chat_text=chat_text,
                                            question=question,
                                            force_fallback=fallback)


def travel_consult_detail(prompt: str, chat_text: str = "", question: str = "",
                          dmid: int = 0, fallback: bool = False,
                          line_user_id: str = "") -> dict:
    """旅遊顧問 agent 明細: {"state": 1~4, "category", "mode", "reply", "resolve",
    "plan_card", "notice_card"}。

    question 為分類錨點(空時用 prompt); chat_text 為整段聊天紀錄;
    dmid>0 時計畫書/通知訊息以該需求單商品為脈絡;
    line_user_id: dmid 未給時反查需求單(排除取消單, 取未來最近); fallback 跳過 LLM。
    """
    from uPenghu_mgr.agents import travel_agent

    return travel_agent.run_detail(str(question or "").strip() or str(prompt or ""),
                                   chat_text=chat_text, dmid=dmid,
                                   line_user_id=str(line_user_id or "").strip(),
                                   force_fallback=fallback)


def demand_bill_ask_detail(question: str = "", line_user_id: str = "",
                           chat_text: str = "") -> dict:
    """第 8 類訂單/消費明細 agent: {"state": bill|manual|notfound|error,
    "reply", "route", "dmid"}。"""
    from uPenghu_mgr.agents import demand_bill_agent

    return demand_bill_agent.run_detail(line_user_id=str(line_user_id or "").strip(),
                                        question=str(question or "").strip(),
                                        chat_text=str(chat_text or ""))
