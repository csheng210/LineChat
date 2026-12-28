# AI 客服建議回覆流程(從收到訊息到 Flex 卡片輸出)

> 最後更新:2026-12-26。對應程式:LineChatEventHandle(handlers / formats)、
> LineChatActions/src/py(chat_vllm_anlaysis.py / chat_vllm_suggest.py)、
> LineChatActions/question_class_rag(maps.json / 民宿客服問題分類.md / reference/)。

## 0. 流程總覽

```
LINE 客人傳訊息
   |
   v
[sync_handler] 同步聊天紀錄 -> 未讀比對
   |  events-line-message
   v
[MessageReceviedHandler] 解析 matches(hotel/name/content/reply_token/user_id)
   |  events-line-message-recevied
   v
_two_round_suggest()  兩回模型流程
   |
   +-- step0: 貼圖短路(單純正向語意 -> 直接簡短回覆, 不進分類)
   |
   +-- 第一回: chat_vllm_anlaysis.analyze_chat_file() 問題分類
   |     輸入: 聊天紀錄 + 民宿客服問題分類.md 全文
   |     輸出: summary / final_status / pending_question /
   |           classification(12 類各 0-100 分) / open_start_index
   |     + 護欄: pending 是檔內最後一則客人訊息卻判「已結案」-> 重分類一次
   |
   +-- 切段: split_chat_open_closed() 已結案/未結案 + 權重標註
   |
   +-- collect_references(): 依分類挑參考來源
   |     maps.json: 分類 -> {agent, ref, format}
   |     agent 有設定 -> 呼叫 agent service 取即時資料; 失敗 -> 退回 ref 文檔
   |
   +-- 第二回: chat_vllm_suggest.suggest_reply()
   |     輸入: 分類 + 分類內容(refs) + pending_question + 加權聊天紀錄
   |     輸出: reply(建議回覆) / basis / caveat
   |
   +-- _build_flex(): 依 format 子key 算繪 Flex 訊息
         format_fit_agent 適配檢查 -> carousel / position / room / general 卡片
   |  events-line-reply-suggest
   v
[SuggestionReplyHandler]
   +-- 人工處理判定(最高分類 = 12 類 / 無分類 / 1~11 類全 < CLASSIFY_MIN_SCORE)
   +-- 直接回覆客人(reply token)或通知管理者(Telegram -> Gmail -> LINE)
```

## 1. 收到訊息(MessageReceviedHandler)

- 上游 `sync_handler` 把 LINE 聊天紀錄同步到 `Line-Data/chat_history/`,
  未讀比對後發布 `events-line-message`(帶 matches:hotelname/name/content/
  reply_token/user_id)。
- `handlers/message_recevied_handler.py` 的 `_parse_pairs()` 解析出每組
  `{hotelname, name, content, reply_token, user_id}`(同客人以最後一則為準),
  內部叫 `_two_round_suggest()` 跑兩回流程,結果發布到
  `events-line-reply-suggest`。
- 找不到對應聊天紀錄檔 -> 該組 `ok=False`(error: 找不到對應的聊天紀錄檔)。

### step0 貼圖短路

pending 是貼圖/媒體(`MEDIA_PENDING_LABEL`)時先檢查 sticker_info 語意:

- 單纯正向(感謝/讚美/道別等)且無疑問標記 -> 直接回
  `STICKER_SIMPLE_REPLY`(感謝你的詢問...),分類固定記「11. 聊天貼圖回覆」,
  **不進分類/參考內容/第二回**。
- 語意疑問/存疑或無法判斷 -> 繼續下面的分類流程。

### 未讀競態補丁(_augment_chat_with_pending)

webhook 的 pending 還沒寫進歷史檔時,把 pending 附加到暫時的聊天檔再分類
(原檔不動),避免模型看到「全部已結案」-> 空分類 -> 誤走人工處理。

## 2. 第一回:問題分類(chat_vllm_anlaysis.analyze_chat_file)

- 輸入两樣:
  1. 聊天紀錄 JSON(`Line-Data/chat_history/<民宿>-<日期>-<客人>.json`)
  2. `LineChatActions/question_class_rag/民宿客服問題分類.md` **全文**
     (12 類定義 + 每類常見問題),連同 OUTPUT_CONTRACT 一起送 vLLM 模型。
- 模型輸出(JSON):
  - `summary`:Markdown 表格摘要(每組已結案/已回覆議題一列)
  - `final_status`:等待回覆 / 已結案
  - `pending_question`:客人尚未被回覆的問題(已結案則 null)
  - `classification`:12 類每類 0-100 分(僅等待回覆時)
  - `open_start_index`:未結案段落起點序號(1-based)
- 判定規則重点:**最新訊息是客人提出且未被回覆 -> 等待回覆;
  重複提問(相同問題之前已回覆過)仍算新的未結問題**,不得判已結案。
- 正規化(`normalize`):
  - 已結案 -> classification 必為 []、pending null。
  - 等待回覆但 open_start_index 無效 -> 視為 1(整份當未結案)。
  - `apply_min_score_rule`:**1~11 類全部低於 `CLASSIFY_MIN_SCORE`(.env, 預設 70)
    -> 第 12 類分數拉頂**(下游即走人工處理)。
- 護欄(`_pending_is_last_msg`):pending 已是歷史檔最後一則客人訊息、
  第一回卻回「已結案 + 空分類」-> 自動重分類一次(防重複提問誤判)。
- 每次分析存 debug 檔:`Line-Data/chat_vllm_suggest/<聊天檔名>_<時間戳>.json/.txt`
  (含 prompt 用的 chat_text_used、模型 raw_text、parsed_result),排查首選。

### 已結案/未結案切段(split_chat_open_closed)

依 `open_start_index` 把聊天切成兩段,第二回提示詞標註權重:

- 已結案段落:權重 `CHAT_WEIGHT_CLOSED`(預設 0.1),僅供背景參考。
- 未結案段落:權重 `CHAT_WEIGHT_OPEN`(預設 0.9),回覆重點。
- `IGNORE_CLOSED_CHAT=TRUE` 時只送未結案段;切段失敗降級用完整紀錄。

## 3. 取得參考內容(collect_references)

`chat_vllm_suggest.collect_references(classification, rag_dir, ...)`:

1. 分類依分數排序,取分數 >= `min_score`(預設 50)的**前 3 類**
   (全不達標時至少保留最高的一類)。
2. 每個分類查 `maps.json` 的 `map[分類]` -> `{agent, ref, format}`:
   - **agent 來源**:agent 值非空 -> `resolve_agent_url()` 解析 URL
     (http(s):// 直接用;名稱則查環境變數 `ACTIONS_AGENT_URLS`(JSON)
     -> `question_class_rag/agents.json`)。用 `build_agent_prompt()`
     (分類 + pending_question + summary)呼叫 agent service 取即時文字,
     `origin="agent"`,過長截斷至 `max_chars`(預設 6000)。
     例:第 1 類 agent=`room_agent` -> `http://127.0.0.1:8201/api/room/report`
     (2026-12-27 起第 1 類改挂 room_booking_agent:LangGraph 訂房狀態機,端點 /api/room/booking,
      四狀態 missing/confirm/defer/book;call_agent_data 對名稱含 booking 的 agent 一併帶 chat_text
      整段對話並取結構欄位 state/order;state=confirm 時 ref 記 agent_state/order 且 format 覆寫為
      flex_booking_confirm_card.py(確認訂單/我在想想按鈕,分別送「線上訂房, 我確認訂購」/
      「線上訂房, 先取消, 我在想想」-> 狀態3 下訂/狀態4 緩打);規格見
      LineChatAPI/docs/room_booking_agent-實作規格.md;空房查詢類別待重新安排後掛回 room_agent)
     (空房+價格即時報告)。
   - **doc 來源(退回)**:agent 為空、未設定 URL、或呼叫失敗 ->
     讀 `maps.json` 的 `ref` 文檔(`question_class_rag/reference/NN-*.md`),
     `origin="doc"`,note 記「agent 取得失敗(...), 改用參考文檔」。
3. 每筆 ref 帶 `category / score / origin / agent / format / file / text / note`,
   `format` 即下一步的輸出格式程式名。

## 4. 第二回:建議回覆(chat_vllm_suggest.suggest_reply)

輸入合併送模型:

- 第一回的分類 + `collect_references` 的 refs(agent 即時資料或 ref 文檔)
- `pending_question`(客人最新訊息;事件沒帶則用第一回的 pending_question)
- 加權切段後的聊天紀錄(見上節)
- SUGGEST_CONTRACT 輸出约定:JSON `{reply, basis, caveat}`,
  另有**分塊约定**(2~4 塊用 `## 小標題`)與 **markdown 連結约定**
  `[連結文字](完整網址)`(連結文字會變成卡片按鈕標籤)。

輸出:`reply`(建議回覆本文)、`basis`(依據)、`caveat`(注意事項)。
每次同樣存 debug 檔到 `Line-Data/chat_vllm_suggest/`。

## 5. 輸出格式(_build_flex + formats/)

`handlers/message_recevied_handler.py` 的 `_build_flex()`:

1. **選格式**:取第一個有文字的 ref;該 ref 的 `format` 子key 非空就用它
   (例 `flex_position_card.py`),否則用預設 `flex_general_card.py`。
2. **通用卡片定位**:body 一律用第二回的 `reply`(與管理者收到的建議回覆
   同內容);資料型格式(房況卡)才用 ref 內容。
   `FLEX_ROOM_SUMMARY=ON`(預設)且有建議回覆時,房況卡改通用卡(body=建議回覆)。
3. **適配檢查(format_fit_agent)**:非通用 format 先問模型「回覆內容是否適用
   該 format 定位」(判準来自 `formats/fit_rules.py`);
   不適配/檢查失敗/逾時(失敗策略 B)-> 降級通用卡片(body=建議回覆)。
   例:接送服務分到第 5 類但回覆主體非位置 -> 通用卡。
4. **算繪**:`formats.render(fmt, text, ...)`,可用格式:
   - `flex_carousel_card.py`:偵測 `## 小標題` 分 2~5 塊 -> carousel
     (每 bubble:標頭=小標題;footer=該塊連結按鈕),切不出降級 general。
   - `flex_position_card.py`:解析 05 ref 文檔段結構(民宿段標題/地址/
     google 位置)-> 三頁輪播,聊天中的民宿排第一頁,Google 導航按鈕。
   - `flex_room_card.py`:房況報告矩陣 -> 日期分組卡片。
   - `flex_general_card.py`:百搭通用卡(header「AI客服回覆」);
     body 有連結 -> 自動產生 uri 按鈕(最多 3 個,標籤用連結文字);
     無連結只放「聯絡我們」。
5. **降級鏈**:專屬格式算繪失敗 -> 降級 `flex_general_card.py`(body=建議回覆)
   -> 仍失敗才回 None(下游降級純文字)。`SUGGEST_FLEX_CARD=OFF` 直接跳過。
6. Flex 結果掛在 `suggestions[].flex`,隨事件發布。

## 6. 下游:SuggestionReplyHandler

收到 `events-line-reply-suggest` 後(背景執行緒,跨事件以鎖序列化):

- **人工處理判定**:最高分類為「12. 其他不屬於上面11個分類」或無分類 ->
  `_process_manual()`:
  1. 用 reply token 通知客人「超出 AI 回覆範圍, 轉為人工處理」
     (flex_general_card 卡片,不受 DEBUG 開關限制)。
  2. 通知管理者協助回覆(`manager_notify.send_manager_alert`,
     通道固定順序 **Telegram -> Gmail -> LINE**,補位通道只在前面失敗時接手;
     不受 `ALERT_REPLY_SUGGEST_MGR` 控制)。
- **AI 回覆(最高分類 1~11 類)**:
  - `DEBUG_SEND_ONLY_SPECIALUSER=OFF`:誰發訊息就回覆誰(用 reply token 直回)。
  - `DEBUG_SEND_ONLY_SPECIALUSER=ON`:只有 `user_id == DEBUG_SEND_ONLY_USER_ID`
    的客人才用 reply token 直回。
  - 執行期切換: LineChatWebNet「LINE 聊天紀錄」頁的「AI 自動回覆」toggle
    (同步按鈕右側), 寫入 `Line-Data/debug_send_only.json` 後主迴圈每輪重載生效。
  - reply token 回覆失敗 -> 降級把建議回覆給管理者。
  - **`ALERT_REPLY_SUGGEST_MGR`(預設 ON)**:無論有沒有直回客人,都把
    「回覆建議」通知管理者,拆三則:(1) meta 資訊(民宿/客戶/最新訊息/
    最高分類含分數)、(2) 回覆建議內文、(3) reply token 使用紀錄。

## 7. 相關設定(.env / config.py)

| 設定 | 預設 | 說明 |
|---|---|---|
| `CLASSIFY_MIN_SCORE` | 70 | 1~11 類全低於此分 -> 第 12 類拉頂(人工處理);<=0 關閉 |
| `IGNORE_CLOSED_CHAT` | FALSE | TRUE 只送未結案段給模型 |
| `CHAT_WEIGHT_CLOSED` / `CHAT_WEIGHT_OPEN` | 0.1 / 0.9 | 已結案/未結案段落權重 |
| `DEBUG_SEND_ONLY_SPECIALUSER` | ON | ON 時只直回指定 user_id; 執行期可由網頁開關覆寫(`Line-Data/debug_send_only.json`, LineChatAPI `/api/debug/reply-mode`, 主迴圈每輪重載) |
| `DEBUG_SEND_ONLY_USER_ID` | (空) | 測試帳號 userId |
| `ALERT_REPLY_SUGGEST_MGR` | ON | 回覆建議是否另傳管理者 |
| `SUGGEST_FLEX_CARD` | ON | Flex 卡片總開關 |
| `FORMAT_FIT_AGENT` / `FORMAT_FIT_AGENT_TIMEOUT_S` | ON / 20 | 格式適配檢查開關/逾時 |
| `FLEX_ROOM_SUMMARY` | ON | 房況卡改通用卡(body=建議回覆) |
| `ACTIONS_AGENT_URLS` | (空) | agent 名稱 -> URL 註冊表(JSON) |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_MANAGER_CHAT_ID` | | 管理者 Telegram 通知 |
| `SMTP_USER` / `SMTP_APP_PASSWORD` / `ALERT_EMAIL_RECIPIENT` | | 管理者 Gmail 通知 |
| `ALERT_LINE_RECIPIENT` | | 管理者 LINE 通知收件人 |

## 8. 排查指南

1. **看 log**:`LineChatEventHandle/logs/event_handle.log`
   (`[reply-suggest]` 前綴:切段、分類、formats 選擇/適配/算繪、通知通道)。
2. **看模型存檔**:`Line-Data/chat_vllm_suggest/<聊天檔>_<時間戳>.json`
   - 第一回:看 `parsed_result`(final_status / classification /
     open_start_index / pending_question)。
   - 第二回:看 `classification / pending_question / references / parsed_result.reply`。
3. **分類不對** -> 檢查 `民宿客服問題分類.md` 與 `maps.json` key 是否一致。
4. **卡片沒出現** -> log 找 `formats:` 行:適配檢查降級?算繪失敗?
   `SUGGEST_FLEX_CARD=OFF`?
5. **改 handlers / formats 程式要重啟 EventHandle**;maps.json、分類 md、
   reference 文檔、提示詞為執行時讀檔,免重啟。
