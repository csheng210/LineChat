"""config.py - 集中讀取 LineChatEventHandle/.env 與預設值。

以 python-dotenv 載入 .env(override=True: 專案 .env 為權威來源, 覆蓋過期的真實環境變數), 其餘一律讀 os.environ。
"""
from __future__ import annotations

import os
import json
from pathlib import Path

from dotenv import load_dotenv

REPO = Path(__file__).resolve().parent
# 載入 LineChatEventHandle/.env(若存在); override=True -> 專案 .env 優先(避免髒的系統環境變數蓋掉)。
load_dotenv(REPO / ".env", override=True)


def _int(name: str, default: int) -> int:
    v = os.environ.get(name)
    try:
        return int(v) if v not in (None, "") else default
    except ValueError:
        return default


def _bool(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    if v is None or v == "":
        return default
    return v.strip().lower() not in ("0", "false", "no", "off")


def _brokers(raw: str) -> list[tuple[str, int]]:
    out: list[tuple[str, int]] = []
    for item in (raw or "localhost:9092").split(","):
        item = item.strip()
        if not item:
            continue
        host, _, port = item.partition(":")
        out.append((host, int(port) if port else 9092))
    return out


# ---- Kafka ----
KAFKA_BROKERS = _brokers(os.environ.get("KAFKA_BROKERS", "remote.travel-penghu.com.tw:29092"))
KAFKA_CLIENT_ID = os.environ.get("KAFKA_CLIENT_ID", "linechat-sync")
KAFKA_GROUP_ID = os.environ.get("KAFKA_GROUP_ID", "linechat-sync")
TOPIC_IN = os.environ.get("KAFKA_TOPIC_IN", "events-line-message")
# 第二個「觸發同步」的 topic: 與 TOPIC_IN 共用同一套 SyncTopicHandler 處理邏輯。
TOPIC_SYNC = os.environ.get("KAFKA_TOPIC_SYNC", "events-line-sync")
TOPIC_OUT = os.environ.get("KAFKA_TOPIC_OUT", "events-line-synced")
# events-line-message 同步完成後發布的 topic(與 events-line-synced 分開)。
TOPIC_MESSAGE_OUT = os.environ.get("KAFKA_TOPIC_MESSAGE_OUT", "events-line-message-recevied")
# events-line-message-recevied 處理後, 建議回覆發布的 topic。
TOPIC_REPLY_OUT = os.environ.get("KAFKA_TOPIC_REPLY_OUT", "events-line-reply-suggest")
# 空內容訊息(貼圖/媒體)的 pending 標籤: 上游事件 message 只帶 content/reply_token,
# 無 type 欄位, 以「content 空 + reply_token」推定為貼圖/媒體訊息;
# 下游(管理者通知/第二回 pending_question)以此標籤顯示, 讓模型搭配最近聊天脈絡判斷。
MEDIA_PENDING_LABEL = "[貼圖/媒體]"
# step0 貼圖短路回覆文字: pending 為貼圖且 sticker_info 語意為單純正向
# (感謝/讚美/道別等, 無疑問/存疑关键词) -> 直接簡短回覆, 不進問題分類程序;
# 語意疑問/存疑或無法判斷仍走分類流程。
STICKER_SIMPLE_REPLY = os.environ.get(
    "STICKER_SIMPLE_REPLY", "感謝你的詢問, 若還有其他問題的話,別客氣喔")
# step0 新鲜度守卫: 媒体列距今超过此分钟数视为旧贴图列(新 pending 未入档),
# 语意不可信 -> 不短路, 交给分类流程。
STICKER_STEP0_MAX_AGE_MINUTES = int(
    os.environ.get("STICKER_STEP0_MAX_AGE_MINUTES", "15"))
# ExpediaSync watcher 發布的 EPC 訂單事件 topic(new_booking / cancellation)。
TOPIC_EPC_BOOKING = os.environ.get("KAFKA_TOPIC_EPC_BOOKING", "events-epc-booking")
# EPC 告警 topics: manual_action_required(人工處理)與 watcher 運維狀態(session_expired 等)。
TOPIC_EPC_ALERT = os.environ.get("KAFKA_TOPIC_EPC_ALERT", "events-epc-alert")
TOPIC_EPC_WATCH_STATUS = os.environ.get("KAFKA_TOPIC_EPC_WATCH_STATUS", "events-epc-watch-status")
KAFKA_CONNECT_TIMEOUT_MS = _int("KAFKA_CONNECT_TIMEOUT_MS", 15000)
KAFKA_REQUEST_TIMEOUT_MS = _int("KAFKA_REQUEST_TIMEOUT_MS", 30000)
# mainloop 每輪 consumer.poll 的逾時(毫秒): 決定主迴圈空轉間隔與 flush_due 檢查頻率。
KAFKA_POLL_TIMEOUT_MS = _int("KAFKA_POLL_TIMEOUT_MS", 1000)
KAFKA_SSL = _bool("KAFKA_SSL", False)
KAFKA_SASL_MECHANISM = (os.environ.get("KAFKA_SASL_MECHANISM") or "plain").lower()
KAFKA_SASL_USERNAME = os.environ.get("KAFKA_SASL_USERNAME") or None
KAFKA_SASL_PASSWORD = os.environ.get("KAFKA_SASL_PASSWORD") or ""

# ---- EPC 告警通知(EpcAlertHandler) ----
# LINE 通知管理者(LINE desktop app, 走 LineChatActions 的 send_line_app_message.py)。
# 收件人由 .env 的 ALERT_LINE_RECIPIENT 設定(不寫死於程式); 未設定時 handler 跳過 LINE 通知。
ALERT_LINE_RECIPIENT = (os.environ.get("ALERT_LINE_RECIPIENT") or "").strip()
# manual_action_required 是否同時建 mgr125 待處理需求單(人工處理工作清單)。
ALERT_PENDING_SLIP = _bool("ALERT_PENDING_SLIP", True)
# 单次 LINE 发送(含 vLLM 截图验证)的逾时秒数。
ALERT_LINE_TIMEOUT_S = _int("ALERT_LINE_TIMEOUT_S", 240)

# ---- Debug: 特殊使用者直接回覆 (SuggestionReplyHandler) ----
# ON: 事件 user_id == DEBUG_SEND_ONLY_USER_ID 時才用 reply token 直接回覆客人;
# OFF: 所有客人一律用 reply token 直接回覆(AI 回覆模式)。
# 是否另傳建議回覆給管理者由 ALERT_REPLY_SUGGEST_MGR 獨立控制。
# 執行期可由 Line-Data/debug_send_only.json 覆寫(LineChatWebNet 网页開關 -> LineChatAPI 寫入,
# 主迴圈每輪 reload_debug_flags() 重載, 不用重啟); 檔案不存在/無效時沿用此處預設。
DEBUG_SEND_ONLY_SPECIALUSER = _bool("DEBUG_SEND_ONLY_SPECIALUSER", True)
DEBUG_SEND_ONLY_USER_ID = (os.environ.get("DEBUG_SEND_ONLY_USER_ID") or "").strip()

# 執行期開關檔: {"sendOnlySpecialUser": bool}。判斷一律走 debug_send_only_enabled():
# 檔案覆寫優先; 無覆寫時讀模組屬性(測試 patch 屬性且無檔案時仍然生效)。
DEBUG_FLAGS_FILE = Path(os.environ.get("DEBUG_FLAGS_FILE") or (REPO.parent / "Line-Data" / "debug_send_only.json"))
_debug_flags_override = None  # None=沿用模組屬性; True/False=檔案覆寫
_debug_flags_mtime = None


def reload_debug_flags() -> None:
    """依 mtime 判斷是否重讀開關檔, 更新執行期覆寫(主迴圈每輪呼叫, 成本低)。"""
    global _debug_flags_override, _debug_flags_mtime
    try:
        st = DEBUG_FLAGS_FILE.stat()
    except OSError:
        # 檔案被移除: 回到模組屬性/環境變數的預設。
        if _debug_flags_mtime is not None:
            _debug_flags_override = None
            _debug_flags_mtime = None
        return
    if _debug_flags_mtime == (st.st_mtime_ns, st.st_size):
        return
    _debug_flags_mtime = (st.st_mtime_ns, st.st_size)
    try:
        data = json.loads(DEBUG_FLAGS_FILE.read_text(encoding="utf-8"))
        v = data.get("sendOnlySpecialUser")
        _debug_flags_override = bool(v) if isinstance(v, bool) else None
    except Exception:
        pass


def debug_send_only_enabled() -> bool:
    """AI 直回是否只限特殊使用者(檔案覆寫優先, 否則模組屬性)。"""
    if _debug_flags_override is not None:
        return _debug_flags_override
    return DEBUG_SEND_ONLY_SPECIALUSER
# 建議回覆是否傳 LINE 通知給管理者(SuggestionReplyHandler)。
# 與是否用 reply token 直接回覆客人獨立: ON 時直回成功與否都會通知管理者。預設 ON。
ALERT_REPLY_SUGGEST_MGR = _bool("ALERT_REPLY_SUGGEST_MGR", True)

# ---- 管理者通知通道(固定順序: Telegram -> Gmail -> LINE) ----
# 所有「必須通知管理者」的通知(回覆建議/人工處理/EPC 告警)走 send_manager_alert():
# Telegram 優先 -> Gmail 補位 -> LINE 補位; 補位通道只在前面通道失敗時接手。
TELEGRAM_BOT_TOKEN = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
TELEGRAM_MANAGER_CHAT_ID = (os.environ.get("TELEGRAM_MANAGER_CHAT_ID") or "").strip()
TELEGRAM_TIMEOUT_S = _int("TELEGRAM_TIMEOUT_S", 15)
# Gmail SMTP: 2 步驗證 + 應用程式密碼(16 字元); 三者任一未設定 -> 跳過 Gmail 補位。
SMTP_USER = (os.environ.get("SMTP_USER") or "").strip()
SMTP_APP_PASSWORD = (os.environ.get("SMTP_APP_PASSWORD") or "").strip()
ALERT_EMAIL_RECIPIENT = (os.environ.get("ALERT_EMAIL_RECIPIENT") or "").strip()
SMTP_HOST = (os.environ.get("SMTP_HOST") or "smtp.gmail.com").strip()
SMTP_PORT = _int("SMTP_PORT", 587)
SMTP_TIMEOUT_S = _int("SMTP_TIMEOUT_S", 20)


# ---- 聊天紀錄切段: 已結案/未結案 (_two_round_suggest 第二回) ----
# 第一回模型輸出 open_start_index 標出未結案段落起點; 第二回依此切段並標註權重。
# IGNORE_CLOSED_CHAT: FALSE(預設)=已結案+未結案一併送模型; TRUE=只送未結案段落。
IGNORE_CLOSED_CHAT = _bool("IGNORE_CLOSED_CHAT", False)


def _float(name, default):
    try:
        return float(str(os.environ.get(name, "")).strip() or default)
    except ValueError:
        return default


# 提示詞中的重要性權重標註(已結案/未結案段落)。
CHAT_WEIGHT_CLOSED = _float("CHAT_WEIGHT_CLOSED", 0.1)
CHAT_WEIGHT_OPEN = _float("CHAT_WEIGHT_OPEN", 0.9)
# LINE Messaging API channel access token(直接回覆必要; 各 LINE 官方帳號一把)。
LINE_CHANNEL_ACCESS_TOKEN = (os.environ.get("LINE_CHANNEL_ACCESS_TOKEN") or "").strip()
# 各民宿各自的 channel access token(JSON {民宿名: token}): 環境變數
# LINE_CHANNEL_ACCESS_TOKENS 優先, 其次本目錄 line_channels.json(不入庫);
# 比對採 精確 -> 互相包含(藍海天晴 <-> 澎湖民宿藍海天晴), 皆無時退回上方單一键。
def _load_line_channel_tokens() -> dict:
    raw = os.environ.get("LINE_CHANNEL_ACCESS_TOKENS") or ""
    if not raw.strip():
        side = REPO / "line_channels.json"
        if side.is_file():
            try:
                raw = side.read_text(encoding="utf-8")
            except OSError:
                raw = ""
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        print("[config] LINE_CHANNEL_ACCESS_TOKENS / line_channels.json 不是合法 JSON, 忽略")
        return {}
    return data if isinstance(data, dict) else {}


LINE_CHANNEL_TOKENS = _load_line_channel_tokens()
# ---- Flex 房況卡片 (SuggestionReplyHandler 直回客人時) ----
# ON: 第二回參考內容含 room_agent 的房況報告時, 直回客人改用 Flex carousel 卡片
# (每民宿一個 bubble: 民宿名/房況/房型價格列 + 「確認空房」按鈕)。
SUGGEST_FLEX_CARD = _bool("SUGGEST_FLEX_CARD", True)
# 格式適配檢查(format_agent): 算繪前問模型「建議回覆是否適用候選 format 的定位」
# (formats/fit_rules.py 判準); 不適配/檢查失敗(策略 B) -> 降級 flex_general_card.py。
# 只檢查非通用 format(flex_position_card/flex_room_card); 未設定/逾时由 timeout 控制。
FORMAT_FIT_AGENT = _bool("FORMAT_FIT_AGENT", True)
FORMAT_FIT_AGENT_TIMEOUT_S = _int("FORMAT_FIT_AGENT_TIMEOUT_S", 20)
# 「確認空房」按鈕採 message action: 客人點按 -> 回傳這段文字給官方帳號,
# 走正常 webhook 管線(不依賴 postback)。
FLEX_CONFIRM_TEXT = (os.environ.get("FLEX_CONFIRM_TEXT") or "我想確認空房與價格").strip()
# 房況卡片摘要: ON(預設)且有第二回建議回覆時, flex_room_card.py 改用通用卡片
# 以建議回覆作 body(與管理者收到建議回覆同內容, 避免原始報告過長);
# OFF 時仍用 room_agent 原始報告算繪房況卡片。
FLEX_ROOM_SUMMARY = _bool("FLEX_ROOM_SUMMARY", True)


def _load_flex_image_urls() -> dict:
    """Flex bubble 頭圖 {民宿名: 圖片URL}: 環境變數 LINE_FLEX_IMAGE_URLS 優先,
    其次本目錄 flex_images.json(JSON, 不入庫); 未設定回 {}(bubble 用色塊標頭)。"""
    raw = os.environ.get("LINE_FLEX_IMAGE_URLS") or ""
    if not raw.strip():
        side = REPO / "flex_images.json"
        if side.is_file():
            try:
                raw = side.read_text(encoding="utf-8")
            except OSError:
                raw = ""
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        print("[config] LINE_FLEX_IMAGE_URLS / flex_images.json 不是合法 JSON, 忽略")
        return {}
    return data if isinstance(data, dict) else {}


FLEX_IMAGE_URLS = _load_flex_image_urls()


def _load_flex_booking_urls() -> dict:
    """Flex「確認訂房」按鈕 {民宿名: 訂房網址}: 環境變數 LINE_FLEX_BOOKING_URLS 優先,
    其次本目錄 flex_booking_urls.json(不入庫)。比對 精確 -> 互相包含
    (藍海天晴 <-> 澎湖民宿藍海天晴); 該民宿無網址時按鈕退回 message action。"""
    raw = os.environ.get("LINE_FLEX_BOOKING_URLS") or ""
    if not raw.strip():
        side = REPO / "flex_booking_urls.json"
        if side.is_file():
            try:
                raw = side.read_text(encoding="utf-8")
            except OSError:
                raw = ""
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        print("[config] LINE_FLEX_BOOKING_URLS / flex_booking_urls.json 不是合法 JSON, 忽略")
        return {}
    return data if isinstance(data, dict) else {}


FLEX_BOOKING_URLS = _load_flex_booking_urls()


def _load_flex_contact_urls() -> dict:
    """Flex「聯絡我們」按鈕 {民宿名/default: 聯絡網址}: 環境變數 LINE_FLEX_CONTACT_URLS 優先,
    其次本目錄 flex_contact_urls.json(不入庫)。比對 精確 -> 互相包含 -> "default"。"""
    raw = os.environ.get("LINE_FLEX_CONTACT_URLS") or ""
    if not raw.strip():
        side = REPO / "flex_contact_urls.json"
        if side.is_file():
            try:
                raw = side.read_text(encoding="utf-8")
            except OSError:
                raw = ""
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        print("[config] LINE_FLEX_CONTACT_URLS / flex_contact_urls.json 不是合法 JSON, 忽略")
        return {}
    return data if isinstance(data, dict) else {}


FLEX_CONTACT_URLS = _load_flex_contact_urls()


LINE_REPLY_API_URL = (os.environ.get("LINE_REPLY_API_URL") or "https://api.line.me/v2/bot/message/reply").strip()
# reply token 失效時的 push 補送端點(同一 channel access token)。
LINE_PUSH_API_URL = (os.environ.get("LINE_PUSH_API_URL") or "https://api.line.me/v2/bot/message/push").strip()
_repo_parent = REPO.parent
# LineChatActions 根目錄: 開發工作區叫 LineChatActions, 部署目錄(C:\apps\LineChat)叫 actions;
# 依候选序取第一個有 src/py 者, 可用 ACTIONS_DIR 覆蓋。
_ACTIONS_ROOT_CANDIDATES = [
    c for c in (
        Path(os.environ["ACTIONS_DIR"]) if os.environ.get("ACTIONS_DIR") else None,
        _repo_parent / "LineChatActions",
        _repo_parent / "actions",
    )
    if c is not None
]
ACTIONS_ROOT = next(
    (c for c in _ACTIONS_ROOT_CANDIDATES if (c / "src" / "py").is_dir()),
    _repo_parent / "LineChatActions",
)
ACTIONS_PY_DIR = ACTIONS_ROOT / "src" / "py"
ACTIONS_RAG_DIR = ACTIONS_ROOT / "question_class_rag"
ALERT_LINE_PYTHON = os.environ.get("ALERT_LINE_PYTHON") or str(
    ACTIONS_ROOT / ".venv" / "Scripts" / "python.exe")
ALERT_LINE_SCRIPT = os.environ.get("ALERT_LINE_SCRIPT") or str(
    ACTIONS_PY_DIR / "send_line_app_message.py")
ALERT_MGR_PYTHON = os.environ.get("ALERT_MGR_PYTHON") or str(
    _repo_parent / "ExpediaSync" / ".venv" / "Scripts" / "python.exe")
ALERT_MGR_INSERT_SCRIPT = os.environ.get("ALERT_MGR_INSERT_SCRIPT") or str(
    _repo_parent / "ExpediaSync" / "scripts" / "mgr_demand_insert.py")

# ---- 觸發 LineChatActions 的同步 ----
ACTIONS_BASE_URL = (os.environ.get("ACTIONS_BASE_URL", "http://127.0.0.1:8202")).rstrip("/")

# ---- 資料目錄(與 LineChatActions 共用同一份 Line-Data) ----
# 預設: LineChatEventHandle 同層的 Line-Data; 可用 LINE_CHAT_DATA_DIR 覆蓋。
_data_raw = os.environ.get("LINE_CHAT_DATA_DIR")
_data_path = Path(_data_raw) if _data_raw else (REPO.parent / "Line-Data")
# 相對路徑一律對 LineChatEventHandle 目錄(REPO)解析, 避免依賴執行時 CWD。
DATA_DIR = _data_path if _data_path.is_absolute() else (REPO / _data_path).resolve()
# 收到 events-line-message 時, 先把該訊息寫入此目錄(檔名與 chat_history 一致)。
CHAT_LINE_MESSAGE_UNREAD_DIR = Path(
    os.environ.get("LINE_CHAT_UNREAD_DIR") or (DATA_DIR / "chat_line_message_unread")
)
# chat_history 目錄(同步寫入的聊天紀錄; 未讀紀錄以 Unread=true 標記)。
CHAT_HISTORY_DIR = DATA_DIR / "chat_history"
# ---- AI 回覆附加進聊天紀錄(reply_record) ----
# LineChatAPI(8201) 基底網址: AI 回覆成功後 POST /api/chats/{file}/append 寫入聊天檔。
LINE_CHAT_API_BASE = os.environ.get("LINE_CHAT_API_BASE", "http://127.0.0.1:8201")
# AI_REPLY_RECORD=OFF 關閉「AI 回覆附加進聊天紀錄」(預設 ON)。
AI_REPLY_RECORD = str(os.environ.get("AI_REPLY_RECORD", "ON")).strip().upper() not in ("OFF", "0", "NO")
# line_user_map: userId <-> 民宿+顯示名 對照表(LineMessageHandler 每批累積寫入, 下游只讀)。
LINE_USER_MAP_DIR = Path(
    os.environ.get("LINE_CHAT_LINE_USER_MAP_DIR") or (DATA_DIR / "line_user_map")
)
LINE_USER_MAP_FILE = LINE_USER_MAP_DIR / "line_user_map.json"
# 第一回問題分類的分類 markdown 檔(與 LineChatActions 的 LINE_CHAT_CLASSIFICATION_MD 同一鍵)。
CLASSIFICATION_MD = Path(os.environ.get("LINE_CHAT_CLASSIFICATION_MD") or (REPO.parent / "LineChatActions" / "question_class_rag" / "民宿客服問題分類.md"))
SYNC_DEBOUNCE_MS = _int("SYNC_DEBOUNCE_MS", 15000)
SYNC_MAX_BATCH_MS = _int("SYNC_MAX_BATCH_MS", 120000)
SYNC_DAYS = _int("SYNC_DAYS", 2)
SYNC_INCLUDE_UNREAD = _bool("SYNC_INCLUDE_UNREAD", True)
SYNC_ONLY_UNREAD = _bool("SYNC_ONLY_UNREAD", False)
SYNC_AUTO_WINDOW = _bool("SYNC_AUTO_WINDOW", True)
SYNC_POLL_MS = _int("SYNC_POLL_MS", 3000)
SYNC_TRIGGER_TIMEOUT_MS = _int("SYNC_TRIGGER_TIMEOUT_MS", 1860000)
