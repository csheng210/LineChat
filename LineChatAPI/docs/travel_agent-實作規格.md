# travel_agent.py 實作規格(LangGraph State Machine)

> 狀態:已實作(2026-12-31)。程式:`uPenghu_mgr/agents/travel_agent.py`;設定:`uPenghu_mgr/config/travel_agent.json`。
> 定位:旅遊顧問 agent。先對客人提問做問題分類(狀態0),再依分類走 計畫書/通知訊息/型錄與推薦/人工 四條路。
> 無狀態設計(每次從提問重跑,不存 session)。已接 LINE 聊天流程(cat 10);dmid 可由 line_user_id 前置反查。

## 1. 位置與外殼

| 項目 | 位置 |
|---|---|
| Agent 本體 | `LineChatAPI/uPenghu_mgr/agents/travel_agent.py` |
| 分類/提示詞/上限設定 | `LineChatAPI/uPenghu_mgr/config/travel_agent.json` |
| 景點知識目錄 | `LineChatAPI/uPenghu_mgr/config/attractions/*.md|txt`(glob 載入) |
| 商品工具 | `LineChatAPI/uPenghu_mgr/agent_tools/product_tools.py`(PRODUCT_TOOLS) |
| 資料來源 | `LineChatAPI/uPenghu_mgr/api_clients/product_api.py`(svc125 + 官網型錄頁) |
| LLM | 共用 `uPenghu_mgr/libs/llm.py` 的 `build_llm()`(vLLM, repo 根 llm_config.py) |
| 測試 | `LineChatAPI/uPenghu_mgr/Tests/test_travel_agent.py`(離線, 26 例) |

注意:langchain/langgraph 裝在 `LineChatAPI\.venv`,**系統 Python312 缺 langchain_openai**,
CLI 與測試一律用 `.venv\Scripts\python.exe`。

呼叫鏈(現行 CLI):

```
.venv\Scripts\python.exe -m uPenghu_mgr.agents.travel_agent --question "..." [--dmid N] [--fallback] [--show-state]
  -> run_detail() -> build_graph().invoke(TravelState)
     -> classify -> route -> plan/notice/catalog/manual -> END
```

## 2. 狀態機

```
START -> classify (狀態0: 問題分類)
    -> route_after_classify (確定性)
        plan      -> 狀態1 plan     寫旅遊計畫書
        notice    -> 狀態2 notice   寫行程通知訊息
        recommend -> 狀態3 catalog (mode=recommend)  LLM 推薦
        catalog   -> 狀態3 catalog (mode=catalog)    確定性型錄清單
        manual    -> 狀態4 manual   固定轉人工文字
    -> END
```

分類結果 → 狀態碼:`plan=1`、`notice=2`、`recommend/catalog=3`、`manual=4`。
recommend 與 catalog 共用 catalog 節點,以 `mode` 旗標區分(方案A)。

**dmid 前置解析**(run_detail 內, graph 執行前): 外來 dmid > 提問內 #編號 > line_user_id
反查需求單(借用 `demand_bill_agent` 的 `resolve_demands` + `pick_candidate`,排除取消/作廢,
取未來最近一筆);狀態1/2 解析後仍無 dmid → 回 `need_dmid_reply` 請客人給訂單編號
(視同人工, category=manual)。其他需求單以「名稱+日期(不含價)」提示附入背景資料。

## 3. State 定義(TravelState)

| 欄位 | 說明 |
|---|---|
| question | 客人提問(空時以 chat_text 代用) |
| chat_text | 可選:整段聊天紀錄 |
| dmid | 可選:需求單編號(狀態1/2/3-recommend 的脈絡來源) |
| line_user_id | 可選:LINE userId(dmid 未給時反查需求單) |
| other_demands | 其他需求單提示(名稱+日期,不含價) |
| resolve | dmid 解析來源(question / uid-dated-future / uid-none / uid-error:..) |
| cfg | travel_agent.json 內容(run_detail 載入帶入) |
| force_fallback | True 跳過所有 LLM(確定性路徑) |
| category | 分類結果: plan\|notice\|recommend\|catalog\|manual |
| mode | 狀態3: catalog\|recommend |
| reply | 各狀態產出的回覆文字 |
| context | 抓到的背景資料(除錯用) |

## 4. 分類(狀態0)

- **LLM 主路徑**:`_llm_classify()` 的 system prompt 由 `categories[].id/name/description`
  動態組合,要求輸出 `{"category": "...", "reason": "..."}`;分類id 不在清單內視為無效。
- **關鍵字備援**:`classify_by_keywords()` 依 categories 順序掃 `keywords[]`,第一命中即分類;
  無命中 -> `default_category`(manual)。LLM 失敗/`force_fallback` 時走此路。
- 精煉方式:改 `travel_agent.json` 的 description/keywords 即生效,不用改程式碼。

## 5. 內容來源層(collect_travel_context)

| 情境 | 脈絡內容 |
|---|---|
| 有 dmid | `fetch_demand_products(dmid, with_prices=True, with_catalog=True)`:ProductBK 逐 pdid 補型錄記錄/價格表/官網型錄(fail-soft) |
| 無 dmid | `fetch_all_products()` + `group_products()`:節點端以「分組摘要+上限」帶入(catalog_per_group 筆/組,PDDesc 截斷) |
| 兩者都有 | 型錄摘要 + 景點 notes 一併附帶 |
| 景點 | `load_attraction_notes()`:glob `config/attractions/*.md|txt`(檔名排序),單檔 attraction_file_max_chars、總量 attraction_total_max_chars 截斷;空檔/空目錄跳過 |

各來源獨立 fail-soft(失敗記 `demand_error`/`catalog_error` 欄,不擋流程)。
新增來源 = 加一個 loader 進 ctx,節點不動。

## 6. 各狀態輸出

- **狀態1 plan / 狀態2 notice**:`_compose_state()` 收背景資料 -> `prompts.plan|notice` 問模型;
  模型失敗/force_fallback -> `_system_outline()` 確定性重點整理(標「系統整理」)。
  **無 dmid 時不組文**:直接回 `need_dmid_reply`(請客人給訂單編號/入住日期), category=manual。
- **狀態1 計畫書輪播卡(plan_card)**:有需求單商品時,`node_plan` 額外產出結構化
  `plan_card`(build_plan_card),文字 reply 不變;下游 `formats/flex_travel_plan_card.py`
  算繪左右滑動卡片(總覽 + 逐日 + 注意事項),超限/結構不對降級通用卡片。詳見 §6.1。
- **狀態3 catalog(mode=catalog)**:`_catalog_listing()` 確定性清單:住宿三家以
  `fetch_price_table_for_cpid` 批次補「每人起價」;其他組前 `catalog_price_probe` 筆逐項探價
  (6s 時限, 10 分鐘 cache),探不到只列名稱;每組上限 catalog_per_group 筆。
  `limits.catalog_llm_polish=true` 時才用 `prompts.catalog` 給模型排版(預設 false, 避免刪項)。
- **狀態3 catalog(mode=recommend)**:`prompts.recommend` 問模型(2~4 個推薦+理由);
  失敗 -> `_recommend_fallback()` 各組前 3 筆列名。
- **狀態4 manual**:固定文字 `manual_reply`(不调模型)。

### 6.1 plan_card 計畫書輪播卡(狀態1 專用)

`build_plan_card(ctx, cfg, *, force_fallback)` 三段管線,全鏈 fail-soft:

1. **確定性骨架 `_plan_card_skeleton()`**:需求單商品分組 ->
   - 總覽-住宿:同房型去重(列=每晚),入住日=最早 BKDate,進退房時間取官網型錄
     (`web_catalog.checkin/checkout`, AM/PM 換算),預設 15:00/11:00;
   - 總覽-接送:`ExtendValue` JSON 的 ShuttleType/StartPlace/EndPlace ->
     「6/5 12:00 接 馬公機場 > 藍海天晴」;解析失敗退回品名+時間;
   - 總覽-交通:品項+使用期間(租車 `ExtendValue`=天數,起日=BKDate -> 「6/5~6/7 重型機車(3天)」);
   - 逐日:行程+接送 依 BKDate 排進 Dn(D1=travel_start);折價列(pdname 含「優惠」或 price<0,
     例 續住優惠)不進卡;末日無項目 -> 卡片顯示「自由活動 · 返程」。
   天數 > `limits.plan_card.max_days`(預設 10,卡片數=天數+2,LINE carousel 12 上限) -> None。
2. **照片+導航 `_plan_fill_photos()`**:行程項目逐 pdid 抓官網詳情頁
   (`room_gallery_tools.fetch_page_photos_and_place_id`,同一次 fetch 取照片、
   place_id、座標與「集合地點」說明),照片最多 9 張存 `photos`(卡片渲染九宮格:
   張數無條件捨去至 3 的倍數,如 8->6、5->3;不足 3 張取 1 張整幅單圖;
   沒有不顯示),項目另存商品頁 `url`(項目文字/照片點擊連結);
   `map_url` 座標式優先
   (`https://www.google.com/maps/search/?api=1&query=lat,lng`,Maps app 內穩定落 pin;
   place_id 式在 app 內有時只開首頁),無座標才退 place_id 式,供卡片「導航」按鈕;
   `desc`(集合地點說明)由卡片渲染在照片與導航按鈕之間;
   平行(photo_workers)、時限(photo_timeout_s)、上限(photo_max_items),
   單一失敗只省略該項目的照片/按鈕。
3. **填補**:先確定性填補(`_plan_fill_deterministic`:intro,
   notes=reference 07 入住須知摘錄 `_plan_notes_excerpt`);`limits.plan_card.llm_summary`
   且非 force_fallback 時再問 vLLM(`prompts.plan_card_summary`,輸出 JSON
   {intro, notes}),成功欄位覆蓋,失敗保留確定性版。逐日卡版面:項目文字 ->
   照片九宮格 -> 集合地點說明(`desc`) -> 導航按鈕,項目間以 separator
   區隔;商品頁連結用 text+action(靠左、無 padding;按鈕標籤無法靠左也無
   法去 padding,故不用按鈕);
   底部當日摘要已移除(2027-01-01 決策),逐日卡只列項目、不附摘要。

卡片結構(plan_card):dmid/contact/travel_start/travel_end/nights/days_count/intro/
overview{stay,transfers,transport}/days[{day,date,items[{time,name,provider,pdid,url?,photos?,map_url?,desc?}]}]/
notes{checkin,checkout,lines}。

下遊接線:`collect_references` 見 adata.plan_card -> rec["format"]="flex_travel_plan_card.py"
+ rec["plan_card"];`_build_flex` 把 plan_card 傳給 format;fit_rules 無判準 -> 不問模型。

金額紀律:所有價格由 api 層確定性算好/轉述,提示詞明令「只轉述不重算」。

## 7. 後備與 fail-soft 鏈

1. 分類 LLM 失敗 -> 關鍵字備援。
2. 撰寫 LLM 失敗 -> 確定性整理(系統outline/推薦摘要/型錄清單)。
3. 需求單/型錄/官網型錄/景點 各來源失敗 -> 記 error 欄或跳過,不擋節點。
4. 整個狀態機擲例外 -> `run_detail` 回 `[travel agent 執行失敗]` + manual 文字。

## 8. 對外介面

```python
run_detail(question, *, chat_text="", dmid=0, line_user_id="", force_fallback=False) -> dict
# {"state": 1~4, "category": "...", "mode": "catalog|recommend", "reply": "...", "resolve": "...",
#  "plan_card": 狀態1 且有需求單時的計畫卡 dict, 其餘 None}
run(question, *, chat_text="", dmid=0, line_user_id="", force_fallback=False) -> str   # reply 欄位
```

CLI(LineChatAPI 目錄):

```
.venv\Scripts\python.exe -m uPenghu_mgr.agents.travel_agent --question "幫我規劃三天兩夜" [--dmid 52726] [--line-user-id U6bc...] [--fallback] [--show-state]
```

## 9. 測試

`Tests/test_travel_agent.py`(離線,mock LLM/product_api):設定驗證、關鍵字分類五路、
LLM 分類合法/無效、路由映射、景點載入(空檔/截斷/總量預算)、型錄摘要上限、
價格渲染、各節點 LLM 成/敗路徑、run_detail 端對端(manual/catalog/recommend)、
dmid 前置解析(#編號/uid 反查/取消過濾/降級)、無 dmid 之 ask 路徑、
TestPlanCard(骨架總覽/逐日/折價過濾/天數上限、照片隨機與 fail-soft、摘要 LLM 覆蓋/
壞 JSON 保留確定性、node_plan/run_detail 接線)。

```
.venv\Scripts\python.exe -m unittest uPenghu_mgr.Tests.test_travel_agent -v
```

## 10. 往後擴充

- ~~接 LINE 聊天流程~~ 已完成:maps.json cat 10 → travel_agent;chat_vllm_suggest 結構化
  分支帶 chat_text/question/line_user_id;端點 /api/travel/consult;第二回維持 vLLM 潤飾。
- 精煉分類與文風:只改 `config/travel_agent.json`。
- 景點知識:丢 .md/.txt 進 `config/attractions/` 即生效(環境變數 TRAVEL_ATTRACTIONS_DIR 可改目錄)。
- ~~Flex 卡片輸出~~ 狀態1 已完成:plan_card -> flex_travel_plan_card.py 輪播卡;
  狀態2 通知訊息等其他狀態仍為 LINE 友善純文字(往後有需要再結構化)。