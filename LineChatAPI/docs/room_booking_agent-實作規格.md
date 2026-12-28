# room_booking_agent.py 實作規格(LangGraph State Machine)

> 狀態:已實作(2026-12-27)。程式:uPenghu_mgr/agents/room_booking_agent.py;端點:POST /api/room/booking。
> 定位:與 `uPenghu_mgr/agents/room_agent.py`(空房查詢,**單次 LLM 呼叫**)不同,
> 本 agent 用 **LangGraph StateGraph** 表達線上訂房的狀態流程(State Machine),
> 處理「線上訂房」功能。

## 1. 位置與外殼

| 項目 | 位置 |
|---|---|
| Agent 本體 | `LineChatAPI/uPenghu_mgr/agents/room_booking_agent.py` |
| API 端點 | `LineChatAPI/main.py` 新增 `@app.post("/api/room/booking")` |
| 名称->URL 注册 | `LineChatActions/question_class_rag/agents.json` 加 `"room_booking_agent"` |
| 分類挂载 | `maps.json` 第 1 類(線上訂房與空房查詢與房間資訊)的 `agent` 改挂本 agent;空房查詢類別由使用者重新安排後再讓 `room_agent` 掛過去 |
| LLM | 共用 `uPenghu_mgr/libs/llm.py` 的 `build_llm()` |
| 依赖 | `langgraph` 加入 `LineChatAPI/requirements.txt` |

呼叫鏈(與 room_agent 相同):

```
chat_vllm_suggest.collect_references()
  -> agents.json: "room_booking_agent" -> http://127.0.0.1:8201/api/room/booking
     -> LineChatAPI/main.py -> uPenghu_mgr/agents/room_booking_agent.py
```

## 2. State 定義

```python
class BookingState(TypedDict):
    conversation: str      # 整段聊天紀錄(外部 prompt 帶入; 無狀態, 每次重抽)
    guest_name: str        # 旅客大名
    guest_phone: str       # 手機
    rooms: list[dict]      # [{"date": "2027-05-01", "room_names": ["海鷗陽台雙人房", ...]}]
    complete: bool         # 客戶輸入完整性
    confirmed: bool        # 客戶最後回覆確認輸入
    missing: list[str]     # 狀態1: 缺哪些欄位(含日期超限說明)
    reply: str             # 各狀態產出的回覆文字
```

## 3. 圖結構(StateGraph + conditional edges)

```
         ┌───────────────┐
 START -> │ extract_node  │  LLM 從 conversation 抽姓名/電話/日期/房間;
         └───────┬───────┘  相對日期(明年/明天/週末)以今天為基準換算
                 v
         ┌───────────────┐
         │  route_node   │  確定性規則(不用 LLM): complete? confirmed?
         └───┬─────┬────┬┘
    不完整   │     │     │ 完整 + 已確認
             v     │     v
           狀態1   │   狀態3
           缺啥摘要 │   執行訂購(過渡期)
             │    完整未確認
             │     v
             │   狀態2
             │   訂單確認摘要
             │     │
             v     v
            < END >
```

- **route_node 三路由**(確定性規則,避免 LLM 不穩定):
  1. `complete == False` -> 狀態1(摘要還缺甚麼輸入資訊)
  2. `complete == True` 且 `confirmed == False` -> 狀態2(先做**空房前置檢查**再摘要最後確認訂購的資訊)
  3. `complete == True` 且 `confirmed == True` -> 狀態3(執行線上訂購)

### 狀態2 空房前置檢查(check_booking_availability)

請客人確認前先查 mgr125 空房系統(collect_room_rows, cpid 1,2,105, 最早入住日起算):

- 每間點名房型在該日期至少可訂 1 間(NowPdCount; 同日同名點 N 間需 NowPdCount >= N);
  房名先正規化精確比對, 再雙向子字串模糊比對; 正規化含同義變體統一(官網「双人房/`n  雙人房」vs mgr125「二人房」, 例: 海豚陽台二人房; 不用編輯距離類通用模糊`n  比對, 避免「海景/山景」「四人/二人」一字之差的不同房型誤配)。
- 全部有空 -> 原本的訂單確認摘要(帶【訂單確認】標記)。
- 有房間已被訂走/不足, 或系統找不到該房型 -> state=`unavailable`: 回覆「已被訂走/
  找不到房型」+ 同日期其他可訂房間建議(優先同家民宿, 每日期最多 5 筆, 含可訂數與價格);
  **不帶【訂單確認】標記**, 下一輪不會被判定為已確認。
- 空房系統查詢失敗 -> fail-open: 仍走原確認流程, 摘要加「空房系統暫時查詢異常」註記。


### 狀態2 優惠方案套用(apply_promotions)

全部有空、取得價格後, 將訂單明細(逐房逐晚價格)與優惠規則(`uPenghu_mgr/config/promotions.json`)
交給 LLM 計算可優惠金額與最終總價(`agent_tools/promotion_tools.py`):

- 規則檔: 每條規則含 `rule_id`/`rule_name`/`min_nights`/`max_nights`/`skip_first_night`/`discount_per_night`/`enabled`。
  現行規則: **連續兩晚優惠**(第一晚原價、第二晚 -300/間)、**連續三晚以上優惠**(每間每晚 -300)。
- LLM 輸出單行 JSON `{details, discount_total, note}`; 折數 clamp 至 [0, base_total], 最終總價 = 小計 - 優惠。
- LLM 失敗/無法解析或無價格資料 -> fail-open(不影響原確認流程, 只顯示小計與總價)。
- 摘要與確認卡片排版(日期分組):
  `日期:` -> 逐房 `  房名: NT$X`; 群組間空行。
  顯示文字統一簡轉繁(opencc s2tw, 臺->台 對齊 mgr125 命名); 價格顯示 NT$X, 不附 /晚 與旺季/淡季。
- 有價格時附 `合計: NT$X`; 優惠套用成功時依序附 `——` / `適用優惠方案: 優惠說明`
  (LLM note 優先, 缺則規則名) / `優惠減價: -NT$X` / `最終價格: NT$X`(order.promotion)。
- 有價格但無優惠 -> 只顯示 `合計: NT$X`。

### 下訂時續住優惠過帳(rule_discounts + MainProductBookingSub)

- `_demand_order()` 以 `promotion_tools.rule_discounts()` 計算折價列(確定性, 不問模型):
  連續 >=2 晚且符合規則 -> `[{room, rule_id, rule_name, qty, discount, bk_date}]`;
  qty = 同日同房名最大出現數(間數); discount = 每間每晚折數 x 折價夜數 x qty
  (兩晚規則跳過第一晚 -> 300; 四晚 -> 1200); bk_date = 被折夜日期
  (skip_first_night -> 第二晚; 否則第一晚)。
- 價格來源 `state["vacancy"]["prices"]`; 狀態3 重新起跑沒帶 vacancy 時現查空房;
  計算失敗 -> 不折, 不挡建單(fail-open)。
- `call_line_demand_insert()` 以 `--promotion-json` 帶入; `line_demand_insert.py`
  住房訂房完成後查 pdtypeid=4 目錄(「續住優惠」產品), 依(產品, BKDate)合併負價列,
  POST `/demand/MainProductBookingSub`(Price=-300 每間每晚折價單價,
  ConfirmCount=折價夜數x間數, OuterBuy="-1");
  過帳失敗 -> 備註補記「優惠 NT$X 入帳失敗, 待人工補記」(單已建成, 不回滾)。
- 這輪只做「續住優惠」對應; 其他優惠類型仍由人工處理。

## 4. 判定規則

### 客戶輸入完整性(complete)

- `guest_name`:非空字串即可。
- `guest_phone`:格式檢查,`09` 開頭、總長 8~10 碼。
- `rooms`:至少 1 筆;每筆需有日期 + 至少一個房間名。
- **日期跨度 <= 7 天**:以清單中最早日期為第 1 天,所有日期必須落在
  「最早日期 + 6 天」以內(含第一天)。例:5/1~5/7 合理;5/1~5/8 不合理
  (狀態1 的 missing 要說明日期需收斂到七天內)。

### 客戶最後回覆確認輸入(confirmed)

定義:「前一步是狀態 2 的訂單確認摘要、且客人最後一句是肯定」。

- 为了讓判斷是確定性規則(不問模型),**狀態 2 的輸出帶固定標記 `【訂單確認】`**;
  route 時偵測 conversation 中最後一個訂單確認摘要是否以此標記開頭。
- 客人最後一句為肯定(確認/好/訂吧/OK/可以...之類)時 confirmed=True。
- 否定/修改(改日期、改房間、改人數...)-> 不算確認,回狀態1/2 重新摘要。

## 5. 三個狀態的輸出

### 狀態1:缺資料摘要(missing)

- 列出缺項(例:「還缺:手機號碼、入住日期」;日期超限時說明「日期需收斂在 7 天內」)。
- 提示客戶補資料的格式範例。
- -> END。

### 狀態2:訂單確認摘要

- 整理客人資訊:姓名/電話/逐日清單(日期 + Rooms)。
- 輸出以 `【訂單確認】` 標記開頭 + 請客戶確認。
- -> END。

### 狀態3:執行線上訂購(line_demand_insert)

- 呼叫 `LineChatActions/src/mgr/line_demand_insert.py`(`call_line_demand_insert()`,
  subprocess + `--json`, 用 LineChatActions `.venv` 的 python; 可用環境變數
  `LINE_DEMAND_PYTHON`/`LINE_DEMAND_SCRIPT` 覆寫路徑):在 mgr125 建「同業需求單」
  (含住房訂房), 依 cpid 分組、每家民宿各建一張需求單。
- 人數:extract 階段抽 adults/children/babies(LLM 主路徑 + 規則備援「2大1小」);
  未報時由 line_demand_insert 以房型人數備援(二人房=2/四人房=4, 解析不到預設 2);
  客人報的大人數 > 房型容量 -> 建待處理單(status=manual)轉人工協助。
- 同業訂購 OuterBuy = -1(顧客自訂; mgr125 無 LINE 選項); 備註預設 `[線上訂房] LINE`。
- Fail-safe: 叫價失敗/逾時/部分失敗 -> 回「轉人工協助」話術, 不誤報成功;
  結果明細存 `state["booking"]`(run_detail 的 `booking` 欄一併輸出)。
- **全部成功時回覆分兩部分**(定稿文字, 上游不再經 LLM 改寫):
  1. `report` 訂房內容: 逐日 房名: 單價; 優惠列 `-300 × 折價夜數x間數 = -總折價`;
     `---`; `合計: 最終價格(已折)`。跨多家民宿時逐列標民宿名稱。
  2. `report2` + `deposit` 訂金與匯款: 訂金 = 最終合計 x 30% **無条件捨去至百位**
     (1260 -> 1200); 期限 = 訂房日+3日(三日內, 不含訂房當日); 帳號三家共用
     (郵局 700-0241006-1376988/陳建聖)。上游 EventHandle 以 `report2` **純文字訊息**
     送出第二則(LINE Flex 卡片文字不支援選取複製, Flex schema 亦無 `copyable` 欄位,
     2026-12-28 實測; 純文字長按可複製帳號)。QR code 圖待提供後以獨立圖片訊息補送;
     直回失敗(reply token 失效)時改以 LINE push 端點補送。
- 顯示/合計價格基準: **PriceSpecial 優先**, 0/空白退回 PriceNet(`_display_price`)。

## 6. 無狀態設計(已定稿)

- 每次呼叫都把**整段聊天紀錄**傳給 agent,graph 從對話重抽欄位、重判
  complete/confirmed,**不存 session、不用 checkpointer**。
- 好处:重啟不遺失、呼叫端(collect_references)不用改;代價是每次重抽(可接受)。

## 7. 逾時

- 上游 `collect_references()` 等 agent 回文字的最長秒數:
  `DEFAULT_AGENT_TIMEOUT = 150`(`chat_vllm_suggest.py`,環境變數 `ACTIONS_AGENT_TIMEOUT` 可調)。
- 本 agent 多跳 LLM(extract -> route -> 狀態節點),正常情况 150 秒内够用;
  真遇瓶頸調大環境變數即可,不改程式。
- 超時/失敗 -> 上游降級:note 記「agent 取得失敗(...)、改用參考文檔」,
  讀 maps.json 的 ref 文檔。

## 8. 測試規格

`LineChatAPI/uPenghu_mgr/Tests/`:

1. route_node 三路由:不完整 -> 狀態1;完整未確認 -> 狀態2;完整+確認 -> 狀態3。
2. 欄位抽取:自然語言日期換算(明年/明天/週末,以今天為基準)、多天多房間、
   日期跨度 7 天邊界(5/1~5/7 OK、5/1~5/8 缺項說明)。
3. 手機格式:09 開頭 8~10 碼;姓名非空。
4. 確認偵測:`【訂單確認】` 標記 + 肯定句 -> confirmed;否定/修改句 -> 不確認。
5. 狀態1/2/3 輸出文字(狀態3 過渡期回訂位成功)。

## 9. 文件同步

- `LineChatAPI` README:補 `/api/room/booking` 端點說明。
- `LineChatEventHandle/docs/AI客服建議回覆流程.md` 第 3 節:補 room_booking_agent。

## 10. TODO(往後)

- [x] 狀態3 `execute_booking()` 接 `LineChatActions/src/mgr/line_demand_insert.py`(2026-12-28)。
- [ ] 空房查詢類別重新安排後,maps.json 把 `room_agent` 掛到新類別。

## 更新(2026-12-27):狀態輸出精簡 + 訂單確認 Flex 卡片

### API 回應結構(/api/room/booking)
回應由 `{"report"}` 擴為:

```json
{"report": "回覆文字", "state": "missing|confirm|unavailable|defer|book", "order": {"guest_name": "...", "guest_phone": "...", "rooms": [{"date": "...", "room_names": ["..."]}], "prices": [{"date": "...", "room": "...", "price": "...", "price_name": "..."}]}, "vacancy": {"checked": true, "ok": true, "error": "", "unavailable": [], "unknown": [], "suggestions": [], "prices": [...]}}
```

- `state` 對應路由:不完整=missing(狀態1)、完整未確認=confirm(狀態2)、完整+已確認=book(狀態3)、完整未確認但空房前置檢查有房間被訂走/不足=unavailable、完整但客人再想想=defer(狀態4)。
- `order` 為結構化訂單資料(狀態2/3 給卡片算繪用); `prices` 為空房前置檢查匹配到的房型價格(確認摘要與卡片顯示 NT$X,XXX 用)。
- `run()` 維持回字串(=report);新增 `run_detail()` 回完整 dict。

### 狀態1(missing)輸出精簡
只列「已提供的訂房資訊」(旅客/手機/逐日房間)+「還缺的資訊」,不再重複整段範例說明以外的內容。

### 狀態2(confirm)Flex 確認卡片
- LineChatActions `collect_references`:booking agent 回傳 state=confirm 時,ref 記下 `agent_state`/`order`,並把 format 覆寫為 `flex_booking_confirm_card.py`。
- LineChatEventHandle `formats/flex_booking_confirm_card.py`:用 order 結構算繪卡片(header 訂單確認、body 旅客/手機/逐日房間、footer「確認」「取消」兩個 message action 按鈕)。
- 按鈕用 message action:客人點選後 LINE 以「確認」/「取消」文字發送訊息,走既有 webhook 流程——「確認」觸發狀態3 下訂,「取消」為否定語不下訂。

### 狀態4(defer): 完整訂單 + 客人「我在想想」(2026-12-27)
- 確認卡片第二顆按鈕「我在想想」送出 "線上訂房, 先取消, 我在想想"。
- `route_after_extract` 四路由: 完整 + 未確認 + `is_deferring()`(._DEFER_WORDS: 我在想想/先取消/考慮/再說...) -> defer;
  延後清單比 `_NEGATIVE` 窄, 避免「請問有什麼問題」這類提問被誤判。
- `node_defer` 回覆: "我先不安排訂購, 等你確認再跟我們說囉~ 謝謝"(不下訂、不再發確認卡片)。
- `run_detail` 的 state 值: missing | confirm | defer | book。
