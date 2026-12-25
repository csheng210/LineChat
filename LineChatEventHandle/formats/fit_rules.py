"""formats/fit_rules.py - 各 format 的適用定位與判準(給 format_agent 提示詞用)。

format_agent(格式適配檢查)在算繪前詢問模型「建議回覆內容是否適用候選 format」;
本表提供每個 format 的定位描述。無判準的 format(如通用卡片)視為百搭, 不檢查。
"""
from __future__ import annotations

FIT_RULES = {
    "flex_position_card.py": (
        "只適合主體內容為民宿位置/地址/如何前往/导航指標, 或民宿介紹(民宿特色/環境/周邊/外觀)的回覆; "
        "附帶簡短的位置相關補充(所在區域、與地標的大致步行/車程距離)仍屬適用; "
        "僅當主體或大量內容為其他主題(接送服務安排、停車收費細節、"
        "交通方式與時刻等)才不適用"
    ),
    "flex_room_card.py": (
        "只適合主體內容為房型/空房狀況/日期價格矩陣的回覆; "
        "若回覆主體是規定說明、訂房流程、行程推薦或其他非房況資訊, 就不適用"
    ),
}

GENERAL_FORMAT = "flex_general_card.py"


def rule_for(fmt) -> str:
    """format 檔名 -> 適用判準(無判準回空字串)。"""
    return FIT_RULES.get(str(fmt or "").strip(), "")
