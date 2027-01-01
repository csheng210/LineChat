"""handlers/message_recevied_handler.py - events-line-message-recevied 的處理程式。

收到 events-line-message-recevied(同步完成)後:
  1) 由事件內容(unreadFiles 檔名 = {民宿}-{日期}-{客人}.json)解析出 hotelname + name,
     並從 matches[].content 帶入客人最新訊息(供下游 SuggestionReplyHandler 顯示)。
  2) 對每組 (hotelname, name) 兩回呼叫模型: 第一回 chat_vllm_anlaysis 問題分類,
     並用分類取 question_class_rag/reference 對應的參考內容; 第二回 chat_vllm_suggest
     帶入分類 + 分類內容 + pending_question(客人最新訊息) 產出建議回覆。
  3) 發布建議回覆到 events-line-reply-suggest(每筆含 classification 與 pending_question)。

合併窗口(SYNC_DEBOUNCE_MS)內收到的多則事件會合併成一批, 每組客人各產一則建議。
"""
from __future__ import annotations

import json
import re
import sys
import time
from datetime import date, datetime
from pathlib import Path

import config
import formats
from formats import format_fit_agent
from handlers.base import TopicHandler

# LineChatActions 的 python 腳本目錄(跨專案 import chat_vllm_suggest)與 RAG 目錄;
# 由 config 解析候選目錄(開發 LineChatActions / 部署 actions / ACTIONS_DIR 覆蓋)。
_ACTIONS_PY_DIR = config.ACTIONS_PY_DIR
_RAG_DIR = config.ACTIONS_RAG_DIR

# 檔名 {民宿}-{客人}.json -> (民宿, 客人); 以最後一個連字號切分(民宿可含連字號, 客人為最後一段)。
_FILENAME_RE = re.compile(r"^(.+)-(.+)\.json$")


def _decode(value):
    """bytes/str/dict -> dict(解析失敗回 None)。"""
    if isinstance(value, (bytes, bytearray)):
        try:
            value = value.decode("utf-8")
        except Exception:
            return None
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except Exception:
            return None
    return value if isinstance(value, dict) else None


def _load_suggest():
    """延遲 import chat_vllm_suggest(跨目錄); 失敗回 None(降級, 不讓主迴圈崩潰)。"""
    try:
        d = str(_ACTIONS_PY_DIR)
        if d not in sys.path:
            sys.path.insert(0, d)
        import chat_vllm_suggest  # noqa: E402
        return chat_vllm_suggest
    except Exception as e:
        print(f"[reply-suggest] import chat_vllm_suggest 失敗: {e}")
        return None


def _load_analysis():
    """延遲 import chat_vllm_anlaysis(第一回問題分類); 失敗回 None(降級為空分類)。"""
    try:
        d = str(_ACTIONS_PY_DIR)
        if d not in sys.path:
            sys.path.insert(0, d)
        import chat_vllm_anlaysis  # noqa: E402
        return chat_vllm_anlaysis
    except Exception as e:
        print(f"[reply-suggest] import chat_vllm_anlaysis 失敗: {e}")
        return None


def _compose_weighted_chat(closed_txt: str, open_txt: str, info: dict, *,
                           ignore_closed: bool) -> str:
    """已結案/未結案切段 -> 第二回聊天紀錄文字(標註重要性權重)。

    ignore_closed=True 只送未結案段落; 否則兩段都送並標權重
    (CHAT_WEIGHT_CLOSED / CHAT_WEIGHT_OPEN), 已結案段僅供背景參考。
    """
    wc = config.CHAT_WEIGHT_CLOSED
    wo = config.CHAT_WEIGHT_OPEN
    parts = []
    if not ignore_closed and info.get("closed"):
        parts.append(
            f"【已結案段落|重要性權重 {wc}|僅供背景參考: 這些議題已結案/已回覆, "
            f"除非客人重提否則不要重複回覆】\n{closed_txt}")
    if info.get("open"):
        parts.append(
            f"【未結案段落|重要性權重 {wo}|回覆重點: 客人待答的問題與最新對話】\n{open_txt}")
    if not parts:
        parts.append("(無聊天內容)")
    print(f"[reply-suggest] 聊天切段: {info}, ignore_closed={ignore_closed}")
    return "\n\n".join(parts)


def _augment_chat_with_pending(chat_path, person, pending):
    """客人最新訊息(webhook pending)還沒進歷史檔時, 附加到聊天紀錄尾端。

    未讀徽章競態(對話室已讀/未讀徽章未出現)時, node 未讀合併可能沒把最新訊息
    寫進 chat_history, 第一回分類會看到「全部已結案」-> 空分類 -> 誤走人工處理。
    這裡把 pending 以客人訊息形式 append 到暫時的聊天檔(原檔不動), 供第一回分類;
    pending 已是檔內最後一則客人訊息(或解析失敗)時回傳原路徑。
    回傳 (Path, augmented: bool)。
    """
    orig = Path(chat_path)
    if not pending or not orig.is_file():
        return orig, False
    try:
        data = json.loads(orig.read_text(encoding="utf-8"))
        msgs = data.get("messages") if isinstance(data, dict) else None
        if not isinstance(msgs, list) or not msgs:
            return orig, False
        person = str(person or "").strip()
        pend = str(pending).strip()
        last_i = next((i for i in range(len(msgs) - 1, -1, -1)
                       if isinstance(msgs[i], dict)
                       and str(msgs[i].get("sender") or "").strip() == person), None)
        if last_i is not None:
            m = msgs[last_i]
            if str(m.get("content") or "").strip() == pend:
                return orig, False   # 已是檔內最後一則客人訊息
            # pending 為貼圖/媒體標籤: 檔內媒體列(type=sticker/image...)若已是整檔
            # 最後一則訊息, 該列本身即 pending, 不再附加文字列(模型直接讀媒體列 +
            # sticker_info 語意); 媒體列後面還有其他訊息(通常是我們已回覆)時,
            # 代表新的 pending 還沒進歷史檔, 仍附加標籤列避免模型誤判全部已結案。
            if (pend == config.MEDIA_PENDING_LABEL and last_i == len(msgs) - 1
                    and str(m.get("type") or "").strip() in (
                            "sticker", "image", "video", "audio", "file")):
                return orig, False
        now = datetime.now()
        msgs.append({"content": pending,
                     "date": now.strftime("%Y/%m/%d"),
                     "read": False, "sender": person,
                     "time": now.strftime("%H:%M"), "type": "text",
                     "sticker_url": "", "sticker_info": "",
                     "image_url": "", "image_info": "", "image_local": ""})
        import tempfile
        fd, tmp = tempfile.mkstemp(prefix=orig.stem + "_pendingaug_", suffix=".json")
        with open(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return Path(tmp), True
    except Exception as e:
        print(f"[reply-suggest] pending 附加失败(用原聊天檔): {e}")
        return orig, False


# step0 貼圖短路: sticker_info 語意關鍵詞。疑問/存疑優先判定(不短路, 進分類流程);
# 正向(感謝/讚美/道別等)才短路簡短回覆。
_STICKER_QUESTION_MARKERS = ("疑問", "存疑", "疑惑", "問號", "不解", "困惑",
                             "質疑", "不確", "反問", "追問", "不悅", "不滿", "怒",
                             "嗎", "？", "?", "詢問", "徵求")
_STICKER_POSITIVE_MARKERS = ("感謝", "謝謝", "讚", "开心", "開心", "太高興", "太好了",
                             "太棒了", "棒", "滿意", "满意", "肯定", "赞同", "贊同",
                             "同意", "收到", "道別", "再見", "掰掰", "bye", "BYE",
                             "慶幸", "喜悅", "愉悅", "滿足")


def _msg_is_fresh(msg, max_age_minutes: int) -> bool:
    """媒體列 date/time 距今是否在 max_age_minutes 內(解析失敗 -> False)。"""
    try:
        d = str(msg.get("date") or "").strip().replace("/", "-")
        t = str(msg.get("time") or "").strip()
        if not d or not t:
            return False
        dt = datetime.strptime(f"{d} {t}", "%Y-%m-%d %H:%M")
        age = (datetime.now() - dt).total_seconds() / 60.0
        return -5.0 <= age <= float(max_age_minutes)
    except Exception:
        return False


def _step0_sticker_simple_reply(chat_path, person):
    """step0: pending 為貼圖且語意單純正向 -> 回傳短路回覆文字; 否則 None。

    條件: 歷史檔最後一則訊息就是客人的媒體列(代表該列即 pending 本身,
    sticker_info 已回填); 語意含疑問/存疑關鍵詞 -> 不短路(進分類流程);
    含正向關鍵詞(感謝/讚美/道別等) -> 短路; 語意未回填或無法判斷 -> 不短路。
    """
    try:
        data = json.loads(Path(chat_path).read_text(encoding="utf-8"))
        msgs = data.get("messages") if isinstance(data, dict) else None
        if not isinstance(msgs, list) or not msgs:
            return None
        last = msgs[-1]
        if not isinstance(last, dict):
            return None
        if str(last.get("sender") or "").strip() != str(person or "").strip():
            return None  # 最後一則不是客人訊息 -> pending 未入檔, 語意未知
        if str(last.get("content") or "").strip():
            return None  # 文字訊息 -> 不屬貼圖短路
        if str(last.get("type") or "").strip() not in (
                "sticker", "image", "video", "audio", "file"):
            return None
        # 新鮮度守卫: 媒體列必須夠新(預設 15 分鐘內)才視為本次 pending 本身;
        # 否則時是舊貼圖列(新 pending 未入檔), 語意不可信 -> 不短路, 交給分類流程。
        if not _msg_is_fresh(last, config.STICKER_STEP0_MAX_AGE_MINUTES):
            return None
        info = str(last.get("sticker_info") or "").strip()
        if not info:
            return None  # 語意未回填 -> 交給分類流程
        if any(k in info for k in _STICKER_QUESTION_MARKERS):
            return None  # 疑問/存疑 -> 進分類流程
        if any(k in info for k in _STICKER_POSITIVE_MARKERS):
            return str(config.STICKER_SIMPLE_REPLY)
        return None
    except Exception as e:
        print(f"[reply-suggest] step0 貼圖檢查失败(繼續分類流程): {e}")
        return None


_CONFIRM_REPLY_WORDS = ("確定", "確認", "沒問題", "没问题", "好", "OK", "ok",
                        "是的", "對", "可以", "訂下去", "下訂")
# 延後語氣(與 room_booking_agent._DEFER_WORDS 同方向): 確認卡片「我在想想」按鈕
# 送出的 "線上訂房, 先取消, 我在想想" 也要承接分類, 否則第一回常判已結案+空分類。
_DEFER_REPLY_WORDS = ("我在想想", "再想想", "想想", "先取消", "考慮", "考虑",
                      "先不要", "先不用", "暫時不", "暂时不", "再說", "再说")
_BOOKING_CATEGORY = "1. 線上訂房"


def _pending_is_confirmation(pending) -> bool:
    """pending 是否為短確認/延後語(確定/確認/好... 或 我在想想/先取消...)。

    这两種都是訂房對話中的短回應: 確認 -> 狀態3; 延後 -> 狀態4;
    第一回分類模型常把它們判成「已結案+空分類」, 靠本護欄承接回第 1 類。
    """
    s = str(pending or "").strip()
    if not s or len(s) > 20:
        return False
    if any(k in s for k in _CONFIRM_REPLY_WORDS):
        return True
    return any(k in s for k in _DEFER_REPLY_WORDS)


# 訂房流程進行中的民宿方訊息特徵: 訂單確認卡片(狀態2) / 緩打回覆(狀態4, 含模型改寫「先不安排下訂」)。
_BOOKING_CONTEXT_MARKERS = ("訂單確認", "先不安排訂購", "先不安排下訂")


def _recent_order_confirmation(chat_path, person) -> bool:
    """歷史檔最近一則民宿方訊息是否仍在訂房流程中(訂單確認卡片/緩打回覆)。"""
    try:
        data = json.loads(Path(chat_path).read_text(encoding="utf-8"))
        msgs = data.get("messages") if isinstance(data, dict) else data
        if not isinstance(msgs, list):
            return False
        for m in reversed(msgs[-8:]):
            if not isinstance(m, dict):
                continue
            if str(m.get("sender") or "").strip() == str(person or "").strip():
                continue
            content = str(m.get("content") or "")
            return any(k in content for k in _BOOKING_CONTEXT_MARKERS)
    except Exception:
        pass
    return False


# 決定性關鍵字: 確認卡片按鈕的固定文字("線上訂房, 我確認訂購" / "線上訂房, 先取消,
# 我在想想")與任何含「線上訂房」字眼的訊息一律歸第 1 類。模型對這類短文字的分類
# 很不穩定(第 1 類 / 第 8 類之間搖擺, 實測同一句分數 30~90 跳動), 關鍵字護欄直接
# 釘住分類, 不依賴模型判斷或最近訊息上下文。
_BOOKING_KEYWORD = "線上訂房"


def _booking_force_reason(pending, chat_path, person) -> str:
    """回傳觸發訂房分類護欄的原因; 空字串代表不觸發。

    兩條路徑:
    1) pending 含「線上訂房」字眼 -> 一律第 1 類(決定性關鍵字, 不限長度);
    2) pending 是短確認/延後語, 且最近一則民宿方訊息仍在訂房流程中
       (訂單確認卡片/緩打回覆) -> 承接第 1 類。
    """
    if _BOOKING_KEYWORD in str(pending or ""):
        return "pending 含'線上訂房'"
    if _pending_is_confirmation(pending) and _recent_order_confirmation(chat_path, person):
        return "短確認/延後語+最近訂單確認"
    return ""


def _ensure_booking_category(classification, reason, hotel, person, category=None):
    """確保分類含指定類別並排最前; 分數低於 60 時抬高至 90。

    預設「1. 線上訂房」; 第 2 類護欄(空房/房間資訊)Reuse 本函式帶 category。
    """
    category = str(category or _BOOKING_CATEGORY).strip()
    out = [c for c in (classification or []) if isinstance(c, dict)]
    have = next((c for c in out
                 if str(c.get("category") or "").strip() == category), None)
    if have is None:
        out.insert(0, {"category": category, "score": 90})
        print(f"[reply-suggest] {hotel}/{person} {reason} -> 分類補入「{category}」(90) 並排最前")
        return out
    changed = False
    if (have.get("score") or 0) < 60:
        have["score"] = 90
        changed = True
    for i, c in enumerate(out):
        if c is have and i != 0:
            out.pop(i)
            out.insert(0, have)
            changed = True
            break
    if changed:
        print(f"[reply-suggest] {hotel}/{person} {reason} -> 「{category}」移到分類最前(分數 {have.get('score')})")
    return out


# ---- 第 2 類護欄(room_query_info_agent) ----
# 民宿選擇卡片按鈕的固定文字(「查詢藍海天晴空房」/「看藍海天晴房間資訊」等)與
# 「民宿名+空房/房間資訊」字眼的訊息一律歸第 2 類; 客人手打純民宿名且最近一則
# 民宿方訊息正在問「哪一家民宿」時也承接第 2 類。
_QUERY_INFO_CATEGORY = "2. 空房查詢與房間資訊價格"
_HOTEL_NAMES = ("藍海風晴", "藍海天晴", "飛樂米")
_HOTEL_CHOICE_MARKER = "哪一家民宿"
_QUERY_INFO_KEYWORDS = ("空房", "房間資訊", "房況", "房價", "價格", "房型")


def _recent_hotel_choice(chat_path, person) -> bool:
    """歷史檔最近一則民宿方訊息是否正在問「哪一家民宿」(民宿選擇卡片/規則式回覆)。"""
    try:
        data = json.loads(Path(chat_path).read_text(encoding="utf-8"))
        msgs = data.get("messages") if isinstance(data, dict) else data
        if not isinstance(msgs, list):
            return False
        for m in reversed(msgs[-8:]):
            if not isinstance(m, dict):
                continue
            if str(m.get("sender") or "").strip() == str(person or "").strip():
                continue
            return _HOTEL_CHOICE_MARKER in str(m.get("content") or "")
    except Exception:
        pass
    return False


def _query_info_force_reason(pending, chat_path, person) -> str:
    """回傳觸發第 2 類護欄的原因; 空字串代表不觸發。

    兩條路徑:
    1) pending 含民宿名 + 空房/房間資訊關鍵詞 -> 第 2 類(涵蓋選擇卡按鈕固定文字);
    2) pending 是短民宿名, 且最近一則民宿方訊息在問「哪一家民宿」 -> 承接第 2 類。
    """
    s = str(pending or "").strip()
    if not s:
        return ""
    hit = next((h for h in _HOTEL_NAMES if h in s), "")
    if not hit:
        return ""
    if any(k in s for k in _QUERY_INFO_KEYWORDS):
        return f"pending 含民宿名+空房/房間關鍵字({hit})"
    if len(s) <= 12 and _recent_hotel_choice(chat_path, person):
        return f"短民宿名+最近民宿方問民宿({hit})"
    return ""


def _demand_bill_override(result, refs):
    """第 8 類消費明細: agent 定稿文字(合計/已付/尾款)不能被第二回模型改寫;
    state=bill 時建議回覆直接用 agent report。"""
    for r in refs or []:
        if isinstance(r, dict) and r.get("agent_state") == "bill":
            text = str(r.get("text") or "").strip()
            if text:
                out = dict(result or {})
                out["reply"] = text
                basis = list(out.get("basis") or [])
                basis.append("demand bill: 建議回覆用 agent 定稿文字")
                out["basis"] = basis
                print("[reply-suggest] demand bill -> 建議回覆改用 agent 定稿文字")
                return out
    return result


def _booking_defer_override(result, refs):
    """狀態4(defer): agent 的緩打文字是定稿, 第二回模型常改寫成「已幫您取消」
    等語意(實際只是暫緩、沒有取消)。defer 時直接用 agent report 當建議回覆。"""
    for r in refs or []:
        if isinstance(r, dict) and r.get("agent_state") == "defer":
            text = str(r.get("text") or "").strip()
            if text:
                out = dict(result or {})
                out["reply"] = text
                basis = list(out.get("basis") or [])
                basis.append("booking defer: 建議回覆用 agent 定稿文字")
                out["basis"] = basis
                print("[reply-suggest] booking defer -> 建議回覆改用 agent 定稿文字")
                return out
    return result


def _booking_success_override(result, refs):
    """狀態3 訂房成功: agent 定稿文字(含金額/合計/優惠列)是數字定稿, 不能被
    第二回模型改寫; booking.ok=True 時建議回覆直接用 agent report, 並透傳
    booking/deposit/report2 給下游湊第二則(訂金與匯款卡片)。"""
    for r in refs or []:
        if not isinstance(r, dict) or r.get("agent_state") != "book":
            continue
        b = r.get("booking")
        if not isinstance(b, dict) or not b.get("ok"):
            continue
        text = str(r.get("text") or "").strip()
        if not text:
            continue
        out = dict(result or {})
        out["reply"] = text
        out["booking"] = b
        if isinstance(r.get("deposit"), dict):
            out["deposit"] = r["deposit"]
        if str(r.get("report2") or "").strip():
            out["report2"] = str(r["report2"])
        basis = list(out.get("basis") or [])
        basis.append("booking success: 建議回覆用 agent 定稿文字")
        out["basis"] = basis
        print("[reply-suggest] booking success -> 建議回覆改用 agent 定稿文字")
        return out
    return result


def _pending_is_last_msg(chat_path, person, pending):
    """歷史檔最後一則訊息是否就是客人這則 pending(sender==person 且內容相同)。"""
    try:
        data = json.loads(Path(chat_path).read_text(encoding="utf-8"))
        msgs = data.get("messages") if isinstance(data, dict) else data
        if not isinstance(msgs, list) or not msgs:
            return False
        last = msgs[-1]
        if not isinstance(last, dict):
            return False
        return (str(last.get("sender") or "").strip() == str(person or "").strip()
                and str(last.get("content") or "").strip() == str(pending or "").strip())
    except Exception:
        return False


def _two_round_suggest(mod, anlz, hotel, person, content, *, chat_dir, rag_dir, cls_path, line_user_id=""):
    """兩回模型呼叫產出建議回覆。

    第一回: chat_vllm_anlaysis.analyze_chat_file 問題分類;
            再用 mod.collect_references 依分類挑參考內容
            (question_class_rag/reference 文檔或 agent service)。
    第二回: mod.suggest_reply 帶入分類 + 分類內容(refs) + pending_question
            (客人最新訊息; 無則用第一回分析的 pending_question)。

    回傳 (result, classification, pending_question, refs); 找不到歷史檔時 result ok=False。
    """
    chat_path = mod.resolve_chat_path_by_person(hotel, person, chat_dir=chat_dir)
    if chat_path is None:
        return {"ok": False, "error": "找不到對應的聊天紀錄檔"}, [], content, []
    # line_user_id: event-carried userId wins; fallback to line_user_map lookup
    # (chat file -> map). Flows into collect_references -> booking agent ->
    # line_demand_insert --line-user-id -> mgr Demand.LineUserId.
    line_user_id = str(line_user_id or "").strip()
    if not line_user_id:
        try:
            line_user_id = mod.resolve_line_user_id(chat_path, chat_dir=chat_dir)
        except Exception:
            line_user_id = ""
    # step0 貼圖短路: pending 是貼圖/媒體且語意為單純正向(感謝/讚美/道別等)
    # -> 直接簡短回覆, 不進問題分類/參考內容/第二回;
    # 語意疑問/存疑或無法判斷 -> 繼續下面的分類流程。
    if str(content or "").strip() == config.MEDIA_PENDING_LABEL:
        quick = _step0_sticker_simple_reply(chat_path, person)
        if quick:
            print("[reply-suggest] step0: 貼圖語意單純正向 -> 直接簡短回覆(不進分類)")
            return ({"ok": True, "parse_ok": True, "reply": quick,
                     "chat_file": str(chat_path),
                     "basis": ["step0 貼圖語意短路"], "caveat": None},
                    [{"category": "11. 聊天貼圖回覆", "score": 100}], content, [])
    analysis = None
    classification = []
    pending = content
    if anlz is not None and Path(cls_path).is_file():
        # 第一回: 問題分類(analyze 同時存 debug 檔)。
        # webhook pending 還沒進歷史檔(未讀競態)時附加到暫時的聊天檔再分類,
        # 避免模型看到「全部已結案」-> 空分類 -> 誤走人工處理。
        analyze_path, augmented = _augment_chat_with_pending(chat_path, person, content)
        if augmented:
            print(f"[reply-suggest] {hotel}/{person} 最新訊息未入歷史檔, 附加 pending 後分類")
        analysis, _atext, _ausage = anlz.analyze_chat_file(
            str(analyze_path), str(cls_path), chat_dir=str(chat_dir), save_debug=True,
        )
        # 護欄: pending 已是歷史檔最後一則客人訊息(尚未被回覆), 第一回卻判「已結案」
        # (例: 客人重複問之前已回覆過的問題, 模型誤以為已結案) -> 重分類一次,
        # 避免空分類誤走人工處理。
        if (analysis.get("parse_ok")
                and str(analysis.get("final_status")) == "已結案"
                and not (analysis.get("classification") or [])
                and pending and _pending_is_last_msg(analyze_path, person, pending)):
            print("[reply-suggest] 第一回將客人最新提問誤判為已結案 -> 重新分類一次")
            analysis, _atext, _ausage = anlz.analyze_chat_file(
                str(analyze_path), str(cls_path), chat_dir=str(chat_dir), save_debug=True,
            )
        classification = analysis.get("classification") or []
        if not pending:
            pending = analysis.get("pending_question") or ""
    else:
        print(f"[reply-suggest] {hotel}/{person} 第一回跳過(分類模組或分類檔缺: {cls_path}), 以空分類繼續")
    # 護欄: 含「線上訂房」字眼的訊息(確認卡片按鈕固定文字等)決定性歸第 1 類;
    # 短確認/延後語(確定/確認/好... / 我在想想/先取消...)且最近一則民宿方訊息仍在
    # 訂房流程中也承接第 1 類。確保 refs 帶進 room_booking_agent(確認 -> 狀態3;
    # 延後 -> 狀態4), 避免第一回不穩定的判斷(第 8 類卡最多、第 1 類被壓到
    # min_score 以下)誤走人工處理或漏掉 booking agent。
    force_reason = _booking_force_reason(pending, chat_path, person)
    if force_reason:
        classification = _ensure_booking_category(classification, force_reason, hotel, person)
    else:
        # 第 2 類護欄: 民宿選擇卡按鈕文字/民宿名+空房關鍵字 -> 釘住第 2 類,
        # 確保 refs 帶進 room_query_info_agent(空房/房間資訊/民宿選擇題)。
        qi_reason = _query_info_force_reason(pending, chat_path, person)
        if qi_reason:
            classification = _ensure_booking_category(
                classification, qi_reason, hotel, person,
                category=_QUERY_INFO_CATEGORY)
    # 已結案/未結案切段: 第一回模型標 open_start_index -> 切段 -> 第二回標權重
    # (IGNORE_CLOSED_CHAT=TRUE 只送未結案段; 切段失敗降級用完整紀錄)。
    chat_text_override = None
    if anlz is not None and analysis and analysis.get("parse_ok"):
        try:
            chat_full = (analysis.get("chat_text_used")
                         or Path(chat_path).read_text(encoding="utf-8"))
            closed_txt, open_txt, sinfo = anlz.split_chat_open_closed(
                chat_full, analysis.get("open_start_index"))
            chat_text_override = _compose_weighted_chat(
                closed_txt, open_txt, sinfo,
                ignore_closed=config.IGNORE_CLOSED_CHAT)
        except Exception as e:
            print(f"[reply-suggest] 已結案/未結案切段失敗, 改用完整聊天紀錄: {e}")
    # 分類 -> 參考內容(question_class_rag/reference 或 agent)
    refs = mod.collect_references(
        classification, rag_dir=rag_dir,
        pending_question=pending,
        summary=(analysis or {}).get("summary"),
        chat_text=chat_text_override,  # booking agent 需要整段對話
        line_user_id=line_user_id,
    )
    # 第二回: 分類 + 分類內容 + 待回覆問題 -> 建議回覆
    result, _text, _usage = mod.suggest_reply(
        chat_path, chat_dir=chat_dir, rag_dir=rag_dir,
        classification=classification, refs=refs,
        pending_question=pending,
        final_status=(analysis or {}).get("final_status"),
        summary=(analysis or {}).get("summary"),
        chat_text=chat_text_override,
        line_user_id=line_user_id,
        save_debug=True,
    )
    # 狀態4(defer): 模型改寫會失真(例「已幫您取消」), 直接用 agent 定稿文字
    result = _booking_defer_override(result, refs)
    # 狀態3(訂房成功): 金額/合計是定稿數字, 同樣直接用 agent 文字
    result = _booking_success_override(result, refs)
    # 第 8 類消費明細: 金額定稿, 直接用 agent 文字
    result = _demand_bill_override(result, refs)
    return result, classification, pending, refs


def _build_flex(refs, guest_name: str, pending: str = "", hotel: str = "",
                reply: str = ""):
    """依 refs 的 format 子key(maps.json 分類->{agent, ref, format})算繪訊息格式。

    format 是 formats/ 目錄內的格式程式名(例 "flex_room_card.py");
    取第一個有文字的 ref 交付 formats.render(); maps.json 分類無 format 子key
    時預設 flex_general_card.py(通用卡片)。算繪失敗或 SUGGEST_FLEX_CARD=OFF
    回 None(下游降級純文字);
    各路徑都印 [reply-suggest]/[formats] 日志, 方便排查。
    """
    if not refs:
        return None
    if not config.SUGGEST_FLEX_CARD:
        print("[reply-suggest] formats: SUGGEST_FLEX_CARD=OFF, 跳過算繪")
        return None
    # 先找有明確 format 的 ref(例 flex_room_card.py); 沒有才取第一個有文字的
    # ref 用預設通用卡片 flex_general_card.py(maps.json 分類無 format 子key)。
    target = None
    for want_fmt in (True, False):
        for r in refs:
            if not isinstance(r, dict):
                continue
            text = str(r.get("text") or "").strip()
            if not text:
                continue
            fmt = str(r.get("format") or "").strip()
            if bool(fmt) == want_fmt:
                target = (r, text, fmt or "flex_general_card.py")
                break
        if target:
            break
    if not target:
        # ref 文檔空白(例 09/10 參考 md 尚未填內容)但有建議回覆:
        # 通用卡片 body 本來就是建議回覆, 不依賴參考內容 -> 用 reply 算繪。
        # (資料型格式如 flex_room_card 仍需 ref 內容, 不在此fallback。)
        r0 = refs[0] if refs and isinstance(refs[0], dict) else {}
        fmt0 = str(r0.get("format") or "").strip() or "flex_general_card.py"
        if fmt0 == "flex_general_card.py" and str(reply or "").strip():
            target = (r0, str(reply).strip(), fmt0)
            print("[reply-suggest] formats: 參考內容無文字, 改用建議回覆算繪通用卡片")
    if not target:
        print("[reply-suggest] formats: 參考內容皆無文字, 降級純文字")
        return None
    r, text, fmt = target
    # 通用卡片定位為「要回覆客人的內容」: body 用第二回的建議回覆;
    # (房況卡片等資料型格式仍用參考內容)。無建議回覆時退回參考內容。
    if fmt == "flex_general_card.py" and str(reply or "").strip():
        text = str(reply).strip()
    # 房況卡片(資料型): FLEX_ROOM_SUMMARY=ON 且有建議回覆時改用通用卡片,
    # body 用第二回建議回覆(與管理者收到的建議回覆同內容, 避免原始報告過長);
    # 無建議回覆時仍用參考內容算繪房況卡片。
    if (fmt == "flex_room_card.py" and config.FLEX_ROOM_SUMMARY
            and str(reply or "").strip()):
        fmt = "flex_general_card.py"
        text = str(reply).strip()
        print("[reply-suggest] formats: 房況卡片 -> 通用卡片(body=建議回覆, 與管理者同內容)")
    # 格式適配檢查(format_agent): 非通用 format 問模型回覆內容是否適用其定位;
    # 不適配/檢查失敗(失敗策略 B) -> 降級通用卡片(body=建議回覆)。
    if fmt != "flex_general_card.py" and config.FORMAT_FIT_AGENT:
        judge = str(reply or "").strip() or str(text).strip()
        fit, reason = format_fit_agent.format_fits(
            fmt, question=str(pending or "").strip(), reply=judge,
            timeout_s=config.FORMAT_FIT_AGENT_TIMEOUT_S)
        if fit is not True:
            label = "不適配" if fit is False else "檢查失敗"
            print(f"[reply-suggest] formats: {fmt} 適配檢查 {label}({reason}) -> 通用卡片")
            fmt = "flex_general_card.py"
            text = str(reply or "").strip() or str(text).strip()
    cat = str(r.get("category") or "")
    print(f"[reply-suggest] formats: {cat} format={fmt}, 參考內容 {len(text)} 字 -> 算繪中")
    # 訂房日期: 優先客人提問, 其次 agent 報告矩陣日期; 皆無 -> 今天
    _frc = formats.load("flex_room_card")
    checkin, checkout = (_frc.extract_stay_dates(pending) if _frc else ("", ""))
    if not checkin and _frc:
        for ar in refs or []:
            if isinstance(ar, dict) and ar.get("origin") == "agent":
                checkin, checkout = _frc.extract_stay_dates(ar.get("text"))
                if checkin:
                    break
    if not checkin:
        checkin = checkout = date.today().isoformat()
    print(f"[reply-suggest] formats: 訂房日期 from={checkin} to={checkout}")
    rkwargs = dict(guest_name=guest_name,
                   images=config.FLEX_IMAGE_URLS,
                   confirm_text=config.FLEX_CONFIRM_TEXT,
                   booking_urls=config.FLEX_BOOKING_URLS,
                   checkin=checkin, checkout=checkout,
                   hotel_name=hotel,
                   contact_urls=config.FLEX_CONTACT_URLS)
    # 訂單確認卡片: 把 agent 的結構化訂單資料傳給 format(其他 format 不收此 kwarg)
    if fmt == "flex_booking_confirm_card.py" and isinstance(r.get("order"), dict):
        rkwargs["order"] = r["order"]
    # 房間資訊輪播卡: 把 agent 的結構化房間資料(rooms/gallery_url/註記)傳給 format
    if fmt == "flex_room_info_card.py":
        if isinstance(r.get("rooms"), list):
            rkwargs["rooms"] = r["rooms"]
        if str(r.get("gallery_url") or "").strip():
            rkwargs["gallery_url"] = str(r["gallery_url"]).strip()
        if str(r.get("rooms_note") or "").strip():
            rkwargs["note"] = str(r["rooms_note"]).strip()
    # 房間照片輪播卡: 詳情頁照片清單 + 房名/詳情頁網址傳給 format
    if fmt == "flex_room_photos_card.py":
        if isinstance(r.get("room_photos"), list):
            rkwargs["room_photos"] = r["room_photos"]
        if str(r.get("room_name") or "").strip():
            rkwargs["room_name"] = str(r["room_name"]).strip()
        if str(r.get("detail_url") or "").strip():
            rkwargs["detail_url"] = str(r["detail_url"]).strip()
    # 民宿選擇卡: ask_kind 決定按鈕文字(vacancy=查詢X空房 / rooms=看X房間資訊)
    if fmt == "flex_hotel_choice_card.py" and str(r.get("ask_kind") or "").strip():
        rkwargs["ask_kind"] = str(r["ask_kind"]).strip()
    # 旅遊計畫書輪播卡: agent 的結構化計畫卡傳給 format(超限/結構不對回 None 降級)
    if fmt == "flex_travel_plan_card.py" and isinstance(r.get("plan_card"), dict):
        rkwargs["plan_card"] = r["plan_card"]
    # 行前通知卡: agent 的結構化通知卡傳給 format(結構不對回 None 降級)
    if fmt == "flex_travel_notice_card.py" and isinstance(r.get("notice_card"), dict):
        rkwargs["notice_card"] = r["notice_card"]
    msg = formats.render(fmt, text, **rkwargs)
    # 專屬格式算繪失敗(例參考文檔段結構改了認不出來) -> 降級通用卡片, 不再退純文字。
    if not msg and fmt != "flex_general_card.py":
        fb = str(reply or "").strip() or str(text).strip()
        if fb:
            print(f"[reply-suggest] formats: {fmt} 算繪失敗/內容認不出來 -> 降級 flex_general_card.py (body={len(fb)} 字)")
            msg = formats.render("flex_general_card.py", fb, **rkwargs)
    if not msg:
        head = text[:120].replace("\n", " ")
        print(f"[reply-suggest] formats: {fmt} 算繪失敗/內容認不出來, 降級純文字; 內容開頭: {head}")
        return None
    print(f"[reply-suggest] formats: {fmt} 算繪成功")
    return msg


def _parse_pairs(value):
    """從事件內容解析 {hotelname, name, content} 清單(去重, 保序)。

    content = 客人最新訊息(取事件 matches[].content, 同客人以最後一則為準);
    事件未帶 matches 時 content 為空字串(下游顯示 "(無)")。
    reply_token / user_id = 同客人的 LINE reply token 與 userId(透传给下游
    SuggestionReplyHandler 直接回覆用; 無則空字串)。
    """
    v = _decode(value)
    if not v:
        return []
    # matches: (hotelname, name) -> 最新訊息內容 + reply_token(依批次順序, 後者蓋前者)
    latest = {}
    for m in (v.get("matches") or []):
        if not isinstance(m, dict):
            continue
        h = str(m.get("hotelname") or "").strip()
        p = str(m.get("name") or "").strip()
        if h and p:
            latest[(h, p)] = {"content": str(m.get("content") or "").strip(),
                              "reply_token": str(m.get("reply_token") or "").strip(),
                              "user_id": str(m.get("user_id") or "").strip()}
    pairs = []
    seen = set()
    # 主來源: unreadFiles 檔名 {民宿}-{日期}-{客人}.json
    for fn in (v.get("unreadFiles") or []):
        m = _FILENAME_RE.match(str(fn))
        if not m:
            continue
        hotel, person = m.group(1), m.group(2)
        if (hotel, person) not in seen:
            seen.add((hotel, person))
            info = latest.get((hotel, person)) or {}
            pairs.append({"hotelname": hotel, "name": person,
                          "content": info.get("content", ""),
                          "reply_token": info.get("reply_token", ""),
                          "user_id": info.get("user_id", "")})
    # 備援: 事件若直接帶 line_user
    lu = v.get("line_user")
    if isinstance(lu, dict):
        hotel = (lu.get("hotelname") or "").strip()
        person = (lu.get("name") or "").strip()
        if hotel and person and (hotel, person) not in seen:
            seen.add((hotel, person))
            # 無 matches 時, 備援用頂層 message.reply_token。
            info = latest.get((hotel, person)) or {}
            rt = info.get("reply_token", "")
            if not rt:
                msg = v.get("message")
                if isinstance(msg, dict):
                    rt = str(msg.get("reply_token") or "").strip()
            uid = info.get("user_id", "") or str(lu.get("id") or "").strip()
            pairs.append({"hotelname": hotel, "name": person,
                          "content": info.get("content", ""),
                          "reply_token": rt,
                          "user_id": uid})
    return pairs


class MessageReceviedHandler(TopicHandler):
    """events-line-message-recevied: 解析客人 -> 產出建議回覆 -> 發布 events-line-reply-suggest。"""

    def __init__(self, producer, topics) -> None:
        super().__init__(producer, topics)
        self._batch = []    # 累積的 {hotelname, name, content} 清單(去重保序)
        self._due_at = 0

    def ingest(self, value, topic: str) -> None:
        pairs = _parse_pairs(value)
        if not pairs:
            return
        for p in pairs:
            if p not in self._batch:
                self._batch.append(p)
        self._due_at = int(time.time() * 1000) + config.SYNC_DEBOUNCE_MS

    def flush_due(self) -> None:
        if self._batch and int(time.time() * 1000) >= self._due_at:
            self._flush()

    def flush_all(self) -> None:
        if self._batch:
            self._flush()

    def _flush(self) -> None:
        batch = list(self._batch)
        self._batch = []
        mod = _load_suggest()
        if mod is None:
            print(f"[reply-suggest] 跳過(無法載入 chat_vllm_suggest): {len(batch)} 組")
            return
        anlz = _load_analysis()
        if anlz is None:
            print("[reply-suggest] 降級: 無法載入 chat_vllm_anlaysis, 第一回不分類(空分類)")
        chat_dir = config.DATA_DIR / "chat_history"
        results = []
        for item in batch:
            hotel, person = item["hotelname"], item["name"]
            content = item.get("content", "")
            try:
                result, classification, pending, refs = _two_round_suggest(
                    mod, anlz, hotel, person, content,
                    chat_dir=chat_dir, rag_dir=_RAG_DIR,
                    cls_path=config.CLASSIFICATION_MD,
                    line_user_id=item.get("user_id", ""),
                )
            except Exception as e:
                result = {"ok": False, "error": str(e)}
                classification, pending, refs = [], content, []
            ok = bool(result.get("parse_ok") or result.get("ok"))
            chat_file = result.get("chat_file") or result.get("source")
            results.append({
                "hotelname": hotel,
                "name": person,
                "content": content,
                "ok": ok,
                "reply": result.get("reply", ""),
                "classification": classification,
                "pending_question": pending,
                "basis": result.get("basis", []),
                "caveat": result.get("caveat"),
                "chat_file": chat_file,
                "reply_token": item.get("reply_token", ""),
                "user_id": item.get("user_id", ""),
                "error": result.get("error"),
                "booking": result.get("booking"),
                "deposit": result.get("deposit"),
                "report2": result.get("report2", ""),
                # references: 給 suggestion_reply_handler 辨識 agent 狀態(第 10 類)
                "references": refs,
                "flex": _build_flex(refs, person, pending, hotel, result.get("reply", "")),
            })
            cats = ", ".join(str(c.get("category")) for c in classification) or "(無分類)"
            print(f"[reply-suggest] {hotel}/{person} -> {chat_file} 分類=[{cats}] reply={'Y' if result.get('reply') else 'N'}")
        self._publish({
            "source": "LineChatEventHandle",
            "at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "count": len(results),
            "suggestions": results,
        })

    def _publish(self, payload: dict) -> None:
        """發布建議回覆到 events-line-reply-suggest。"""
        key = payload.get("at")
        self.producer.send(config.TOPIC_REPLY_OUT, key=key, value=json.dumps(payload, ensure_ascii=False))
        self.producer.flush()
        print(f"[publish] -> {config.TOPIC_REPLY_OUT}: count={payload['count']}")
