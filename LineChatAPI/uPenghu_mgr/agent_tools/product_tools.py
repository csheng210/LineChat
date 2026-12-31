"""product_tools.py -- 旅遊商品型錄/價格/需求單商品查詢工具 (給 agent 用).

把 api_clients/product_api.py 包成 LangChain 工具, 雙形式:
  - 純函式 *_impl(): 回傳 dict, 供 agent 節點直接呼叫 (確定性路徑, travel_agent 用)。
  - @tool 包裝: 回傳 JSON 字串, 供 create_agent tool-calling 用。
  - PRODUCT_TOOLS: 工具清單 (agent_tools/__init__.py 併入 ALL_TOOLS)。

工具:
  get_product_catalog  全型錄分組 (住宿/接送/交通/行程/其他; 住宿限三家民宿)
  get_product_price    單品價格表 (淡季/小旺季/大旺季 x 平日/假日)
  get_web_catalog      官網型錄頁 (每人起價/淡旺季/進退房/說明; fail-soft)
  get_demand_products  需求單商品分組 (ProductBK + 型錄 + 價格 + 官網型錄)
"""
from __future__ import annotations

import json

from langchain_core.tools import tool

from ..api_clients import product_api


# ---------- 純函式 (節點直接呼叫; 回傳 dict) ----------

def get_product_catalog_impl(cpid: int | None = None, pdtypeid: int | None = None) -> dict:
    """全型錄 -> {count, groups: {住宿/接送/交通/行程/其他: [rows]}}."""
    rows = product_api.fetch_all_products(cpid=cpid, pdtypeid=pdtypeid)
    return {"count": len(rows), "groups": product_api.group_products(rows)}


def get_product_price_impl(pdid: int, cpid: int | None = None, year: int | None = None) -> dict:
    """單品價格表 -> {pdid, count, prices: [rows]}."""
    rows = product_api.fetch_price_table(pdid, cpid=cpid, year=year)
    return {"pdid": int(pdid), "count": len(rows), "prices": rows}


def get_web_catalog_impl(pdid: int) -> dict:
    """官網型錄頁 (fail-soft: 500/空頁 -> {ok:False, error})."""
    return product_api.fetch_web_catalog(pdid)


def get_demand_products_impl(dmid: int, with_prices: bool = True,
                             with_catalog: bool = True) -> dict:
    """需求單商品分組 (ProductBK + 型錄 + 價格 + 官網型錄)."""
    return product_api.fetch_demand_products(dmid, with_catalog=with_catalog,
                                             with_prices=with_prices)


def _err(exc) -> str:
    return json.dumps({"error": str(exc)}, ensure_ascii=False)


def _opt_int(v) -> int | None:
    s = str(v or "").strip()
    return int(s) if s else None


# ---------- @tool 包裝 (給 create_agent; 回傳 JSON 字串) ----------

@tool
def get_product_catalog(cpid: str = "", pdtypeid: str = "") -> str:
    """取得旅遊商品型錄, 依 住宿/接送/交通/行程/其他 分組 (住宿只列三家民宿).

    Args:
        cpid: 可選, 品牌編號過濾 (1=藍海風晴 2=藍海天晴 105=飛樂米).
        pdtypeid: 可選, 類別過濾 (1住宿 2接送 3交通租車 4行程).

    Returns:
        JSON: {count, groups: {分組: [{CPID, CPName, PDID, PDName, PDDesc, ...}]}}.
    """
    try:
        return json.dumps(get_product_catalog_impl(_opt_int(cpid), _opt_int(pdtypeid)),
                          ensure_ascii=False)
    except (product_api.ProductError, ValueError) as exc:
        return _err(exc)


@tool
def get_product_price(pdid: str, cpid: str = "", year: str = "") -> str:
    """取得單品的價格型錄 (淡季/小旺季/大旺季 x 平日/假日).

    Args:
        pdid: 商品編號.
        cpid: 可選, 品牌編號.
        year: 可選, 年度.

    Returns:
        JSON: {pdid, count, prices: [{PriceName, PriceNormalSpecial,
        PriceHolidaySpecial, DayRange, ...}]}.
    """
    try:
        return json.dumps(get_product_price_impl(int(pdid), _opt_int(cpid), _opt_int(year)),
                          ensure_ascii=False)
    except (product_api.ProductError, ValueError, TypeError) as exc:
        return _err(exc)


@tool
def get_web_catalog(pdid: str) -> str:
    """取得官網商品型錄頁內容 (每人起價/淡旺季價/進退房/商品說明).

    Args:
        pdid: 商品編號.

    Returns:
        JSON: {ok, pdid, price_from, seasons[], checkin, checkout, weekday_def,
        desc} 或失敗時 {ok:False, error} (優惠類常見 500).
    """
    try:
        return json.dumps(get_web_catalog_impl(int(pdid)), ensure_ascii=False)
    except (product_api.ProductError, ValueError, TypeError) as exc:
        return _err(exc)


@tool
def get_demand_products(dmid: str, with_prices: str = "yes", with_catalog: str = "yes") -> str:
    """取得某張需求單的住宿/接送/交通/行程商品 (ProductBK + 型錄 + 價格 + 官網型錄).

    Args:
        dmid: 需求單編號.
        with_prices: 是否補價格表 (yes/no).
        with_catalog: 是否補官網型錄 (yes/no).

    Returns:
        JSON: {dmid, count, groups: {分組: [{pdid, pdname, category, cpname,
        price, price_name, confirm_count, prices[], web_catalog, ...}]}}.
    """
    try:
        yes = lambda v: str(v).strip().lower() in ("1", "yes", "y", "true")
        return json.dumps(get_demand_products_impl(int(dmid), with_prices=yes(with_prices),
                                                   with_catalog=yes(with_catalog)),
                          ensure_ascii=False)
    except (product_api.ProductError, ValueError, TypeError) as exc:
        return _err(exc)


# 工具清單: 旅遊商品型錄/價格/需求單商品
PRODUCT_TOOLS = [get_product_catalog, get_product_price, get_web_catalog,
                 get_demand_products]