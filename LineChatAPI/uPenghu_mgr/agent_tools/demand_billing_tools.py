"""demand_billing_tools.py -- 把需求單消費明細查詢包成 LangChain 工具 (tool).

  - get_demand_billing : 依 dmid 取得需求單消費明細 (見 api_clients/demand_billing_api.py)。
    金額 (分組小計/折價/總計/已付/尾款) 已由 api 層確定性算好, 模型只負責組文字。
"""
from __future__ import annotations

import json

from langchain_core.tools import tool

from ..api_clients import demand_billing_api


@tool
def get_demand_billing(dmid: str) -> str:
    """查詢某張需求單的消費明細 (住宿/接送/租車/行程分組、折價、總計、已付與尾款).

    Args:
        dmid: 需求單編號 (例 "52136")。

    Returns:
        JSON 字串: dmid, contact, tel, company, travel_start/end, state_name,
        groups (每組含 items: name/price_name/unit_price/qty/days/subtotal 與小計;
        租車列已乘 ExtendValue 天數),
        total (應收合計, 租車含天數), sys_total (mgr PayTotal 口徑, 租車不乘天數),
        discount_total, paid, balance (正=未付尾款, 負=超付), pay_flows 付款流水,
        rental_days_note / total_mismatch (提醒)。失敗時含 error 欄。
    """
    try:
        data = demand_billing_api.build_billing_summary(int(dmid))
    except (demand_billing_api.DemandBillingError, ValueError) as exc:
        return json.dumps({"error": str(exc)}, ensure_ascii=False)
    return json.dumps(data, ensure_ascii=False)


# 工具清單: 需求單消費明細
PRODUCTBK_TOOLS = [get_demand_billing]
