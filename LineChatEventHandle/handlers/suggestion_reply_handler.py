"""handlers/suggestion_reply_handler.py - events-line-reply-suggest 的處理程式。

收到 events-line-reply-suggest(MessageReceviedHandler 發布的建議回覆)後,
轉發給 LINE 管理者(review)：每組客人各發一則 LINE 訊息, 內容包含
  - 民宿名稱 / 客戶名稱
  - 客戶最新的訊息內容(suggestions[].content)
  - 分類得分最高的分類(suggestions[].classification, 無則顯示 (無分類))
  - 建議回覆的內容(suggestions[].reply)
每筆建議亦帶 suggestions[].reply_token(上游事件透传的 LINE reply token;
單次使用、會過期, 可用於 Messaging API 直接回覆客人)。

LINE 传送走 config.ALERT_LINE_PYTHON/ALERT_LINE_SCRIPT(send_line_app_message.py,
含 vLLM 截圖驗證), 收件人由 .env 的 ALERT_LINE_RECIPIENT 設定(未設定時跳過 LINE 通知)。
管理者通知拆成三則分別送出: (1) meta 資訊(回覆建議之前的欄位)、(2) 回覆建議內文、
(3) reply token 使用紀錄(直回客人/轉人工通知的成敗; 無紀錄則不送第三則)。
最高分類為第 12 類(其他不屬於上面11個分類)或無分類時走「人工處理」流程:
先用 reply token 通知客人「超出 AI 回覆範圍, 轉為人工處理」(不受 DEBUG 開關限制),
再通知管理者協助回覆(不受 ALERT_REPLY_SUGGEST_MGR 控制; 通道固定順序
Telegram -> Gmail -> LINE, 補位通道只在前面通道失敗時接手)。
每則事件在背景執行緒處理(LINE UI 操作數秒~數十秒, 不阻塞主迴圈);
同一事件內多位客人依序送出, 跨事件以鎖序列化(LINE 剪貼簿/焦點會互相搶)。
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime

import config
import formats
import reply_record
from handlers.base import TopicHandler
from handlers import email_notify, manager_notify, telegram_notify
# 單一欄位(最新訊息/建議回覆)在 LINE 訊息中的截斷長度。
_MAX_FIELD = 300

# 人工處理(第 11 類/無分類): 給客人的轉通知文字(經 reply token 送出)。
MANUAL_NOTICE_TEXT = ("您好！這個問題超出目前 AI 客服的回覆範圍，已轉為人工處理，"
                      "管理員會盡快回覆您，造成不便敬請見諒～")


def _build_manual_notice_flex(sug: dict) -> dict | None:
    """人工處理轉通知 -> flex_general_card.py 卡片(body = 轉通知文字)。

    SUGGEST_FLEX_CARD=OFF 或算繪失敗回 None(呼叫端降級純文字通知)。
    """
    if not config.SUGGEST_FLEX_CARD:
        return None
    flex = formats.render("flex_general_card", MANUAL_NOTICE_TEXT,
                          guest_name=str(sug.get("name") or "").strip(),
                          hotel_name=str(sug.get("hotelname") or "").strip(),
                          contact_urls=config.FLEX_CONTACT_URLS)
    if flex:
        print("[reply-suggest:manual] 轉通知 -> flex_general_card.py 算繪成功")
    else:
        print("[reply-suggest:manual] 轉通知 -> flex 算繪失敗, 降級純文字")
    return flex


def _build_booking_flex(sug: dict) -> dict | None:
    """訂房內容(狀態3 訂房成功第一則) -> flex_general_card 卡片。

    body = agent 定稿文字(逐日房/價 + 優惠列 + 合計);
    SUGGEST_FLEX_CARD=OFF 或算繪失敗回 None(呼叫端降級純文字)。
    """
    if not config.SUGGEST_FLEX_CARD:
        return None
    reply = str(sug.get("reply") or "").strip()
    if not reply:
        return None
    flex = formats.render("flex_general_card", reply,
                          guest_name=str(sug.get("name") or "").strip(),
                          hotel_name=str(sug.get("hotelname") or "").strip(),
                          contact_urls=config.FLEX_CONTACT_URLS)
    if flex:
        print("[reply-suggest:booking] 訂房內容 -> flex_general_card 算繪成功")
    else:
        print("[reply-suggest:booking] 訂房內容 -> 算繪失敗, 降級純文字")
    return flex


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


def _trunc(s, limit: int = _MAX_FIELD) -> str:
    s = str(s or "").strip()
    return s if len(s) <= limit else s[:limit] + "..."


def _top_classification(sug: dict):
    """classification([{category, score}, ...]) -> 得分最高的分類 (category, score)。

    score 非數字視為 -1(排最後); 無有效分類回 (None, None)。
    """
    items = [c for c in (sug.get("classification") or [])
             if isinstance(c, dict) and str(c.get("category") or "").strip()]
    if not items:
        return None, None

    def _sc(c):
        v = c.get("score")
        return v if isinstance(v, (int, float)) else -1

    best = max(items, key=_sc)
    v = best.get("score")
    return str(best.get("category")).strip(), (v if isinstance(v, (int, float)) else None)


def _is_unclassified(sug: dict) -> bool:
    """最高分類為第 12 類(其他不屬於上面11個分類)或完全無分類 -> True。

    這種問題模型沒有對應領域的參考內容, 走人工處理流程:
    reply token 通知客人轉人工 + LINE 通知管理者協助回覆。
    """
    top_cat, _score = _top_classification(sug)
    if not top_cat:
        return True
    return top_cat.startswith("12")


def _resolve_channel_token(hotelname: str) -> str:
    """依民宿名取 channel access token: 精確 -> 互相包含 -> 單一键 LINE_CHANNEL_ACCESS_TOKEN。"""
    tokens = config.LINE_CHANNEL_TOKENS or {}
    h = str(hotelname or "").strip()
    if h:
        tok = str(tokens.get(h) or "").strip()
        if tok:
            return tok
        for key, tok in tokens.items():
            k = str(key or "").strip()
            tok = str(tok or "").strip()
            if k and tok and (k in h or h in k):
                return tok
    return str(config.LINE_CHANNEL_ACCESS_TOKEN or "").strip()


_TRAVEL_STATE_LABEL = {
    "1": "狀態1 寫旅遊計畫書",
    "2": "狀態2 行前通知",
    "3": "狀態3 行程推薦(recommend)",
    "4": "狀態4 型錄(catalog)",
    "5": "狀態5 人工處理",
    "6": "狀態6 機票資訊",
    "7": "狀態7 船票資訊",
    "8": "狀態8 租車資訊",
}


def _travel_agent_line(sug: dict, top_cat: str) -> str:
    """第 10 類 -> travel_agent 執行狀態列 (管理者通知用); 非第 10 類回空."""
    if not str(top_cat or "").strip().startswith("10."):
        return ""
    for r in (sug.get("references") or []):
        if not isinstance(r, dict):
            continue
        if str(r.get("agent") or "").strip() != "travel_agent":
            continue
        st = str(r.get("agent_state") or "").strip()
        label = _TRAVEL_STATE_LABEL.get(st, "狀態 " + st if st else "")
        if st == "3":
            mode = str(r.get("mode") or "").strip()
            if mode == "recommend":
                label = "狀態3 行程推薦(recommend)"
            elif mode == "catalog":
                label = "狀態3 型錄(catalog)"
        return "travel_agent: " + (label or "(無狀態資訊)")
    return "travel_agent: (無 agent 狀態資訊)"

def _meta_lines(sug: dict, header: str, notice_line: str = "") -> tuple:
    """meta 欄位(回覆建議之前): header/民宿/客戶/最新訊息/最高分類(+轉通知狀態)。"""
    hotel = str(sug.get("hotelname") or "").strip() or "?"
    person = str(sug.get("name") or "").strip() or "?"
    content = _trunc(sug.get("content")) or "(無)"
    top_cat, top_score = _top_classification(sug)
    if top_cat:
        top_line = "最高分類: " + top_cat + (f" ({top_score}分)" if top_score is not None else "")
    else:
        top_line = "最高分類: (無分類)"
    lines = [header, f"民宿名稱: {hotel}", f"客戶名稱: {person}",
             f"客戶最新訊息: {content}", top_line]
    travel_line = _travel_agent_line(sug, top_cat or "")
    if travel_line:
        lines.append(travel_line)
    if notice_line:
        lines.append(notice_line)
    return lines


def _reply_or_fail(sug: dict) -> str:
    reply = _trunc(sug.get("reply"))
    if not reply:
        err = str(sug.get("error") or "").strip()
        reply = "(產出失敗" + (f": {err}" if err else "") + ")"
    return reply


def build_line_message_parts(sug: dict) -> tuple:
    """一組建議回覆 -> (meta, reply, extra) 三段(供 LINE 三則分送)。

    meta: 回覆建議之前的資訊列; reply: 建議回覆內文; extra: reply token 直回紀錄
    (由呼叫端設定, 這裡回空字串)。
    """
    meta = "\n".join(_meta_lines(sug, "[LINE 回覆建議]"))
    return meta, _reply_or_fail(sug), ""


def build_line_message(sug: dict) -> str:
    """一組建議回覆 -> LINE 訊息本文(純函數, 供測試/日志)。"""
    meta, reply, _extra = build_line_message_parts(sug)
    return meta + "\n建議回覆: " + reply


def build_manual_line_message_parts(sug: dict, notice_ok: bool) -> tuple:
    """一組「人工處理」建議 -> (meta, reply, extra) 三段。

    extra: reply token 轉人工通知的成敗紀錄(第三則)。
    """
    if notice_ok:
        notice_line = "客人已收到: 超出 AI 回覆範圍, 轉為人工處理"
        extra = "(已用 reply token 通知客人轉人工)"
    else:
        notice_line = "轉人工通知客人失敗(reply token 失效或未帶), 請尽速主動回覆"
        extra = "(轉人工通知客人失敗: reply token 失效或過期, 請尽速主動回覆)"
    meta = "\n".join(_meta_lines(sug, "[LINE 人工處理]", notice_line) + ["請協助回覆客人"])
    # 人工處理的 AI 建議僅供參考: 無回覆時保持空(呼叫端不送第二則)。
    return meta, _trunc(sug.get("reply")), extra


def build_manual_line_message(sug: dict, notice_ok: bool) -> str:
    """一組「人工處理」建議 -> 管理者 LINE 訊息本文(純函數, 供測試/日志)。"""
    meta, reply, _extra = build_manual_line_message_parts(sug, notice_ok)
    if reply:
        return meta + "\nAI 建議(供參考): " + reply
    return meta


class SuggestionReplyHandler(TopicHandler):
    """events-line-reply-suggest: 建議回覆 -> LINE 通知管理者 review。"""

    def __init__(self, producer, topics) -> None:
        super().__init__(producer, topics)
        # LINE 送出序列化鎖: 剪貼簿/前景焦點共用, 同時跑兩支會互相打斷。
        self._send_lock = threading.Lock()
        self._direct_via = None  # 最近一次直接回覆客人的方式: "token" / "push" / None

    def ingest(self, value, topic: str) -> None:
        ev = _decode(value)
        if ev is None:
            print(f"[reply-suggest] {datetime.now().astimezone().isoformat(timespec='seconds')} "
                  f"收到無法解析的事件: {value!r}")
            return
        sugs = [s for s in (ev.get("suggestions") or []) if isinstance(s, dict)]
        if not sugs:
            print(f"[reply-suggest] 無建議回覆, 跳過: {json.dumps(ev, ensure_ascii=False)[:200]}")
            return
        print(f"[reply-suggest] 收到 {topic}: {len(sugs)} 組建議")
        threading.Thread(target=self._process, args=(sugs,), daemon=True,
                         name="reply-suggest").start()

    def flush_due(self) -> None:
        pass  # 無合併窗口(每則事件獨立處理)

    def flush_all(self) -> None:
        pass  # 無累積狀態(背景執行緒自行收尾)

    def _process(self, sugs: list[dict]) -> None:
        """逐組客人處理(跨事件由 _send_lock 序列化)。

        最高分類第 12 類/無分類 -> 人工處理(_process_manual): 通知客人轉人工 + 管理者協助回覆。
        其餘分類(1~11 類): DEBUG_SEND_ONLY_SPECIALUSER=OFF 用 reply token 直接回覆所有客人;
        =ON 只直接回覆 user_id == DEBUG_SEND_ONLY_USER_ID 的客人(成敗皆續行)。
        建議回覆是否另傳通知給管理者, 由 ALERT_REPLY_SUGGEST_MGR 獨立控制(預設 ON)。
        """
        for sug in sugs:
            if _is_unclassified(sug):
                self._process_manual(sug)
                continue
            direct = self._try_direct_reply(sug)
            if not config.ALERT_REPLY_SUGGEST_MGR:
                continue
            meta, reply, extra = build_line_message_parts(sug)
            if direct:
                extra = ("(已用 reply token 直接回覆客人)"
                         if getattr(self, "_direct_via", "token") == "token"
                         else "(reply token 失效, 已用 push 補送給客人)")
            parts = [meta, reply] + ([extra] if str(extra or "").strip() else [])
            print(f"[reply-suggest] 管理者通知 (Telegram -> Gmail -> LINE):\n"
                  f"{meta}\n建議回覆: {reply}" + (f"\n{extra}" if extra else ""))
            # 三則分送: meta / 建議回覆內文 / reply token 紀錄(無紀錄不送第三則)。
            with self._send_lock:
                self._send_manager_alert(
                    parts, subject=f"[回覆建議] {sug.get('hotelname') or '?'}/{sug.get('name') or '?'}")

    def _process_manual(self, sug: dict) -> None:
        """人工處理流程: 1) reply token 通知客人「轉為人工處理」; 2) 通知管理者協助回覆。

        管理者通知是人工流程的核心, 不受 ALERT_REPLY_SUGGEST_MGR 開關控制。
        通道固定順序 Telegram -> Gmail -> LINE; 補位通道只在前面通道失敗時接手。
        """
        print(f"[reply-suggest] 最高分類為第 12 類/無分類 -> 人工處理: "
              f"{sug.get('hotelname') or '?'}/{sug.get('name') or '?'}")
        notice_ok = self._send_manual_notice(sug)
        if not manager_notify.any_channel_ready():
            print("[reply-suggest] Telegram/Gmail/LINE 都未設定, 跳過人工處理管理者通知。")
            return
        meta, reply, extra = build_manual_line_message_parts(sug, notice_ok)
        print(f"[reply-suggest] 人工處理管理者通知 (Telegram -> Gmail -> LINE): {meta}"
              + (f"\nAI 建議: {reply}" if reply else "") + f"\n{extra}")
        # 三則分送: meta / AI 建議內文 / reply token 轉通知紀錄。
        with self._send_lock:
            self._send_manager_alert([meta, reply, extra],
                                     subject=f"[人工處理] {sug.get('hotelname') or '?'}/{sug.get('name') or '?'}")

    def _send_manager_alert(self, parts: list, *, subject: str) -> None:
        """管理者通知固定順序 Telegram -> Gmail -> LINE 派送(補位只在失敗時接手)。"""
        channel = manager_notify.send_manager_alert(parts, subject=subject,
                                                    line_sender=self._send_line)
        if not channel:
            print("[reply-suggest] 管理者通知: 所有通道失敗或未設定, 通知遺失。")

    def _record_replies(self, sug: dict | None, sent: list) -> None:
        """回覆成功: 把實際送出的訊息附加進 chat_history 聊天紀錄(fail-soft)。

        Flex 卡片按 LINE WEB 記錄格式展平; 寫入後發布 events-line-synced,
        LineChatWebNet 網頁 5 秒內自動重載。詳見 reply_record.py。
        失敗只印 log, 永不影響對客人的回覆。
        """
        if sug is None or not config.AI_REPLY_RECORD:
            return
        try:
            n = reply_record.record_suggestion_reply(sug, sent, producer=self.producer)
            if n:
                print(f"[reply-record] 已寫入聊天紀錄 {n} 則: "
                      f"{sug.get('hotelname') or '?'}/{sug.get('name') or '?'}")
        except Exception as e:
            print(f"[reply-record] 寫入聊天紀錄失敗(不影響回覆): {e}")

    def _send_manual_notice(self, sug: dict) -> bool:
        """人工處理第一步: 用 reply token 通知客人「超出 AI 回覆範圍, 轉為人工處理」。

        與 debug 直回不同, 不受 DEBUG_SEND_ONLY_SPECIALUSER 限制(正式環境的客人也通知);
        成敗回傳給呼叫端記註到管理者通知(失敗 -> 管理者訊息改請尽速主動回覆)。
        """
        rt = str(sug.get("reply_token") or "").strip()
        hotel = str(sug.get("hotelname") or "")
        uid = str(sug.get("user_id") or "").strip()
        ok = False
        if rt:
            flex = _build_manual_notice_flex(sug)
            kwargs = {"flex": flex} if flex else {}
            ok = self._reply_via_token(rt, MANUAL_NOTICE_TEXT, hotel, sug=sug, **kwargs)
        if not ok and uid:
            # reply token 未帶/失效 -> push 補送轉人工通知(同一 channel token)。
            flex = _build_manual_notice_flex(sug)
            fl = flex if (flex and config.SUGGEST_FLEX_CARD) else None
            msgs = ([{"type": "flex",
                      "altText": str(fl.get("altText") or "轉為人工處理"),
                      "contents": fl.get("contents") or {}}] if fl
                    else [{"type": "text", "text": MANUAL_NOTICE_TEXT}])
            ok = self._post_push(_resolve_channel_token(hotel), uid, msgs, sug=sug)
        print(f"[reply-suggest:manual] 轉人工通知客人 -> {hotel or '?'}/{sug.get('name') or '?'}: "
              f"{'成功' if ok else '失敗'}")
        return ok

    def _try_direct_reply(self, sug: dict) -> bool:
        """AI 直接回覆客人: OFF 回覆所有客人; ON 只回覆 user_id == DEBUG_SEND_ONLY_USER_ID。

        成功用 reply token 回覆時回 True(呼叫端於管理者通知加註)。
        """
        uid = str(sug.get("user_id") or "").strip()
        if config.debug_send_only_enabled() and (
                not uid or uid != config.DEBUG_SEND_ONLY_USER_ID):
            return False
        reply = str(sug.get("reply") or "").strip()
        if not reply:
            print("[reply-suggest] 直接回覆: 建議回覆為空, 降級回管理者通知")
            return False
        rt = str(sug.get("reply_token") or "").strip()
        flex = sug.get("flex") if isinstance(sug.get("flex"), dict) else None
        kwargs = {"flex": flex} if flex else {}
        # 狀態3 訂房成功: 第一則訂房內容(flex_general_card 卡片, 失敗退純文字)
        # + 第二則訂金與匯款**純文字**(report2): LINE Flex 文字不支援選取複製,
        # 純文字長按即可複製帳號(2026-12-28 決策)。
        b = sug.get("booking")
        if isinstance(b, dict) and b.get("ok"):
            bflex = _build_booking_flex(sug)
            msg1 = ({"type": "flex",
                     "altText": str(bflex.get("altText") or "訂房內容"),
                     "contents": bflex.get("contents") or {}}
                    if bflex else {"type": "text", "text": reply})
            extra = []
            r2 = str(sug.get("report2") or "").strip()
            if r2:
                extra.append({"type": "text", "text": r2})
            kwargs["messages"] = [msg1] + extra
        hotel = str(sug.get("hotelname") or "")
        if self._reply_via_token(rt, reply, hotel, sug=sug, **kwargs):
            self._direct_via = "token"
            print(f"[reply-suggest] 直接回覆 -> {uid or '(無 user_id)'}: 已用 reply token 回覆客人")
            return True
        print(f"[reply-suggest] 直接回覆 -> {uid or '(無 user_id)'}: reply token 回覆失敗"
              + (" -> 嘗試 push 補送" if uid else ", 降級回管理者通知"))
        if uid:
            push_msgs = kwargs.get("messages")
            if not push_msgs:
                fl = kwargs.get("flex") if config.SUGGEST_FLEX_CARD else None
                push_msgs = ([{"type": "flex",
                               "altText": str(fl.get("altText") or ""),
                               "contents": fl.get("contents") or {}}] if fl
                             else [{"type": "text", "text": reply}])
            if self._post_push(_resolve_channel_token(hotel), uid, push_msgs, sug=sug):
                self._direct_via = "push"
                print(f"[reply-suggest] 直接回覆 -> {uid}: push 補送成功")
                return True
            print("[reply-suggest] push 補送也失敗, 降級回管理者通知")
        self._direct_via = None
        return False

    def _reply_via_token(self, reply_token: str, text: str, hotelname: str = "",
                         flex: dict | None = None,
                         messages: list | None = None,
                         sug: dict | None = None) -> bool:
        """打 LINE Messaging API reply 端點回覆客人(token 依民宿名取用); 2xx 回 True。

        messages(多則訊息陣列, 例訂房成功 [訂房內容, 訂金卡片])存在時優先整組送出;
        失敗降級純文字。flex(上游 flex_room_card 產的 Flex 訊息 dict)存在且
        SUGGEST_FLEX_CARD ON 時先以 Flex 卡片送出; 失敗降級改純文字重試一次。
        """
        token = _resolve_channel_token(hotelname)
        if not token:
            print(f"[reply-suggest] {hotelname or '(未指定民宿)'} 的 channel access token 未設定, 無法直接回覆")
            return False
        if not reply_token:
            print("[reply-suggest] 無 reply_token(事件未帶或已失效), 無法直接回覆")
            return False
        if messages:
            if self._post_reply(token, reply_token, messages):
                self._record_replies(sug, messages)
                print(f"[reply-suggest] 已用 {len(messages)} 則訊息直接回覆客人")
                return True
            print("[reply-suggest] 多則訊息送出失敗, 降級純文字重試")
        if flex and config.SUGGEST_FLEX_CARD:
            flex_msg = {"type": "flex",
                        "altText": str(flex.get("altText") or "房型房況與價格"),
                        "contents": flex.get("contents") or {}}
            if self._post_reply(token, reply_token, [flex_msg]):
                self._record_replies(sug, [flex_msg])
                print("[reply-suggest] 已用 Flex 卡片直接回覆客人")
                return True
            print("[reply-suggest] Flex 卡片送出失敗, 改用純文字重試")
        sent = [{"type": "text", "text": text}]
        ok = self._post_reply(token, reply_token, sent)
        if ok:
            self._record_replies(sug, sent)
        return ok

    def _post_reply(self, token: str, reply_token: str, messages: list) -> bool:
        """送 messages 到 reply 端點; 2xx 回 True。"""
        payload = json.dumps(
            {"replyToken": reply_token, "messages": messages},
            ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            config.LINE_REPLY_API_URL, data=payload, method="POST",
            headers={"Content-Type": "application/json",
                     "Authorization": "Bearer " + token})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                code = getattr(resp, "status", 200)
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")[:300]
            except Exception:
                pass
            print(f"[reply-suggest] reply HTTP {exc.code}: {detail}")
            return False
        except Exception as e:
            print(f"[reply-suggest] reply 例外: {e}")
            return False
        if 200 <= code < 300:
            return True
        print(f"[reply-suggest] reply 非 2xx: HTTP {code}")
        return False

    def _post_push(self, token: str, user_id: str, messages: list, sug: dict | None = None) -> bool:
        """用 LINE push 端點送 messages(reply token 失效時的補送通道); 2xx 回 True。"""
        if not token or not user_id or not messages:
            print(f"[reply-suggest] push 略過守衛: token={bool(token)} uid={bool(user_id)} msgs={bool(messages)}")
            return False
        payload = json.dumps(
            {"to": user_id, "messages": messages},
            ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            config.LINE_PUSH_API_URL, data=payload, method="POST",
            headers={"Content-Type": "application/json",
                     "Authorization": "Bearer " + token})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                code = getattr(resp, "status", 200)
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")[:300]
            except Exception:
                pass
            print(f"[reply-suggest] push HTTP {exc.code}: {detail}")
            return False
        except Exception as e:
            print(f"[reply-suggest] push 例外: {e}")
            return False
        if 200 <= code < 300:
            self._record_replies(sug, messages)
            print(f"[reply-suggest] push 成功 -> {user_id}")
            return True
        print(f"[reply-suggest] push 非 2xx: HTTP {code}")
        return False

    def _send_line(self, text: str) -> int | None:
        """LINE desktop app 傳送(send_line_app_message.py; 含 vLLM 截圖驗證)。

        回傳送出 rc(0=成功); 腳本/venv 不存在或逾時回 None。
        rc 1/4/5/7 = 送出前崩潰或失敗(訊息必未送出), 10 秒後自動重試一次;
        rc 6 = 已送出但截圖驗證不符, 不重試(避免重複傳送)。
        """
        py, script = config.ALERT_LINE_PYTHON, config.ALERT_LINE_SCRIPT
        if not (os.path.exists(py) and os.path.exists(script)):
            print(f"[reply-suggest] 找不到 LINE 通知腳本/venv, 跳過: {script}")
            return None
        log_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs")
        os.makedirs(log_dir, exist_ok=True)
        shot = os.path.join(log_dir, f"reply_suggest_{datetime.now():%Y%m%d_%H%M%S}.png")
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        for attempt in (1, 2):
            print(f"[reply-suggest] LINE 送出中 -> {config.ALERT_LINE_RECIPIENT} (第 {attempt} 次) ...")
            try:
                r = subprocess.run([py, script, config.ALERT_LINE_RECIPIENT, text, "--out", shot],
                                   capture_output=True, timeout=config.ALERT_LINE_TIMEOUT_S, env=env)
            except subprocess.TimeoutExpired:
                print(f"[reply-suggest] LINE 送出逾時 ({config.ALERT_LINE_TIMEOUT_S}s)。")
                return None
            for ln in (r.stdout or b"").decode("utf-8", "replace").splitlines():
                print(f"[reply-suggest:line] {ln}")
            for ln in (r.stderr or b"").decode("utf-8", "replace").splitlines():
                print(f"[reply-suggest:line:err] {ln}")
            rc = r.returncode
            print(f"[reply-suggest] LINE 送出完成 rc={rc} (截圖: {shot})")
            if rc in (1, 4, 5, 7) and attempt < 2:
                print("[reply-suggest] 訊息未送出, 10 秒後重試 ...")
                time.sleep(10)
                continue
            return rc
        return None
