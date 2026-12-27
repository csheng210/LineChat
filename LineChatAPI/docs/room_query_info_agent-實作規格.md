# room_query_info_agent.py 實作規格(LangGraph State Machine)

> 狀態:已實作(2026-12-27)。程式:`uPenghu_mgr/agents/room_query_info_agent.py`;端點:`POST /api/room/query-info`。
> 定位:適用 `maps.json` **第 2 類「空房查詢與房間資訊價格」**。用 LangGraph StateGraph
> 表達「空房查詢 vs 房間資訊查詢」的流程(State Machine),無狀態設計(每次從對話重抽,不存 session)。

## 1. 位置與外殼

| 項目 | 位置 |
|---|---|
| Agent 本體 | `LineChatAPI/uPenghu_mgr/agents/room_query_info_agent.py` |
| Gallery 抓取工具 | `LineChatAPI/uPenghu_mgr/agent_tools/room_gallery_tools.py` |
| 空房查詢工具 | `LineChatAPI/uPenghu_mgr/agent_tools/room_tools.py`(共用 `collect_room_rows`) |
| API 端點 | `LineChatAPI/main.py` 的 `@app.post("/api/room/query-info")` |
| 端點邏輯 | `LineChatAPI/lib/upenghu_lib.py` 的 `room_query_info_detail()` |
| 名稱->URL 註冊 | `LineChatActions/question_class_rag/agents.json` 的 `"room_query_info_agent"` |
| 分類挂载 | `maps.json` 第 2 類 `agent` 掛本 agent(`ref` 保留當 fallback) |
| LLM | 共用 `uPenghu_mgr/libs/llm.py` 的 `build_llm()` |

呼叫鏈:

```
chat_vllm_suggest.collect_references()   (query_info 帶 chat_text + question)
  -> agents.json: "room_query_info_agent" -> http://127.0.0.1:8201/api/room/query-info
     -> LineChatAPI/main.py -> room_query_info_agent.run_detail()
```

## 2. State 定義

```python
class QueryInfoState(TypedDict, total=False):
    conversation: str       # 整段聊天紀錄(無狀態, 每次重抽)
    question: str           # 客人最新提問(抽取錨點; 空則用 conversation 尾端)
    force_fallback: bool    # True 跳過 LLM 抽取(規則式)
    date_from: str          # YYYY-MM-DD 或 ""
    date_to: str            # YYYY-MM-DD 或 ""
    hotel: str              # 民宿標準名(藍海風晴/藍海天晴/飛樂米)或 ""
    room_name: str          # 房型/房間名稱或 ""
    note: str               # 截斷/匹配不到/未指定日期等註記
    ask_kind: str           # ask_hotel 時: vacancy|rooms(決定按鈕文字)
    want_vacancy: bool      # 提問意圖為空房/房況(無日期時以今天起算查空房)
    rooms: list             # rooms 狀態的結構化房間清單
    gallery_url: str        # rooms 狀態的 Gallery 頁網址
    reply: str              # 各狀態產出的回覆文字
```

## 3. 圖結構(StateGraph + conditional edges)

```
              ┌───────────────┐
  START ->   │ extract_node  │  LLM 從 conversation 抽 日期範圍/民宿/房型;
              └───────┬───────┘  question 為錨點; 相對日期以今天換算
                      v
              ┌───────────────┐
              │  route_node   │  確定性規則(不用 LLM):
              └───┬───────┬───┘  有日期 -> vacancy
     有日期/空房意圖│       │ 其餘(房間資訊/房型/價格)
                  v       v
              狀態3     狀態4
              查詢空房   房間資訊(Gallery)
                  \       /
                   v     v
                  ask_hotel(缺民宿名時)
                      |
                     END
```

## 4. 狀態1 extract(抽取)

**LLM 主路徑**(`_llm_extract`):system prompt 輸出 JSON
`{date_from, date_to, hotel, room_name}`,規則:

1. 日期只取未來日期;相對日期(明天/週末/下週/明年)以「今天日期」為基準換算。
2. 「X天Y夜」(三天兩夜)→ date_to = date_from + Y 天;只給一個日期預設三天兩夜(+2 天)。
3. 有明確區間(5/1-5/3)照區間;多組日期取最新一次提問。
4. hotel 只能是 藍海風晴/藍海天晴/飛樂米;分不清留空。
5. room_name 是客人點名的房型;沒點名留空。
6. 只抽明確提供過的資訊,嚴禁捏造。
7. **以「客人最新提問」為錨點**:最新提問在問「有哪些民宿可選/哪一家」時,
   hotel 與日期都留空(重新開始提問),不沿用聊天背景裡舊的日期或民宿名。

user message 帶入:今天日期、客人最新提問(question)、聊天背景(conversation)。

**規則式備援**(`_rule_extract`,LLM 失敗/`force_fallback=True` 時):

- 日期區間正則(`5/1-5/3`、`2027/5/1 ~ 5/3`、`5月1日到5月3日`);無年月的月/日已過去算明年。
- 無區間時走日期叢集:取文字中**最晚被提到**的日期,迭代收斂連續日期成叢集;
  單一天 -> 三天兩夜(+2)。只留未來日期。
- 民宿名:`gallery.normalize_hotel()`(關鍵詞比對)。room_name 留空(規則認不得房型)。

**抽取後收尾**(`node_extract` + `_finalize_dates`,皆確定性):

- **重置錨點**:提問(有 question 只用 question,否則對話尾端 1 行)命中
  「有哪些民宿/哪一家民宿/哪幾家/幾家民宿/哪些民宿/都有那些家/有那幾家/哪幾間民宿」
  -> 清空 hotel/date_from/date_to(避免歷史舊日期/舊民宿誤導)。
- **意圖判定**:`want_vacancy` = 提問錨點含「空房/房況/還有房/空的情況/還有沒有房」
  (只看提問,不看整段歷史,避免之前問過空房、現在問房間資訊被誤導)。
- 日期收尾:過去日期剔除;缺 date_to 補 +2 天;跨度 >7 天截斷為 7 天 + 註記
  (mgr125 單次只回 7 天);起訖對調自動交換。

## 5. 狀態2 route(確定性三路由)

```python
有 date_from            -> vacancy(查空房)
無日期 + want_vacancy   -> vacancy(查空房, 以今天起算)
其餘                    -> rooms(查房間資訊)
```

## 6. 狀態3 vacancy(查詢空房狀況)

- **無民宿名** -> `ask_hotel(ask_kind="vacancy")`:回覆「請問你想查詢哪一家民宿呢?
  請選擇以下民宿」+ 三按鈕「查詢{藍海風晴/藍海天晴/飛樂米}空房」(message action)。
- **有民宿名**:
  - `collect_room_rows(cpid, dtstart)`(cpid:風晴=1/天晴=2/飛樂米=105,與 Gallery 編號一致);
    無日期時 dtstart=今天 + 註記「未指定日期,以今天起算」。
  - 切成日期範圍(`Date <= date_to`)-> `productbk_api.summarize()` 摘要。
  - 查詢異常列「查詢異常」、截斷/未指定日期列「註記」。

## 7. 狀態4 rooms(查詢房間資訊)

- **無民宿名** -> `ask_hotel(ask_kind="rooms")`:同上選擇題 + 三按鈕「看{X}房間資訊」。
- **有民宿名**:抓官網 Gallery 頁(`room_gallery_tools.fetch_gallery_rooms`):

  | 民宿 | Gallery | cpid |
  |---|---|---|
  | 藍海風晴 | /Room.aspx/Gallery/1 | 1 |
  | 藍海天晴 | /Room.aspx/Gallery/2 | 2 |
  | 飛樂米 | /Room.aspx/Gallery/105 | 105 |

  - 頁面結構:每間房以 `<img src="/images/SB-Rooms/subicon10.png">` 分隔;
    房名/pdid 在 `<a href="/product/item/?pdid=N" title="房名">`、
    照片在 `<img class="w-100 img-thumbnail p-2" src="/Resources/...jpg">`(相對路徑)、
    價格在巢狀 `<span class="room_subtitle">`(旺季 平日/假日;頁面**只有旺季價**)。
  - 照片 URL 補絕對網址 + percent-encode(CJK;逗號是 URL 合法字元保留)。
  - **房型匹配**(`match_rooms`):有 room_name -> 雙向子字串比對(去空白),
    匹配到全列;一筆都沒有 -> 退頁面順序**前九間** + 註記「找不到『X』這個房型」。
    無 room_name -> 前九間。
  - 抓取失敗 -> report 帶「[房間資訊抓取失敗]」(上游 collect_references 退 ref 文檔)。

## 8. ask_hotel 與按鈕文字

| 流程(ask_kind) | 按鈕文字(message action,客人點選後以該文字發訊息) |
|---|---|
| vacancy | 查詢藍海風晴空房 / 查詢藍海天晴空房 / 查詢飛樂米空房 |
| rooms | 看藍海風晴房間資訊 / 看藍海天晴房間資訊 / 看飛樂米房間資訊 |

按鈕文字回到 webhook 後由**第 2 類分類護欄**(`message_recevied_handler`)釘回第 2 類:

- pending 含民宿名 + 「空房/房間資訊/房況/房價/價格/房型」關鍵字 -> 第 2 類;
- pending 是短民宿名且最近一則民宿方訊息在問「哪一家民宿」-> 承接第 2 類。

## 9. 回傳契約(run_detail)

```python
{"state": "vacancy|rooms|ask_hotel",   # state 判讀: ask_hotel 優先, 其次 date_from/want_vacancy
 "report": str,                         # 回覆文字(第二回模型的參考資料/fallback)
 "rooms": [{name, pdid, photo_url, price_weekday, price_holiday, detail_url}],
 "gallery_url": str, "ask_kind": str, "note": str,
 "date_from": str, "date_to": str, "hotel": str}
```

`run()` 回 `report` 欄位;`run_detail(prompt, *, chat_text="", question="", force_fallback=False)`。
圖執行失敗 -> 規則式降级( report 前綴「[房況 agent 執行失敗, 改用規則式]」)。

## 10. API 端點

```python
class QueryInfoRequest(BaseModel):
    prompt: str        # 查詢提示詞(客人待答問題/對話摘要)
    chat_text: str     # 整段聊天紀錄(抽日期/民宿/房型)
    question: str      # 客人最新提問(抽取錨點: 重置舊日期/民宿、空房意圖判定)
    fallback: bool     # True 跳過 LLM, 規則式

@app.post("/api/room/query-info")  -> 回 run_detail 完整 dict
```

`chat_vllm_suggest.collect_references()`:agent 名稱含 `query_info` 時
`call_agent_data(..., chat_text=..., question=pending_question)`;回應結構欄位
`state/rooms/gallery_url/ask_kind/note` 帶進 rec(note -> `rooms_note`),並依 state 覆寫 format:

| agent_state | format |
|---|---|
| vacancy | 沿用 maps.json 第 2 類 format(`flex_general_card.py`,body=第二回建議回覆) |
| rooms | `flex_room_info_card.py`(房間輪播卡) |
| ask_hotel | `flex_hotel_choice_card.py`(民宿選擇卡) |

## 11. LINE 卡片格式(formats/)

**flex_room_info_card.py**(rooms 狀態):左右滑動 carousel,每張卡
header「AI客服回覆」/ body 一張房間照片 + 房名 + 旺季價格(平日/假日)/
footer「更多房間資訊」uri 按鈕 -> 各房詳情頁 `/product/item/?pdid=N`;
最後附加一張卡(body「想看更多房間資訊嗎?」+ 註記)footer 按鈕 -> Gallery 首頁。
rooms 空 -> None(降級通用卡片)。

**flex_hotel_choice_card.py**(ask_hotel 狀態):單卡,
header「AI客服回覆」/ body「請問你想查詢哪一家民宿呢? 請選擇以下民宿」/
footer 三顆按鈕(文字依 ask_kind,見第 8 節)。

`message_recevied_handler._build_flex` 把 `rooms/gallery_url/note`(輪播卡)與
`ask_kind`(選擇卡)傳給對應 format;算繪失敗降級 `flex_general_card.py`。

## 12. 民宿名正規化(room_gallery_tools)

關鍵詞表**先比高辨識度詞再比「藍海」前綴**,避免「藍海風晴/藍海天晴」前綴衝突:
風晴->藍海風晴、天晴->藍海天晴、飛樂米/飛樂->飛樂米;認不出來 -> ""。

## 13. 測試

- `LineChatAPI/uPenghu_mgr/Tests/test_room_query_info_agent.py`(離線,不打 LLM/網站):
  民宿正規化(含前綴衝突)、Gallery 解析 fixture、照片 URL encode、房型匹配
  (命中/不匹配退前九間)、規則式日期(區間/單日+2/過去剔除)、日期收尾
  (+2/7天截斷/對調)、「有哪些民宿可選」重置、意圖路由、無日期以今天起算、
  run_detail 三狀態。
- `LineChatEventHandle/tests/test_flex_room_info_card.py`、`test_flex_hotel_choice_card.py`、
  `test_message_recevied_handler.py::TestQueryInfoGuard`(第 2 類護欄)。

## 14. 限制與註記

- mgr125 空房單次只回 7 天 -> 日期跨度上限 7 天,超過截斷 + 註記「其餘日期請来电確認」。
- Gallery 頁面**只有旺季(4/1~10/31)價格**,卡片只顯示旺季平日/假日價。
- 飛樂米 Gallery 頁部分 pdid 重複(同 pdid 多間房),卡片按鈕以「該区块第一個 pdid」為準。
- 前九間 = 頁面顯示順序(風晴 6 間全列、天晴 9 間全列、飛樂米 15 間取 9)。
- 房名匹配不到 -> 退前九間 + 註記(不報錯)。
