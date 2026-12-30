# LineChatEventHandle

Kafka 觸發器: 訂閱 Kafka topic `events-line-message`, 收到訊息後在合併窗口內把同 topic 的
後續訊息合併, **只觸發一次** LineChatActions 的同步(`runSyncFlow`); 完成後發布到
`events-line-synced`, 內容含「同步完成時間」與「同步處理時間」。

本專案不直接跑 Playwright, 而是走 LineChatActions 現成的 HTTP 端點 `POST /sync` + 輪詢
`GET /sync/status`, 以复用其串行佇列 / 長駐 Chrome / 逾時保護(避免與送訊搶同一份 chrome_profile)。

## 設定

設定一律讀 `LineChatEventHandle/.env`(見 `.env.example`)。關鍵項目:

- `KAFKA_BROKERS` = `remote.travel-penghu.com.tw:29092`
- `KAFKA_TOPIC_IN` = `events-line-message`, `KAFKA_TOPIC_OUT` = `events-line-synced`
- `ACTIONS_BASE_URL` = LineChatActions 位址(對應其 `ACTIONS_HOST`/`ACTIONS_PORT`, 預設 `http://127.0.0.1:8202`)
- `SYNC_DEBOUNCE_MS` 合併窗口 / `SYNC_MAX_BATCH_MS` 合併上限
- 遠端 broker 需認證時設 `KAFKA_SSL` / `KAFKA_SASL_MECHANISM` / `KAFKA_SASL_USERNAME` / `KAFKA_SASL_PASSWORD`

## 執行

```powershell
cd LineChatEventHandle
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe main.py
```

需先讓 LineChatActions 服務在 `ACTIONS_BASE_URL` 上運行(由根目錄 `Start-LineChat.ps1` 啟動)。

## 輸出訊息(events-line-synced)

```json
{
  "source": "LineChatEventHandle",
  "ok": true,
  "syncedAt": "2026-10-15T12:34:56+08:00",
  "startedAt": "...", "finishedAt": "...",
  "startedAtMs": 1760000000000, "finishedAtMs": 1760000123000,
  "durationMs": 123000,
  "triggerCount": 5,
  "summary": { "dateline": "...", "changed": 3, "fill": {...} }
}
```

失敗時發 `ok:false` 並附 `error`。

## line_user_map(userId 對照表累積)

`LineMessageHandler._flush` 每批把 `events-line-message` 事件的 `line_user`
(id/name/hotelname) 累積寫入 `Line-Data/line_user_map/line_user_map.json`(比對未讀
不中也記, 身分以 kafka 為準), 供下游用「民宿+顯示名」解析 userId(建單寫入 mgr
Demand.LineUserId、聊天頁需求單面板反查)。模組: `line_user_map.py`; 只有本專案會寫,
其他程序只讀。路徑可用 `LINE_CHAT_LINE_USER_MAP_DIR` 覆蓋。

## EPC 告警處理(EpcAlertHandler)

訂閱 `events-epc-alert` 與 `events-epc-watch-status`(見 `.env` 的
`KAFKA_TOPIC_EPC_ALERT` / `KAFKA_TOPIC_EPC_WATCH_STATUS`):

- `manual_action_required`(超賣/房型比不到/建單失敗等, 由 ExpediaSync 的 insert 腳本
  或 ExpediaHandler 發出) -> 1) 用 LINE desktop app 通知管理者(`ALERT_LINE_RECIPIENT`,
  由 `.env` 設定, 走 LineChatActions 的 `send_line_app_message.py`; 未設定則跳過 LINE 通知); 2) 建 mgr125
  「待處理需求單」(`ALERT_PENDING_SLIP=1`, `mgr_demand_insert.py --no-rooms`)當人工
  工作清單, 備註含 EPC 確認號, 可用 `/demand/listkeyword?keyword=EPC{確認號}` 搜尋。
- `session_expired` / `watch_error`(watcher 運維) -> 只 LINE 通知。

兩個動作都在背景執行緒(不阻塞主迴圈), 輸出以 `[epc-alert]` 前綴印在
`logs/event_handle.log`; LINE 截圖存 `logs/epc_alert_*.png`。

```powershell
# 手動发一則測試告警(在 LineChatEventHandle 目錄, 需 EventHandle 執行中)
.\.venv\Scripts\python.exe -c "import json; from kafka import KafkaProducer; p=KafkaProducer(bootstrap_servers=['192.168.1.83:29092'], value_serializer=lambda v: json.dumps(v, ensure_ascii=False).encode('utf-8')); p.send('events-epc-alert', key=b'999900999', value={'event':'manual_action_required','source':'manual-test','kind':'overbooking','htid':'21192239','property':'藍海天晴','confirmation_number':'999900999','guest':'測試 客人','checkin':'2027-03-01','checkout':'2027-03-02','room':'Standard Double Room','detail':['手動測試'],'detected_at':'manual'}); p.flush(); p.close()"
```


## 回覆建議通知(SuggestionReplyHandler)

訂閱 `events-line-reply-suggest`(MessageReceviedHandler 依客人歷史紀錄產出的建議回覆),
每組客人各發一則 LINE 訊息給管理者 review(收件人 `ALERT_LINE_RECIPIENT` 由 `.env` 設定,
未設定則跳過 LINE 通知; 走 LineChatActions 的 `send_line_app_message.py`, 含 vLLM 截圖驗證)。
訊息內容: 民宿名稱 / 客戶名稱 / 客戶最新訊息(`content`, 由 MessageReceviedHandler
自 `events-line-message-recevied` 的 matches 带入) / 建議回覆(`reply`)。

貼圖/媒體訊息(上游事件 `message.content` 空、只帶 reply_token): `LineMessageHandler`
不丟棄, 以「空 content + reply_token」推定為貼圖/媒體(`media` 旗標), 照走未讀比對與
pending 寫入; 管理者通知的「客戶最新訊息」與第二回 `pending_question` 以標籤
`[貼圖/媒體]`(`config.MEDIA_PENDING_LABEL`)呈現, 讓模型搭配最近聊天脈絡判斷
(例如一個問號貼圖可能代表對上一則回覆存疑)。同步後貼圖語意回填 `sticker_info`,
模型直接讀媒體列與語意; 歷史檔最後一則客人訊息已是媒體列時不再附加文字列。

step0 貼圖短路(`config.STICKER_SIMPLE_REPLY`, 可用同名環境變數覆寫): 第一回分類前
先檢查 — pending 是貼圖/媒體且歷史檔最後一則就是該媒體列(語意已回填 `sticker_info`),
語意為單純正向(感謝/讚美/道別等, 無疑問/存疑关键词)時, 直接簡短回覆
「感謝你的詢問, 若還有其他問題的話,別客氣喔」(分類記為 11. 聊天貼圖回覆),
不進問題分類/參考內容/第二回; 語意疑問/存疑或無法判斷才進分類流程。

每則事件在背景執行緒處理, 同一事件內多位客人依序送出, 跨事件以鎖序列化
(LINE 剪貼簿/焦点共用); 輸出以 `[reply-suggest]` 前綴印在 `logs/event_handle.log`,
LINE 截圖存 `logs/reply_suggest_*.png`。

AI 直回客人(`DEBUG_SEND_ONLY_SPECIALUSER=OFF` 回覆所有客人;
`=ON` 只回覆 `DEBUG_SEND_ONLY_USER_ID` 特殊使用者)時,
開關可於執行期由網頁切換(LineChatWebNet「LINE 聊天紀錄」頁 →「同步聊天紀錄」右側
「AI 自動回覆」toggle -> LineChatAPI `/api/debug/reply-mode` -> 寫入
`Line-Data/debug_send_only.json`, 本服務主迴圈每輪重載, 不用重啟;
檔案不存在時沿用 .env/預設 ON):
訊息格式由 `maps.json` 分類的 `format` 子key 決定(例
`"1. 線上訂房": {"agent": "room_agent", "ref": "...", "format": "flex_room_card.py"}`):
格式程式統一放在 `formats/` 目錄, 各自實作 `render(text, ...) -> LINE 訊息 dict`。
算繪前統一經 `formats.clean_display_text` 清理: 模型雙重 escaping 的字面 \\n/\\t 符號
轉真實換行/縮排、3+ 連續換行收斂為 2; 第二回 `normalize_suggest` 亦先清一次(reply/caveat)。
`SUGGEST_FLEX_CARD=ON` 時 `flex_room_card.py` 把 room_agent 空房報告算繪成
**Flex carousel 卡片**直回(每民宿一個 bubble: 民宿名/房況/房型價格列 +
「確認空房」按鈕, 按鈕為 message action 走正常 webhook);
無 format、算繪失敗或卡片送出失敗都自動降級純文字。
算繪前另有**格式適配檢查**(`FORMAT_FIT_AGENT`, 預設 ON): 非通用格式(位置卡/房況卡)
問模型「建議回覆的主體內容是否適用該格式定位」(判準在 `formats/fit_rules.py`);
不適配、檢查失敗或逾時 -> 降級通用卡片(body=建議回覆)。例: 接送服務問題分到第 5 類,
但回覆主體是接送而非位置 -> 不套位置卡, 改通用卡片。
線上訂房**狀態3 訂房成功**(booking.ok): 建議回覆直接用 agent 定稿文字
(訂房內容: 逐日房/價 + 優惠列 + 合計, 不被第二回模型改寫), 直回客人時湊**兩則訊息**:
第一則訂房內容 `flex_general_card.py` 卡片(body=agent 定稿文字, 算繪失敗降級純文字)
+ 第二則訂金與匯款 **純文字訊息**(`report2`: 訂金/期限/帳號/通知提示)。
第二則用純文字的原因: LINE Flex 卡片文字不支援選取複製(Flex schema 也無
`copyable` 欄位, 2026-12-28 實測 400 unknown field), 純文字訊息長按即可複製匯款帳號;
匯款 QR code 圖待提供後以獨立圖片訊息補送。部分成功/轉人工不帶訂金訊息。
**push 補送**: reply token 失效/未帶而直回失敗時, 若有 user_id 改用 LINE push 端點
(`LINE_PUSH_API_URL`, 同一 channel access token)補送同一組訊息; 管理者通知會標註
「reply token 失效, 已用 push 補送給客人」。
`FLEX_ROOM_SUMMARY=ON`(預設)且有第二回建議回覆時, 房況卡片改用**通用卡片**
以建議回覆作 body(與管理者收到的建議回覆同內容, 避免原始報告過長),
footer 有訂房網址的民宿會多一個「線上訂房」uri 按鈕(帶入住/離開日期);
`FLEX_ROOM_SUMMARY=OFF` 或無建議回覆時仍用 room_agent 原始報告算繪房況卡片。
第 5 類(民宿介紹與民宿位置與交通停車與接駁服務)的 format 為 `flex_position_card.py`: 把參考文檔
`05-民宿介紹與民宿位置與交通停車與接駁服務.md` 算繪成**位置輪播卡片**(左右滑動檢視三家民宿,
第 1 頁 = 當下聊天的民宿, 其餘維持文件順序; 每頁 = 外觀照 hero(取自
flex_images.json) + 民宿名稱 + 地址/位置簡介(截斷 72 字) + 「Google 導航」
uri 按鈕; 文檔無 google 位置時以地址包 Google Maps 搜尋網址; 解析不到
任何民宿段回 None 降級純文字)。
bubble 頭圖可选: 環境變數 `LINE_FLEX_IMAGE_URLS` 或同目錄 `flex_images.json`
(`{民宿名: 圖片URL}`, 已 gitignore); 未設定時用色塊標頭。
「確認訂房」按鈕: `LINE_FLEX_BOOKING_URLS` 或同目錄 `flex_booking_urls.json`
(`{民宿名: 訂房網址}`, 已 gitignore; 比對 精確->互相包含)有設定的民宿,
按鈕為 uri action 直接開訂房頁; 無設定的民宿退回 message action「確認空房」。

人工處理(最高分類第 12 類/無分類): 不直回 AI 建議回覆, 改走兩步流程 —
先用 reply token 通知客人「超出 AI 回覆範圍, 轉為人工處理」(不受 DEBUG 開關限制,
正式環境的客人也會收到; reply token 失效/未帶時以 LINE push 端點補送), 再發 `[LINE 人工處理]` 通知管理者協助回覆
(含 民宿/客戶/最新訊息/最高分類/客人是否已收到轉通知/AI 建議供參考)。
管理者通知拆成三則 LINE 訊息分別送出(不走 Push API):
(1) meta 資訊(回覆建議之前的欄位: 民宿/客戶/最新訊息/最高分類/轉通知狀態)、
(2) 回覆建議(或 AI 建議)內文、(3) reply token 使用紀錄(直回客人/轉通知成敗; 無紀錄不送)。
管理者通知是人工流程核心, 不受 `ALERT_REPLY_SUGGEST_MGR` 開關控制
(`ALERT_LINE_RECIPIENT` 有設定就必發); 轉通知失敗(reply token 與 push 都失敗)時
管理者訊息改為「請尽速主動回覆」。

管理者通知採固定通道順序(所有「必須通知管理者」的通知: 回覆建議/人工處理/EPC 告警):
**Telegram 優先 -> Gmail 補位 -> LINE 補位**; 補位通道只在前面通道失敗時接手(成功不重送),
未設定的通道自動跳過。Telegram 需 `TELEGRAM_BOT_TOKEN`(@BotFather 建 bot 取 token)與
`TELEGRAM_MANAGER_CHAT_ID`(管理者對 bot 傳 /start 後用 getUpdates 取得); Gmail 需
`SMTP_USER`/`SMTP_APP_PASSWORD`(2 步驗證 + 應用程式密碼)與 `ALERT_EMAIL_RECIPIENT`;
Gmail 補位時三則內容合一封邮件, 主旨帶 `[人工處理]`/`[回覆建議]`/`[EPC 告警]` + 民宿/客戶。

分類規則(`CLASSIFY_MIN_SCORE`, `.env`, 預設 70; <=0 = 關閉): 1~11 類分數全部低於門檻時,
「12. 其他不屬於上面11個分類」拉成最高分類(第 12 類分數 = max(自身分數, 1~11 類最高分)),
即走上面的人工處理流程。規則套用在 `chat_vllm_anlaysis.normalize`(分類/top_category/
參考內容/建議回覆全鏈路一致; debug 分析檔存的也是套用完的結果)。

聊天紀錄切段(已結案/未結案, 第二回權重標註): 第一回額外輸出 `open_start_index`
(未結案段落起始訊息序號, 1-based; 已結案為 null), 第二回把紀錄切成兩段並在提示詞
標註重要性權重(`CHAT_WEIGHT_CLOSED` 預設 0.1 / `CHAT_WEIGHT_OPEN` 預設 0.9,
已結案段僅供背景參考); `IGNORE_CLOSED_CHAT=TRUE` 只送未結案段落(預設 FALSE 兩段都送)。
第一回(判斷狀態/分類)始终看完整紀錄; 切段失敗自動降級用完整紀錄。

```powershell
# 手動发一則測試建議(在 LineChatEventHandle 目錄, 需 EventHandle 執行中)
.\.venv\Scripts\python.exe -c "import json; from kafka import KafkaProducer; p=KafkaProducer(bootstrap_servers=['192.168.1.83:29092'], value_serializer=lambda v: json.dumps(v, ensure_ascii=False).encode('utf-8')); p.send('events-line-reply-suggest', key=b'test', value={'source':'manual-test','at':'manual','count':1,'suggestions':[{'hotelname':'藍海天晴','name':'測試 客人','content':'你好, 想問 2/17 還有房嗎?','reply':'您好, 2/17 尚有空房。','ok':True}]}); p.flush(); p.close()"
```

## 查看 Kafka 訊息(kafka_peek.py)

`kafka_peek.py` 可快速查看某 topic 末尾的 N 則訊息(不需另外安裝 Kafka CLI), 用本專案
venv 的 `kafka-python-ng` 連線 `.env` 的 `KAFKA_BROKERS`。

```powershell
cd LineChatEventHandle
$env:PYTHONIOENCODING='utf-8'   # 讓主控台正確顯示中文
.\.venv\Scripts\python.exe kafka_peek.py [topic] [n]
```

- `topic`: 省略時預設 `events-line-sync`(觸發同步的 topic); 常查的還有
  `events-line-synced`(同步完成)、`events-line-message`、`events-line-reply-suggest`
- `n`: 顯示末尾幾則, 預設 5

範例(看最近 3 次觸發同步的訊息):

```powershell
.\.venv\Scripts\python.exe kafka_peek.py events-line-sync 3
```

輸出範例:

```
== events-line-sync: 共讀到 3 則, 顯示末尾 3 則 ==
[events-line-sync p2@12] value={"days": 2, "includeUnread": true, "source": "LineChatWeb", ...}
[events-line-sync p1@11] value={"days": 2, "source": "NightlySync", ...}
```

說明: 這些事件 topic 量不大, 腳本從 earliest 讀起(最多緩衝 2000 則)再印出末尾 n 則;
topic 名稱也可用 `.env` 的 `KAFKA_TOPIC_SYNC` / `KAFKA_TOPIC_OUT` 等對照。
