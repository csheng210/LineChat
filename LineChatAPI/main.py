"""LineChatAPI - FastAPI 服務: 只負責「建立 HTTP 端點(路由)」.

各端點的實作邏輯已抽到:
  - lib.chat_lib     -- /api/chats、/api/accounts、/api/media、/api/chats/{file}/append 等
  - lib.upenghu_lib  -- /api/orders、/api/companies、/api/room

註: 刻意不在此加 `from __future__ import annotations`, 以免本檔局部定義的
Pydantic 請求模型被轉成 ForwardRef 而讓 FastAPI 驗證出錯(422/500)。
"""
from fastapi import Body, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

# 啟動最早時刻載入 LineChatAPI/.env (若存在), 讓後續 libs 讀取環境變數生效
from uPenghu_mgr.libs.envfile import load_env_file
load_env_file()

from lib import chat_lib, debug_reply_mode, demand_link_lib, kafka_lib, schedule_lib, upenghu_lib

app = FastAPI(title="LineChatAPI")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---- 訂單 / 公司 (uPenghu) 的請求模型 ----
class OrderReportRequest(BaseModel):
    prompt: str = Field(..., description="含公司編號/開始日期/結束時間的提示詞")
    fallback: bool = Field(False, description="True 時跳過 LLM, 只用規則解析+工具查詢")


class BookingReportRequest(BaseModel):
    prompt: str = Field(..., description="訂房提示詞(客人待答問題/對話摘要)")
    chat_text: str = Field("", description="整段聊天紀錄(優先用來抽訂房欄位與確認性)")
    fallback: bool = Field(False, description="True 時跳過 LLM 抽取, 只用規則式備援")
    line_user_id: str = Field("", description="LINE userId (U...; 上游 line_user_map 解析; 建單寫入 Demand.LineUserId)")


class QueryInfoRequest(BaseModel):
    prompt: str = Field(..., description="空房/房間資訊查詢提示詞(客人待答問題/對話摘要)")
    chat_text: str = Field("", description="整段聊天紀錄(優先用來抽日期範圍/民宿/房型)")
    question: str = Field("", description="客人最新提問(抽取錨點: 重置舊日期/民宿、判定空房意圖)")
    fallback: bool = Field(False, description="True 時跳過 LLM 抽取, 只用規則式備援")


class TravelConsultRequest(BaseModel):
    prompt: str = Field(..., description="旅遊顧問提示詞(客人提問/對話摘要)")
    chat_text: str = Field("", description="整段聊天紀錄(可選, 對話背景)")
    question: str = Field("", description="客人最新提問(優先作分類錨點)")
    dmid: int = Field(0, description="可選: 需求單編號 (計畫書/通知訊息的脈絡)")
    line_user_id: str = Field("", description="LINE userId (dmid 未給時反查需求單: 計畫書/通知脈絡)")
    fallback: bool = Field(False, description="True 跳過 LLM, 全程確定性路徑")

class DemandBillAskRequest(BaseModel):
    prompt: str = Field(..., description="第 8 類訂單/消費明細提問(客人提問/對話摘要)")
    question: str = Field("", description="客人最新提問(路由錨點, 優先於 prompt)")
    chat_text: str = Field("", description="整段聊天紀錄(可選)")
    line_user_id: str = Field("", description="LINE userId (反查需求單取消費明細)")


class OrderRawRequest(BaseModel):
    cpid: str = Field("1,2,105", description="公司編號, 可逗號串接; 空則用預設")
    dtfrom: str = Field(..., description="開始日期 YYYY-MM-DD")
    dtto: str = Field(..., description="結束日期 YYYY-MM-DD")


class CompanyRawRequest(BaseModel):
    query: str = Field("", description="比對公司名稱或編號的子字串; 留空=全部")
    cp_type: str = Field("", description="公司類別關鍵字, 例 民宿/租車; 留空=不限")
    online_only: bool = Field(False, description="True 時僅線上(CPOnline==1)公司")


# ---- 健康 / 帳號 ----
@app.get("/api/health")
def health():
    return chat_lib.health()


@app.get("/api/accounts")
def list_accounts():
    return chat_lib.list_accounts()


# ---- 聊天紀錄 ----
@app.get("/api/chats")
def list_chats(
    account: str = Query("", description="依帳號精確過濾; 留空表全部"),
    q: str = Query("", description="搜尋關鍵字(比對對象/帳號/檔名)"),
    limit: int = Query(50, ge=1, le=500, description="每頁筆數"),
    offset: int = Query(0, ge=0, description="起始偏移"),
):
    return chat_lib.list_chats(account, q, limit, offset)


@app.get("/api/chats/checkin")
def chats_checkin(qDate: str = Query("", description="Check-in date YYYY-MM-DD (default: tomorrow)")):
    """Sidebar check-in filter: startin demands of the date -> matched chat files + unmatched."""
    from datetime import date as _d, timedelta
    qd = (qDate or "").strip()
    if not qd:
        qd = (_d.today() + timedelta(days=1)).isoformat()
    return demand_link_lib.checkin_for_date(qd)


@app.get("/api/chats/{file_name}")
def get_chat(file_name: str):
    return chat_lib.get_chat(file_name)


@app.post("/api/chats/{file_name}/append")
def append_message(file_name: str, payload: dict = Body(...)):
    return chat_lib.append_message(file_name, payload)


@app.get("/api/chats/{file_name}/demands")
def chat_demands(file_name: str):
    """C2: 聊天檔 -> line_user_map 解析 userId -> mgr 需求單清單。"""
    return demand_link_lib.demands_for_chat(file_name)


@app.get("/api/demands/{dmid}/billing")
def demand_billing(dmid: int):
    """C2+: 需求單消費明細 (確定性報告, 與 productbk_agent fallback 同口徑)。"""
    return demand_link_lib.demand_billing(dmid)


@app.get("/api/demands/{dmid}/billing-preview")
def demand_billing_preview(dmid: int):
    """組稿預覽 (不推): 明細訊息 + gate 狀態, 供前端編輯後再送。"""
    from uPenghu_mgr.agents import pretrip_notify_agent as pna
    try:
        return pna.compose_billing(dmid)
    except Exception as e:
        raise HTTPException(500, str(e))


@app.post("/api/demands/{dmid}/send-billing")
def demand_send_billing(dmid: int, payload: dict = Body(default={})):
    """Manual send: push billing report to the demand's LineUserId (gate + push).

    payload.text 有帶 -> 推該文字 (使用者編輯過); 空 -> 自動組稿。
    """
    from uPenghu_mgr.agents import pretrip_notify_agent as pna
    text = str((payload or {}).get("text") or "")
    method = str((payload or {}).get("method") or "")
    try:
        return pna.push_billing(dmid, text, method)
    except Exception as e:
        raise HTTPException(500, str(e))


@app.get("/api/demands/search")
def demands_search(q: str = Query("", description="關鍵字 (姓名/電話)")):
    """手動連結 (D): mgr listkeyword 關鍵字搜尋需求單。"""
    return demand_link_lib.search_demands_ui(q)


@app.get("/api/demands/{dmid}/preview")
def demand_preview(dmid: int, contact: str = Query("")):
    """手動連結 (D): 需求單基本資料 + 現有 LineUserId (覆蓋判斷)。"""
    return demand_link_lib.demand_preview(dmid, contact)


@app.post("/api/chats/{file_name}/link-demand")
def chat_link_demand(file_name: str, payload: dict = Body(...)):
    """手動連結 (D): 把聊天複合值寫進指定 dmid 的 LineUserId。"""
    dmid = int(payload.get("dmid") or 0)
    if not dmid:
        raise HTTPException(status_code=400, detail="需要 dmid")
    return demand_link_lib.link_demand_to_chat(file_name, dmid)


@app.post("/api/chats/link-status")
def chats_link_status(payload: dict = Body(...)):
    """Sidebar icons: batch link status per chat file (userId / demand count, 10-min cache)."""
    files = payload.get("files") or []
    if not isinstance(files, list):
        raise HTTPException(status_code=400, detail="files must be a list")
    files = [str(f).strip() for f in files if str(f or "").strip()][:200]
    if not files:
        return {"items": []}
    return demand_link_lib.link_status_for_chats(files)


@app.get("/api/media/{rel_path:path}")
def get_media(rel_path: str):
    """提供 chat_media/ 下的圖片本機副本(僅限 MEDIA_DIR 內的檔案)。"""
    p = chat_lib.resolve_media_path(rel_path)
    if p is None:
        raise HTTPException(status_code=404, detail="媒體檔案不存在")
    return FileResponse(p)


# ---- 訂單 / 公司 (uPenghu) ----
@app.post("/api/orders/report")
def orders_report(req: OrderReportRequest):
    return {"report": upenghu_lib.orders_report(req.prompt, req.fallback)}


@app.post("/api/orders/raw")
def orders_raw(req: OrderRawRequest):
    return upenghu_lib.orders_raw(req.cpid, req.dtfrom, req.dtto)


@app.post("/api/companies/report")
def companies_report(req: OrderReportRequest):
    return {"report": upenghu_lib.companies_report(req.prompt, req.fallback)}


@app.post("/api/companies/raw")
def companies_raw(req: CompanyRawRequest):
    return upenghu_lib.companies_raw(req.query, req.cp_type, req.online_only)


@app.post("/api/room/report")
def room_report(req: OrderReportRequest):
    return {"report": upenghu_lib.room_report(req.prompt, req.fallback)}


@app.post("/api/room/booking")
def room_booking(req: BookingReportRequest):
    d = upenghu_lib.room_booking_detail(req.prompt, req.chat_text, req.fallback,
                                        line_user_id=req.line_user_id)
    return {"report": d.get("report", ""), "state": d.get("state", ""),
            "order": d.get("order") or {}, "booking": d.get("booking") or {},
            "report2": d.get("report2", ""), "deposit": d.get("deposit") or {}}


@app.post("/api/room/query-info")
def room_query_info(req: QueryInfoRequest):
    d = upenghu_lib.room_query_info_detail(req.prompt, req.chat_text,
                                           req.question, req.fallback)
    return d


# ---- 旅遊顧問 (travel_agent: 計畫書/通知/型錄推薦/人工) ----
@app.post("/api/travel/consult")
def travel_consult(req: TravelConsultRequest):
    d = upenghu_lib.travel_consult_detail(req.prompt, req.chat_text, req.question,
                                          req.dmid, req.fallback,
                                          line_user_id=req.line_user_id)
    return {"report": d.get("reply", ""), "state": d.get("state", ""),
            "category": d.get("category", ""), "mode": d.get("mode", ""),
            "resolve": d.get("resolve", ""), "plan_card": d.get("plan_card"),
            "notice_card": d.get("notice_card")}


# ---- 第 8 類訂單/消費明細 agent ----
@app.post("/api/demand-bill/ask")
def demand_bill_ask(req: DemandBillAskRequest):
    d = upenghu_lib.demand_bill_ask_detail(req.question or req.prompt,
                                           req.line_user_id, req.chat_text)
    return {"report": d.get("reply", ""), "state": d.get("state", ""),
            "route": d.get("route", ""), "dmid": d.get("dmid", 0)}


# ---- Debug 開關: AI 自動回覆(LineChatEventHandle 執行期重載, 不用重啟) ----
class ReplyModeRequest(BaseModel):
    sendOnlySpecialUser: bool = Field(..., description="True=AI 只直回特殊使用者; False=AI 直回所有客人")


@app.get("/api/debug/reply-mode")
def debug_reply_mode_get():
    """回傳 AI 自動回覆開關目前狀態(開關檔不存在時以預設建立)。"""
    return debug_reply_mode.get_state()


@app.post("/api/debug/reply-mode")
def debug_reply_mode_set(req: ReplyModeRequest):
    """寫入 AI 自動回覆開關(EventHandle 主迴圈每輪重讀, 下一輪生效)。"""
    return debug_reply_mode.set_state(req.sendOnlySpecialUser)


# ---- 同步(經 Kafka): 觸發 events-line-sync / 讀取最後同步時間 ----

# ---- 工作排程 (Windows Task Scheduler: LineChat + EPC/mgr 同步四支任務) ----
class ScheduleToggleRequest(BaseModel):
    enabled: bool = Field(..., description="True=啟用排程; False=停用排程")


class ScheduleTimeRequest(BaseModel):
    value: str = Field(..., description="每日任務 HH:mm; EPCBookingWatcher 為間隔分鐘 (5~240)")


@app.get("/api/schedules")
def schedules_list():
    try:
        items = schedule_lib.list_schedules()
    except Exception as e:
        raise HTTPException(500, str(e))
    return {"schedules": items}


@app.post("/api/schedules/{name}/toggle")
def schedules_toggle(name: str, req: ScheduleToggleRequest):
    try:
        return schedule_lib.toggle_schedule(name, req.enabled)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(500, str(e))


@app.post("/api/schedules/{name}/time")
def schedules_time(name: str, req: ScheduleTimeRequest):
    try:
        return schedule_lib.set_schedule_time(name, req.value)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(500, str(e))



# ---- 聊天頁設定 (settings.json) + 行前通知 gate ----
class SettingsRequest(BaseModel):
    nightlyDays: int = Field(None, description="夜間同步回看天數 1~30")
    syncDefaultRange: str = Field(None, description="前端同步範圍預設 last/1/2/3/7/30/60")
    pretripMethod: str = Field(None, description="行前通知傳送方式 web/push")


class PretripGateRequest(BaseModel):
    enabled: bool = Field(..., description="總開關")
    allow_all: bool = Field(False, description="True=允许全部旅客")
    allow: list = Field(default_factory=list, description="允許清單 (民宿:userId 或 userId)")


@app.get("/api/settings")
def settings_get():
    from lib import settings_lib
    return settings_lib.load_settings()


@app.post("/api/settings")
def settings_set(req: SettingsRequest):
    from lib import settings_lib
    try:
        return settings_lib.save_settings(req.model_dump(exclude_none=True))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/pretrip/gate")
def pretrip_gate_get():
    from uPenghu_mgr.agents import pretrip_notify_agent as pna
    return pna.load_gate()


@app.post("/api/pretrip/gate")
def pretrip_gate_set(req: PretripGateRequest):
    from uPenghu_mgr.agents import pretrip_notify_agent as pna
    return pna.save_gate(req.enabled, req.allow_all, req.allow)


@app.post("/api/sync/trigger")
def sync_trigger(payload: dict = Body(default={})):
    """發布一則觸發同步的訊息到 Kafka topic events-line-sync(由 LineChatEventHandle 消費觸發)。"""
    res = kafka_lib.trigger_sync(payload)
    demand_link_lib.invalidate_link_status()  # sync triggered: drop all link-status cache
    return res


@app.get("/api/sync/latest")
def sync_latest():
    """回傳最近一次收到 Kafka topic events-line-synced 的訊息(含同步完成時間)。"""
    return kafka_lib.get_latest_synced()


@app.on_event("startup")
def _kafka_startup():
    """啟動背景執行緒持續消費 events-line-synced, 供 /api/sync/latest 讀取。"""
    kafka_lib.start()


if __name__ == "__main__":
    import os
    import uvicorn

    # host/port 由 .env 讀取 (LINE_CHAT_API_HOST / LINE_CHAT_API_PORT), 未設則用預設
    host = os.environ.get("LINE_CHAT_API_HOST", "127.0.0.1")
    port = int(os.environ.get("LINE_CHAT_API_PORT", "8201"))

    uvicorn.run("main:app", host=host, port=port, reload=True)
