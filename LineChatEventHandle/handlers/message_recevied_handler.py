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
from datetime import datetime
from pathlib import Path

import config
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


def _two_round_suggest(mod, anlz, hotel, person, content, *, chat_dir, rag_dir, cls_path):
    """兩回模型呼叫產出建議回覆。

    第一回: chat_vllm_anlaysis.analyze_chat_file 問題分類;
            再用 mod.collect_references 依分類挑參考內容
            (question_class_rag/reference 文檔或 agent service)。
    第二回: mod.suggest_reply 帶入分類 + 分類內容(refs) + pending_question
            (客人最新訊息; 無則用第一回分析的 pending_question)。

    回傳 (result, classification, pending_question); 找不到歷史檔時 result ok=False。
    """
    chat_path = mod.resolve_chat_path_by_person(hotel, person, chat_dir=chat_dir)
    if chat_path is None:
        return {"ok": False, "error": "找不到對應的聊天紀錄檔"}, [], content
    analysis = None
    classification = []
    pending = content
    if anlz is not None and Path(cls_path).is_file():
        # 第一回: 問題分類(analyze 同時存 debug 檔)
        analysis, _atext, _ausage = anlz.analyze_chat_file(
            str(chat_path), str(cls_path), chat_dir=str(chat_dir), save_debug=True,
        )
        classification = analysis.get("classification") or []
        if not pending:
            pending = analysis.get("pending_question") or ""
    else:
        print(f"[reply-suggest] {hotel}/{person} 第一回跳過(分類模組或分類檔缺: {cls_path}), 以空分類繼續")
    # 分類 -> 參考內容(question_class_rag/reference 或 agent)
    refs = mod.collect_references(
        classification, rag_dir=rag_dir,
        pending_question=pending,
        summary=(analysis or {}).get("summary"),
    )
    # 第二回: 分類 + 分類內容 + 待回覆問題 -> 建議回覆
    result, _text, _usage = mod.suggest_reply(
        chat_path, chat_dir=chat_dir, rag_dir=rag_dir,
        classification=classification, refs=refs,
        pending_question=pending,
        final_status=(analysis or {}).get("final_status"),
        summary=(analysis or {}).get("summary"),
        save_debug=True,
    )
    return result, classification, pending


def _parse_pairs(value):
    """從事件內容解析 {hotelname, name, content} 清單(去重, 保序)。

    content = 客人最新訊息(取事件 matches[].content, 同客人以最後一則為準);
    事件未帶 matches 時 content 為空字串(下游顯示 "(無)")。
    reply_token / user_id = 同客人的 LINE reply token 與 userId(透传给下游
    SuggestionReplyHandler 直接回覆用; 無则空字串)。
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
                result, classification, pending = _two_round_suggest(
                    mod, anlz, hotel, person, content,
                    chat_dir=chat_dir, rag_dir=_RAG_DIR,
                    cls_path=config.CLASSIFICATION_MD,
                )
            except Exception as e:
                result = {"ok": False, "error": str(e)}
                classification, pending = [], content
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
